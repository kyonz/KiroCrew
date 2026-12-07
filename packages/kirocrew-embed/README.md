# @kirocrew/embed

Bring Kiro Crew into your own console, one component at a time. This SDK frames
a dashboard component (chat, sessions, settings, projects, channels) from a Kiro
Crew gateway in an `<iframe>`, and talks to it over a strict `postMessage`
protocol (`kirocrew-embed/1`): navigate it, theme it, prefill its composer, and
hear what the person does in it.

Zero dependencies. Ships as an ES module and as a browser script (global
`KiroCrewEmbed`). Every Kiro Crew gateway also serves the browser script itself
at `/embed-sdk/kirocrew-embed.js`.

## 1. Turn embedding on in the Crew

In the dashboard, open **Settings > Embedding** (owner only):

1. Turn on **Allow embedding**.
2. Add your console's origin to **Allowed origins**, e.g.
   `https://console.example.com`. Origins are exact: `https://` (or `http://`
   only for `localhost` / `127.0.0.1`), no path, no wildcard.
3. Optionally limit **Components**, the **Token lifetime**, and whether hosts
   may restyle the frame.
4. Under **Host keys**, add a key for your console. It is shown **once**: put
   it in your console backend's secrets. It looks like `kce_<id>_<secret>`.

Cross-site embedding needs HTTPS on the gateway: the frame's session cookie is
`SameSite=None; Secure; Partitioned`.

## 2. Mint a token on your backend

Never ship the host key to the browser. Your backend exchanges it for a
short-lived embed token scoped to your origin:

```http
POST https://crew.example.com/api/embed/tokens
Authorization: Bearer kce_<id>_<secret>
Content-Type: application/json

{"origin": "https://console.example.com", "components": ["chat"], "ttl_seconds": 900,
 "principal": {"subject": "user-42", "display_name": "Ada"}}
```

```json
{"token": "…", "expires_at": 1767225600, "embed_url": "https://crew.example.com/embed/chat?token=…"}
```

`principal` is optional; the Crew carries it with the token so work can be
attributed to the person later. Expose the mint to your own front end, for
example as `POST /api/kiro-crew-token` answering `{"token": "…"}`.

**One token per page, covering every component on it.** The browser keeps one
session per Crew origin, so every frame a page shows from the same Crew shares
it, and the newest token a frame exchanges replaces it for all of them. A page
showing `sessions` beside `chat` mints one token with
`"components": ["sessions", "chat"]` and hands it to both mounts; minting one
token per component leaves only the last one's components allowed.

## 3. Embed

Declaratively:

```html
<script src="https://crew.example.com/embed-sdk/kirocrew-embed.js"></script>

<kiro-crew-embed
  base-url="https://crew.example.com"
  component="chat"
  token-url="/api/kiro-crew-token"
  chrome="0"
  theme="dark"
  style="display:block;height:720px"></kiro-crew-embed>
```

| attribute | meaning |
|---|---|
| `base-url` | the Kiro Crew gateway |
| `component` | `chat`, `sessions`, `settings`, `projects` or `channels`; changing it navigates |
| `slug` | a chat session to open (`chat` only); changing it navigates |
| `token-url` | your endpoint; the element POSTs `{component, slug}` same-origin and reads `{token}` |
| `token` | a literal token instead of `token-url` |
| `chrome` | `0` hides the session tab strip |
| `theme` | `light`, `dark` or `system`; changing it re-themes |
| `brand-color` | a `#rrggbb` the accent tokens are derived from (see Theming); changing it re-themes |
| `locale` | a UI language the dashboard ships (`de`, `ja`, …) |
| `auto-resize` | size the frame to the height the dashboard reports |

Every dashboard event is re-dispatched on the element as a CustomEvent named
`kirocrew:<type>`, e.g.
`el.addEventListener('kirocrew:session.changed', e => console.log(e.detail))`.
`el.embed` is the live handle described below.

Imperatively:

```ts
import { mount } from '@kirocrew/embed'

const crew = mount('#crew', {
  baseUrl: 'https://crew.example.com',
  component: 'chat',
  token: async () => (await (await fetch('/api/kiro-crew-token', { method: 'POST' })).json()).token,
  chrome: false,
  theme: { mode: 'dark', tokens: { '--accent': '#0f766e' } },
  autoResize: true,
  onEvent: e => console.log(e.type, e.payload),
})

await crew.ready                       // { component, version, capabilities }
await crew.navigate('chat', 'chat-7')  // open a session
await crew.setTheme({ tokens: { '--bg': '#0b1020' } })
await crew.prefill('Summarise the open incidents') // never sent for the person
const off = crew.on('turn.state', e => setBusy(e.payload.running as boolean))
crew.destroy()                         // removes the iframe and every listener
```

A request resolves when the dashboard answers it and rejects with an
`EmbedRequestError` whose `code` says why: `component_not_allowed`,
`unknown_component`, `invalid_payload`, `theme_overrides_disabled`,
`token_rejected`, `no_composer`, `unsupported_locale`, `timeout` or `destroyed`.

## Embedding a Crew your organization hosts

A Crew that a Private Shared Crews server hosts is embedded through that
server instead of with an embed token. The server's operator lists your
console's origin under `embedding.allowed_origins`; your backend asks the
server for a one-time link with a personal access token it keeps, and the page
frames that link:

```http
POST https://crews.example.com/api/v1/crews/<crew id>/open
Authorization: Bearer pcs_pat_...
Content-Type: application/json

{"embed_origin": "https://console.example.com", "component": "chat", "components": ["sessions"]}
```

```ts
import { mountPrivateCrew } from '@kirocrew/embed'

const crew = mountPrivateCrew('#crew', {
  // Your backend's route that calls `open` and answers with its JSON (or just the `url`).
  openUrl: () => fetch('/open-crew', { method: 'POST' }).then(r => r.json()),
  theme: 'dark',
})
await crew.navigate('sessions') // only the components the open asked for
```

The link is spent on first load, so pass a function and every mount gets a
fresh one. It signs the viewer in with a session scoped to your origin and the
components the open named; no token reaches the page. The trusted origin is the
link's own (the Crew's host), and the rest of the protocol is `mount()`'s. The
link lands on its component, so `slug` and `chrome` do not apply; `theme` and
`locale` arrive with the handshake. A refused open (`origin_not_allowed`,
`invalid_origin`) surfaces as your function's rejection: an `error` event with
code `token_failed`. Operator guide: "Embedding through Private Shared Crews"
in the Kiro Crew docs (`docs/embedding.md`).

## Events

| type | payload |
|---|---|
| `ready` | `{component, version, capabilities}` |
| `resize` | `{height}` |
| `navigated` | `{component, path, slug?}` |
| `session.changed` | `{slug, title}` |
| `turn.state` | `{slug, running}` |
| `error` | `{code, message}` (`component_not_allowed`, `token_failed`, …) |
| `token.expiring` | `{expires_at}`, sent a minute before the token expires: mint a new one and mount again |

## Theming

By default an embedded component looks exactly like the Kiro Crew app it comes
from: it is the app, in the Crew's own theme. To make it look like your
console instead, pass a mode, a brand colour, CSS tokens, or any mix of them:

```ts
mount('#crew', { /* … */ theme: { mode: 'dark', brand: '#0e7490', tokens: { '--bg': '#0f172a' } } })
await crew.setTheme({ brand: '#7c3aed' })
```

- **`brand`** (`#rrggbb`) derives the whole accent family (`--accent`,
  `--accent-fg`, `--accent-hover`, `--accent-subtle`, `--accent-glow`, `--ring`)
  with the same formula the Crew's own Settings > Branding colour and the
  Private Shared Crews portal use, adjusted to stay readable in the mode. With a
  `system` mode it follows the browser's scheme at the moment the theme is sent.
  `brandTokens(color, mode)` returns the same tokens for your own CSS.
- **`tokens`** are the theme variables of the dashboard's theming contract
  (`--bg`, `--card`, `--text`, `--muted`, `--border`, `--accent`, `--ok`,
  `--danger`, …). They win over the ones `brand` derives.

The Private Shared Crews portal's web components read the same token names, so
one set of values styles the portal elements (set them on an ancestor) and the
embedded frames (pass them here) alike.

A value is refused if it is longer than 64 characters or contains `url(`, `;`,
`{`, `}`, `<` or `\`; one refused token refuses the whole request. Overrides
apply only inside that frame and are never saved to anyone's settings. The
Crew's owner can turn token overrides off; a mode is always accepted.

## Security model

- The SDK posts only to the gateway's own origin and accepts a message only
  from its own iframe's window at that origin. The dashboard does the same in
  reverse with the origin the token was minted for. Neither side ever uses
  `'*'`.
- The gateway lets only the token's origin frame the page
  (`frame-ancestors`), and refuses owner-admin actions to an embedded session.
- The iframe is sandboxed without `allow-top-navigation`, so the dashboard
  cannot navigate your page.
- Tokens are short-lived and scoped to an origin and a component list; host
  keys stay on your server.

## Example

`examples/host.html` frames two components side by side and themes them from
the host page. Serve it from an allowed origin (for local trials,
`http://localhost:<port>`), then open it with
`?base=<gateway>&token=<token>` (a token from Settings > Embedding > Try it).
`examples/private-crew.html` frames a Crew your organization hosts with
`mountPrivateCrew` and navigates between the components its open granted.

## Development

The SDK has no install of its own in the Kiro Crew repository; its tests run in
the dashboard's vitest suite:

```bash
cd website && npx vitest run ../packages/kirocrew-embed/test
```

`npm run build` here writes `dist/` (with this package's dev dependencies
installed). The dashboard build emits the same browser script into its output.

License: Apache-2.0.
