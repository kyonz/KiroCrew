# Embedding

Owner: the `embedding/` package (`embedding/catalog.py`, `embedding/origins.py`,
`embedding/hosts.py`, `embedding/claims.py`, `embedding/mint.py`,
`embedding/scope.py`, `embedding/policy.py`, `embedding/routes.py`,
`embedding/cli.py`), the `dashboard.embedding` config section
(`config/sections_embedding.py`) and the route slice `dashboard/routes/embedding.py`.

Embedding is part of **Crew Anywhere**, the umbrella for putting a Crew inside
someone else's product: branding (`dashboard.white_label`) changes how the
dashboard looks, and embedding lets another web console frame individual dashboard
components (chat, sessions, settings, projects, channels) in an iframe, signed in
with a short-lived token the embedding product mints for its own user.

The token mechanism, cookies and refresh chain are owned by
[dashboard-token-auth.md](dashboard-token-auth.md); this spec owns what an embed
token carries, who may mint one, what it may reach, and how framing is allowed.
The threat model for framing as a whole stays in [security.md](security.md).

## 1. Purpose and boundaries

- Embedding is **off by default**. With `dashboard.embedding.enabled` false no
  embed token can be minted (409 `embedding_disabled`), every existing embed
  session ends at its next request, and no response gains a frame ancestor.
- An embedded session is the Crew owner's session, narrowed. It runs as the owner
  (or, for a host-key mint, as the host's owner subject) and reaches the same
  application routes a dashboard session does, except the owner-admin surface
  (section 6). It is not a per-person account: `embed_principal` names the
  embedding product's user for display and audit only, and grants nothing.
- The embedding product never sees a long-lived Crew credential. Its backend holds
  a **host key**, mints a link token per page load, and hands only that link to
  the browser.
- The CLI (`kirocrew embed`) is an **operator admin** surface. It mints
  credentials, so it is not LLM-facing: there is no MCP tool for it, and no agent
  tool may call these routes (the routes refuse every embedded session, and the
  owner gate refuses teammates).

## 2. Config: `dashboard.embedding`

| Field | Type | Default | Rule |
|---|---|---|---|
| `enabled` | bool | `false` | Master switch. Read fail-narrow: only a literal `true` turns it on. |
| `allowed_origins` | list[str] | `[]` | Exact origins `https://host[:port]`. `http://` only for `localhost` and `127.0.0.1`. At most `MAX_ORIGINS` (32). No wildcard, no path, no query, no userinfo. Stored normalized: lowercase, default port and trailing `/` removed. |
| `components` | list[str] | `[]` | Allowlist of catalogue ids; `[]` means every component. |
| `token_ttl_seconds` | int | `3600` | Ceiling for an embed session, clamped to `EMBED_TOKEN_TTL_BOUNDS` (60 to 86400). |
| `allow_theme_overrides` | bool | `true` | The host may push theme token overrides over `postMessage`. Read by the frontend through `/api/embed/context`. |

Two readers with two rules:

- `embedding_config_from` (the loader) is **lenient**: a wrong-typed field reads as
  its default, an invalid origin or unknown component is dropped, and the TTL is
  clamped. A hand-edited `config.json` can narrow embedding but never widen it past
  what a valid value allows.
- `validate_embedding_update` (`PUT /api/embedding`) is **strict**: any invalid
  value is a 400 `invalid_embedding` naming the `field`, and nothing is written.

Every runtime read goes through the live config (`config.live.current`), so a
change applies at the next request with no restart. A config read that fails
answers the default, which is off.

## 3. Component catalogue

`embedding/catalog.py` holds the fixed catalogue shared with the frontend and the
SDK (protocol `kirocrew-embed/1`):

| id | Path |
|---|---|
| `chat` | `/embed/chat` (optionally `/embed/chat/<session>`) |
| `sessions` | `/embed/sessions` |
| `settings` | `/embed/settings` |
| `projects` | `/embed/projects` |
| `channels` | `/embed/channels` |

A component is **enabled** when embedding is on and it is in `components` (or
`components` is empty).

## 4. Host keys

A host is an embedding product's backend. The store is
`<data home>/embedding/hosts.json` (`{"version": 1, "hosts": [...]}`), each record
`{id, name, origins, key_prefix, key_hash, created_at, last_used_at}`:

- The key is `kce_<12-hex id>_<43 url-safe random chars>` and is returned **once**,
  by `POST /api/embed/hosts` or `kirocrew embed hosts add`. Only its SHA-256
  `key_hash` and a display `key_prefix` are stored.
- `verify_key` compares in constant time, hashing a dummy record when the id is
  unknown so timing does not reveal which ids exist. An unreadable store fails
  closed (no key verifies). `last_used_at` is stamped at most once per
  `LAST_USED_RESOLUTION_SECS`.
- Writes hold a file lock, write atomically and owner-only (directory 0700, file
  0600). At most `MAX_HOSTS` (64) hosts; a host's origins follow the same rule as
  `allowed_origins`.
- `embedding/` is a crew-home **credential leaf**: `HIDDEN` in every sandbox mode
  (`security/paths_lists.py` `_CREW_SECRET_LEAVES`, `sandbox_leaves.py`,
  pre-created by `sandbox_precreate.py`), so the agent can neither read the hashes
  nor plant a host.

Deleting a host ends every session minted with its key at the next request
(section 7).

## 5. Routes

All JSON. Action names are in `dashboard/route_access.py` (tier `unstable`).

| Route | Action | Who | Result |
|---|---|---|---|
| `GET /api/embed/catalog` | `embed.catalog.read` | any authenticated | `{"enabled", "protocol", "components": [{"id", "path", "enabled"}]}` |
| `GET /api/embed/context` | `embed.context.read` | any authenticated | `{"embedded", "origin", "components", "expires_at", "allow_theme_overrides", "protocol", "principal"}` from the request's token. Outside an embed session `embedded` is false and `origin`, `expires_at`, `principal` are null. |
| `POST /api/embed/tokens` | `embed.tokens.mint` | owner dashboard session, or `Authorization: Bearer kce_…` | `{"token", "expires_at", "embed_url"}` |
| `GET /api/embed/hosts` | `embed.hosts.read` | owner | `{"hosts": [...]}` without hashes |
| `POST /api/embed/hosts` | `embed.hosts.write` | owner | 201 `{"host", "key"}` (key shown once) |
| `DELETE /api/embed/hosts/{id}` | `embed.hosts.write` | owner | `{"removed": true, "id"}`, 404 `not_found` |
| `GET /api/embedding` | `embedding.read` | owner | `{"config", "protocol", "components"}` |
| `PUT /api/embedding` | `embedding.write` | owner | same shape after the write |
| `GET /embed-sdk/{tail}` | `embed.sdk.read` | public | the built SDK files under `static/dist/embed-sdk/` |

"Owner" is `require_owner_dashboard_request` plus the host-owner check: a Shared
Crew teammate gets 403 `owner_only`.

### Minting (`POST /api/embed/tokens`)

Body `{origin, components?, ttl_seconds?, session?, principal?}`; any other key is
400 `unknown_field`. `parse_mint_body` decides, in order:

1. embedding off: 409 `embedding_disabled`;
2. `origin` not a valid origin: 400 `invalid_origin`; not in `allowed_origins`, or
   (host-key mint) not in the host's own origins: 403 `origin_not_allowed`;
3. `components` unknown or duplicated: 400 `invalid_component`; not enabled: 403
   `component_not_allowed`. Omitted means every enabled component; the order is
   kept and the first is the landing component;
4. `ttl_seconds` is clamped down to `token_ttl_seconds` (never up);
5. `session` (a chat session id) requires `chat` to be the first component;
6. `principal` is `{subject, display_name?, email?}`: plain strings, no control
   characters, bounded lengths, no other keys (400 `invalid_principal`).

Errors are `{"error", "code", "message", "field"?}`. The result is a **link
token** (`generate_token`, 5-minute link window) carrying the embed claims and
`session_exp` = now + TTL; `embed_url` is
`<public base>/embed/<first component>[/<session>]?token=…`, where the public base
is the origin and path of `dashboard.url` when set, else the request's scheme and
host.

The bearer form is the only CSRF-exempt mint: `csrf_middleware` skips
`is_host_key_mint` requests (a `POST /api/embed/tokens` whose `Authorization` is a
`kce_` bearer), and `token_auth_middleware` admits them without a dashboard token
so the handler can verify the key. A wrong key is 401 `invalid_host_key` with
`WWW-Authenticate: Bearer`. An owner-session mint keeps the full CSRF check.

## 6. Token claims and scope

Claims (all strings, `embedding/claims.py`):

| Claim | Value |
|---|---|
| `embed_origin` | the canonical origin allowed to frame the session |
| `embed_components` | comma-separated component ids, landing component first |
| `embed_principal` | compact JSON `{subject, display_name?, email?}`, optional |
| `embed_host` | the minting host's id; absent for an owner mint |

The claims ride the link token, are carried by the link→session exchange in
`token_auth_middleware` (next to `embed_parent_port`), and are copied onto the
refresh token and every rotated access token by `/api/auth/refresh`. An embed
chain's `session_exp` is a hard ceiling: neither the session cookie nor a refresh
outlives the TTL the mint chose. A malformed claim set never validates as an embed
session; it is refused (`embed_revoked`), never treated as a plain owner session.

`policy.enforce_embed_scope` runs in **every** middleware branch that admits a
token, right after the app-token scope gate. For a token with embed claims it:

1. re-checks the claims against the live config (section 7);
2. refuses the owner-admin surface (`embedding/scope.py`) with
   403 `{"error": "embed_scope", "code": "embed_scope"}` and an SEL
   `embed_scope` event: every method on `/api/embedding`, `/api/embed/hosts`,
   `/api/embed/tokens`, `/api/white-label`, `/api/token`, `/api/auth/mobile-link`,
   `/api/instances`, `/api/relay-viewer/token`, `/api/connected-computers`, the
   Shared Crew invite and credential routes, `/api/tailnet/mobile`, `/api/secrets`
   and `/v1/crew/owner`; writes to `/api/config`, `/api/security`,
   `/api/governance` and the Shared Crew access/mode/preview routes; and any route
   whose action name starts with `config.`, `white_label.`, `embedding.`,
   `embed.tokens.`, `embed.hosts.`, `token.`, `secrets.` or `security.`. Reads
   of `/api/white-label/assets` stay allowed so the embedded UI can brand itself;
3. publishes the frame origin for the header layer and the cookie writer.

The `components` claim limits which embed views the frontend renders and where a
top-level navigation lands; on the API side the boundary is the owner-admin
refusal above, not a per-component route list.

### Relay-verified grants

A Crew hosted by a Private Shared Crews server is embedded through that
server's relay, not with a link token ([private-crews](private-crews.md),
"Viewer leg"). The relay's ES256 access token then carries `embed_origin` and
`embed_components` (same encoding as above). The relay client reads them only
from a token that verified (`relay_client.access_token.embed_grant`; a malformed
pair refuses the whole token) and stamps them beside the caller as
`x-kiro-relay-embed: <origin> <ids>` through `RelayIngress.stamp_headers`. A
client-sent copy never survives: the strip middleware drops every `x-kiro-relay-*`
header, and `_serve_handover` refuses a repeated or unparseable stamped grant with
400 `relay_embed_invalid` instead of reading it as no grant. The grant rides on
the `RelayCaller`, and after `admission.admit_relay_caller` admits the caller,
`policy.enforce_relay_embed` applies the same rules as `enforce_embed_scope`:
it publishes the claims, re-checks them against this Crew's own live
`dashboard.embedding` (no host key, so only enabled, origin and components),
refuses the owner-admin surface with `embed_scope`, publishes the frame origin,
and redirects a stray page load to the first live component. A grant this Crew
no longer allows is 403 `embed_revoked`, never a plain relayed request. The claims
carry no principal and no `session_exp`: the viewer is the relay's caller, and the
relay's viewer session bounds the lifetime. A relayed request without a grant is
exactly as before.

### Framing

`security_headers._extra_frame_ancestors` adds `policy.frame_origin(request)` to
`frame-ancestors`. The origin is published only after step 1 passed on this
request, so it reflects the live config, never only the token. When an extra
ancestor is present `X-Frame-Options: DENY` is omitted, as for any trusted
ancestor (see [security.md](security.md)).

### Cookies

Cookies minted for an embed session (the exchange and every refresh) are written
by `policy.set_auth_cookie`. Over https (`is_https_request`) they are
`SameSite=None; Secure; Partitioned` so a third-party iframe can send them in a
browser that partitions storage (CHIPS). Over plain http they keep `SameSite=Lax`,
which a cross-site iframe does not send: cross-site embedding requires HTTPS.
Non-embed cookies are unchanged.

### Landing

`policy.shell_redirect` answers a top-level SPA navigation (an HTML `GET` outside
`/embed/`, not a file, not an API path) from an embed session with a 302 to
`<dashboard prefix>/embed/<first live component>`, so an embedded session does not
wander into the full dashboard UI. It is navigation hygiene, not the boundary.

## 7. Revocation

An embed session is live only while all of these hold, checked on every request
(`policy.session_is_live`) and on every refresh (`policy.embed_chain_live`):

- embedding is enabled;
- `embed_origin` is still in `allowed_origins`;
- at least one of the token's components is still enabled;
- for a host mint, the host still exists and still lists the origin.

Otherwise the request is refused 403 `embed_revoked` (with `X-Auth-Required`), and
the refresh is 401 `embed_revoked`, with an SEL `embed_revoked` event. So turning
embedding off, removing an origin, disabling a component or deleting a host takes
effect at the next request, with no token list to revoke.

## 8. Threat model

| Threat | Control |
|---|---|
| **Clickjacking** — a hostile page frames the dashboard | `frame-ancestors` gains exactly one origin, only for a request whose signed token carries it and only while the live config still allows it. No wildcard, no loopback widening, never the CSRF `allowed_origins` set. Every other response keeps `'self'` + `X-Frame-Options: DENY`. |
| **Host key leakage** | Keys are shown once, stored as SHA-256 hashes in a `HIDDEN` crew-home leaf, compared in constant time; a key mints only for its own origins and only while embedding is on; deleting the host kills the key and every session it minted. |
| **Token in the URL** | The `?token=` value is a 5-minute link token. The middleware exchanges it for an HttpOnly session cookie on the first request, and the dashboard client strips `token` from the address (`website/src/lib/urlToken.ts`), so the link leaves history quickly; `Referrer-Policy: strict-origin-when-cross-origin` keeps it out of cross-origin `Referer`. A link carried away still dies with its 5-minute window and the live re-check (section 7). |
| **Scope escalation** — the embedded UI or the host page drives owner-admin routes | `embed_scope` refusal in every admitting middleware branch (section 6); the mint and host routes refuse embed sessions, so an embed token cannot mint another. |
| **Stale grant** after the operator changes their mind | Live re-check on every request and refresh (section 7); TTL ceiling on the whole chain. |
| **Agent self-service** | No MCP tool, no LLM-facing CLI; the host store is masked from the sandbox; `/api/embedding` writes need an owner dashboard session. |

## 9. Known limits

- Each mint takes one slot of the 50-entry link-nonce set
  ([dashboard-token-auth.md](dashboard-token-auth.md)); a burst of more than 50
  unexchanged mints evicts older pending links, which then fail as expired.
- The SPA cold-start shell served for an expired embed session carries the default
  `frame-ancestors 'self'`, so the frame shows the browser's refusal until the host
  mints a fresh link.
- The session cookie is one per Crew origin, so every frame a host page shows from
  one Crew shares one embed session, and the newest exchange sets the components
  for all of them. A page mints one token covering every component it shows (the
  SDK README and the operator guide say so); per-component tokens leave only the
  last one's components allowed.
- `embed_url` uses `dashboard.url` when it is set; behind a proxy that does not
  set it, the base is the host the request arrived on.

## Frontend and SDK

A third-party console (the *host*) frames selected dashboard components in an
`<iframe>` and talks to them over `postMessage`. This section owns the frame
side (`website/src/embed/`), the owner's Settings > Embedding panel, and the
host SDK (`packages/kirocrew-embed/`).

### The catalogue

`website/src/embed/catalog.ts` is the one list of embeddable components. The
ids are a shared contract with the gateway (`GET /api/embed/catalog`, token
`components`) and the SDK (`packages/kirocrew-embed/src/protocol.ts`);
`embedProtocolParity.test.ts` holds the SDK copy equal.

| id | route | tab strip | phone form below 768px |
|---|---|---|---|
| `chat` | `/embed/chat/:slug?` | yes | no |
| `sessions` | `/embed/sessions` | yes | no |
| `settings` | `/embed/settings` | yes | no |
| `projects` | `/embed/projects` | no | yes |
| `channels` | `/embed/channels` | no | yes |

`projects` and `channels` render the same lazy pages the app pop-out window
uses (`pages/corePopoutPages.tsx`), so there is one page per surface.

The chat surfaces keep the desktop form in a frame of any width, as the IDE
plugins' narrow side panels need (Enter sends, the full icon row shows).
`projects` and `channels` lay a list beside a detail, which a narrow frame
cannot hold, so they follow the frame's width into the phone form the dashboard
uses on a phone: the list or the detail, one at a time.
`embedFrameKeepsDesktopForm` is what `useIsMobile` and the `data-layout-form`
mark read.

### The frame (`EmbedShell`)

`App.tsx`'s `/embed/*` branch is one element, `embed/EmbedShell.tsx`. It reads
`GET /api/embed/context` once (React Query, `['embed', 'context']`,
`staleTime: Infinity`) before drawing a component, so a refused component never
flashes.

- **No embed token** (the IntelliJ plugin, the desktop app): the context
  answers `embedded: false`, or the read fails, or the gateway predates the
  route (404, read as not embedded). The frame is what it always was:
  `KiroCrewNavBridge`, the session tab strip, every catalogue route. No host
  channel opens.
- **Embed token**: `embedded: true` with the token's `origin`, `components`,
  `expires_at` and `allow_theme_overrides`. The channel opens only when the
  `protocol` is `kirocrew-embed/1` and the origin is a serialized `https://`
  origin (or `http://` on `localhost` / `127.0.0.1`) with no path and no `*`
  (`isPostableOrigin`), so a malformed context can never become a wildcard
  target. A component the token does not name renders the refusal notice
  (`ErrorNotice`, `embed.refused.*`) in place of the page, and the frame posts
  `error {code: 'component_not_allowed'}` to the host.

Query parameters are read once, at load (in-frame navigation drops them):
`chrome=0` hides the tab strip; `theme=light|dark` paints a mode (embedded
only). The tab strip is drawn only when the load-time component is a
tab-strip one and the token allows both `chat` and `sessions`, because the
strip navigates between them.

### The protocol (`kirocrew-embed/1`)

Envelope: `{protocol: 'kirocrew-embed/1', type, id?, payload?}`. The frame
(`embed/hostChannel.ts`) posts only to `window.parent` with `targetOrigin` set
to the token's origin, never `'*'`, and accepts a message only when
`event.source === window.parent`, `event.origin` equals that origin, and the
envelope parses exactly (`parseHostEnvelope`: known host type, an id of at most
64 `[A-Za-z0-9_.:-]`, a plain-object payload). Anything else is dropped without
an answer. Every host message carrying an `id` gets one
`response {id, ok, error?}`.

Frame to host: `ready {component, version, capabilities}` (re-announced on a
bounded backoff until the host's `init`), `resize {height}` (a
`ResizeObserver` on the frame root, coalesced to one per animation frame and
only on change), `navigated {component, path, slug?}`,
`session.changed {slug, title}` and `turn.state {slug, running}` (the active
slot in the store), `error {code, message}`, `token.expiring {expires_at}`
(60 s before expiry).

Host to frame (`embed/hostRequests.ts`, a pure function over injected seams):

| type | effect | refusal codes |
|---|---|---|
| `init {theme?, locale?}` | ends the ready backoff; applies a theme as `theme.set`; switches to a shipped language without saving it | `invalid_payload`, `unsupported_locale` |
| `theme.set {mode?, tokens?}` | paints a mode (`light`, `dark`, `system`, which follows the OS) and CSS tokens | `invalid_payload`, `theme_overrides_disabled`, `token_rejected` |
| `navigate {component, slug?}` | routes to the component (slug only for `chat`) | `unknown_component`, `component_not_allowed`, `invalid_payload` |
| `composer.prefill {text}` | stages the text in the chat composer (`setPendingInput`); never sends | `invalid_payload`, `no_composer` |

Theme overrides (`embed/themeOverrides.ts`) never touch the person's stored
theme. The mode goes through `themeModeOverride` (painted, unsaved, the
same seam a relay Crew uses); tokens are inline properties on `<html>`,
removed one by one when the frame unmounts. A token is accepted only when its
name is in `ALLOWED_CSS_VARS` (the theming contract's allowlist) and its value
is at most 64 characters, contains none of `url(`, `;`, `{`, `}`, `<`, `\`, and
passes `sanitizeCssValue`. One bad token refuses the whole request. Tokens
need `allow_theme_overrides`; a mode does not.

The same token names theme a Private Shared Crews server's web components
(`/portal/embed.js`), set as CSS custom properties on the host page, so a host
that frames a Crew and places portal elements beside it styles both with one
token object; an organization colour derives the same accent family on both
([private-crews](private-crews.md), "Theming the components").

### Settings > Embedding

`pages/settings/EmbeddingPanel.tsx`, tab `embedding`, hidden from a viewer the
gateway says is not the owner; the config read waits for the owner answer.
It edits `dashboard.embedding` through `GET/PUT /api/embedding`: the master
switch, allowed origins (one per line, validated client-side with the
gateway's rule, saved as a whole), the components allowlist (none ticked means
all), the token lifetime (60 to 86400 s, saved on blur) and the theme-override
switch. Host keys (`EmbeddingHosts.tsx`, `/api/embed/hosts`) are listed by
name, origins, key prefix and last use; a new key is shown once with a copy
button and is not kept in any client state after the person dismisses it; a
key's origins must already be allowed origins. "Try it"
(`EmbeddingTryIt.tsx`) mints one token with the owner's session
(`POST /api/embed/tokens`) for a chosen allowed origin and component and
renders a pasteable snippet (`embed/embedSnippet.ts`). The API methods live in
`api/client/embedding.ts`.

### The SDK (`packages/kirocrew-embed`)

Zero-dependency TypeScript, published as `@kirocrew/embed` (Apache-2.0).
`KiroCrewEmbed.mount(target, options)` returns a handle at once
(`iframe`, `ready`, `navigate`, `setTheme`, `prefill`, `on`, `destroy`); the
token may be a string or an async function, resolved before the iframe's
`src` is set. The SDK accepts a message only when `event.source` is its own
iframe's `contentWindow`, `event.origin` is `new URL(baseUrl).origin`, and the
envelope parses; it posts only to that origin. Requests wait for `ready`, then
the SDK sends `init` and flushes them; each resolves on its `response` or
rejects on a refusal, a 10 s timeout, or `destroy`. `autoResize` sets the
iframe height from `resize`. The iframe gets a `title`,
`allow="clipboard-write"`, and a `sandbox` without `allow-top-navigation`.

A theme may carry `brand` (`#rrggbb`): the SDK expands it to the accent family
with `website/src/whiteLabel/brandAccentCore.js` (`src/brand.ts`, also exported as
`brandTokens`), the one formula the dashboard's Branding accent and the Private
Shared Crews portal paint with, and sends the result as `tokens` (explicit tokens
win). The wire protocol is unchanged: the frame never sees `brand`. With no theme
a frame keeps the Crew's own look, which is the default the portal's components
share.

`<kiro-crew-embed base-url component slug token token-url chrome theme
brand-color auto-resize>` wraps `mount`: `token-url` is the host's own endpoint, POSTed
`{component, slug}` same-origin, answering `{token}`; attribute changes to
`component`/`slug` navigate and `theme` or `brand-color` re-themes; events are re-dispatched as
`kirocrew:<type>` CustomEvents; disconnecting destroys the frame.

The browser build (IIFE, global `KiroCrewEmbed`, defines the element on load)
is emitted into the dashboard build by `website/scripts/embed-sdk-plugin.mjs`,
and the gateway serves it at the URL `/embed-sdk/kirocrew-embed.js` (route
`/embed-sdk/{tail}` over the build's `embed-sdk` folder) without
authentication, like `/vendor/`: it is public, non-secret script loaded with a
plain `<script src>`, so it needs no CORS. The ES module build is for npm.
`examples/host.html` frames two components side by side and themes them.

`KiroCrewEmbed.mountPrivateCrew(target, {openUrl, ...})` (`src/privateCrew.ts`)
frames a Crew a Private Shared Crews server hosts. `openUrl` is the `url` of the
server's embedded `open` answer (or the answer itself, or an async function
returning either, so each mount gets a fresh one-time link from the host's
backend). The frame's `src` is that link, unchanged, with no token in it; the
trusted origin is the link's own origin (the Crew's host), and before the link
resolves no origin is trusted, so every message is ignored. A non-`http(s)` or
credentialed link, or a rejected function, is the `token_failed` error. `mount`
and `mountPrivateCrew` share `mountFrame(target, options, load)` and differ only
in how the address and origin are found. `examples/private-crew.html` is the
org-hosted example.
