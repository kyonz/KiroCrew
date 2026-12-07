# Embedding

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

| id | route | tab strip |
|---|---|---|
| `chat` | `/embed/chat/:slug?` | yes |
| `sessions` | `/embed/sessions` | yes |
| `settings` | `/embed/settings` | yes |
| `projects` | `/embed/projects` | no |
| `channels` | `/embed/channels` | no |

`projects` and `channels` render the same lazy pages the app pop-out window
uses (`pages/corePopoutPages.tsx`), so there is one page per surface.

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

`<kiro-crew-embed base-url component slug token token-url chrome theme
auto-resize>` wraps `mount`: `token-url` is the host's own endpoint, POSTed
`{component, slug}` same-origin, answering `{token}`; attribute changes to
`component`/`slug` navigate and `theme` re-themes; events are re-dispatched as
`kirocrew:<type>` CustomEvents; disconnecting destroys the frame.

The browser build (IIFE, global `KiroCrewEmbed`, defines the element on load)
is emitted into the dashboard build by `website/scripts/embed-sdk-plugin.mjs`,
and the gateway serves it at the URL `/embed-sdk/kirocrew-embed.js` (route
`/embed-sdk/{tail}` over the build's `embed-sdk` folder) without
authentication, like `/vendor/`: it is public, non-secret script loaded with a
plain `<script src>`, so it needs no CORS. The ES module build is for npm.
`examples/host.html` frames two components side by side and themes them.
