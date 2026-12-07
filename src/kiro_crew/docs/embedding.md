# Embedding Kiro Crew in another web console

Embedding lets another product you run (an internal portal, a support console, a
customer dashboard) show parts of your Kiro Crew dashboard in an iframe: the chat,
the session list, settings, projects or channels. The embedding product's backend
mints a short-lived token for each page load, and the iframe signs in with it. No
long-lived Kiro Crew credential ever reaches the browser.

Embedding is **off by default**. While it is off, no embed token can be minted and
no page outside your own dashboard can frame it.

## What an embedded session can and cannot do

An embedded session runs as you, the Crew owner, so the embedded chat can do what
your own dashboard chat can. It cannot reach the owner-admin surface: changing
config, security or governance, branding, embedding itself, host keys, minting
any other token, secrets, or instances. Those requests are refused with
`embed_scope`.

It ends at the next request (no token list to revoke) when you turn embedding
off, remove its origin from the allowed list, disable every component it carried,
or delete the host key that minted it. It also ends when its TTL runs out; a
refresh never extends it past that.

## 1. Serve the dashboard over HTTPS

A cross-site iframe sends cookies only when they are `SameSite=None; Secure`, which
browsers accept only over HTTPS. Kiro Crew marks an embedded session's cookies that
way (and `Partitioned`, so browsers that partition third-party storage keep them)
whenever the request arrives over HTTPS, directly or through a TLS-terminating
proxy. Over plain `http://` an embed works only when the host page and the Crew
are on the same site, such as `localhost` during development.

Set `dashboard.url` to the public HTTPS address of the dashboard, so the `embed_url`
a mint returns points there.

## 2. Turn it on and list the allowed origins

In `config.json`:

```json
{
  "dashboard": {
    "embedding": {
      "enabled": true,
      "allowed_origins": ["https://portal.example.com"],
      "components": ["chat", "sessions"],
      "token_ttl_seconds": 3600,
      "allow_theme_overrides": true
    }
  }
}
```

| Field | Meaning |
|---|---|
| `enabled` | The master switch. Only `true` turns it on. |
| `allowed_origins` | The exact origins that may frame the dashboard: `https://host` or `https://host:port`. No wildcard, no path. `http://` is accepted only for `localhost` and `127.0.0.1`. At most 32. |
| `components` | Which components may be embedded: `chat`, `sessions`, `settings`, `projects`, `channels`. Empty means all. |
| `token_ttl_seconds` | The longest an embedded session may last, 60 to 86400 seconds. |
| `allow_theme_overrides` | Whether the host page may restyle the embedded view over the SDK. |

Changes apply at the next request; no restart is needed. The owner-only
`GET`/`PUT /api/embedding` routes read and write the same section.

## 3. Add a host key for the embedding product's backend

```sh
kirocrew embed hosts add --name "Support portal" --origin https://portal.example.com
```

The command prints the key, `kce_…`, **once**. Store it as a secret in that
product's backend; Kiro Crew keeps only a hash. A host key mints only for the
origins listed on it, and only origins that are also in `allowed_origins`.

```sh
kirocrew embed hosts list
kirocrew embed hosts remove <id>
```

Removing a host ends every session it minted at the next request.

The `kirocrew embed` commands are for you, the operator. They mint credentials, so
they are not offered to the agent as a tool.

## 4. Mint a token from the host backend

Per page load, the host backend asks Kiro Crew for a token:

```sh
curl -sS https://crew.example.com/api/embed/tokens \
  -H "Authorization: Bearer $KIROCREW_EMBED_KEY" \
  -H "Content-Type: application/json" \
  -d '{"origin": "https://portal.example.com",
       "components": ["chat"],
       "ttl_seconds": 900,
       "principal": {"subject": "user-42", "display_name": "Ana"}}'
```

The answer is `{"token", "expires_at", "embed_url"}`. `embed_url` opens the first
component you asked for; `"session": "<id>"` with `chat` first opens one chat
session. `principal` names the person on the host side for display and audit; it
grants nothing. The token is a sign-in link valid for five minutes, so mint it
when the page loads, not ahead of time.

Errors carry a `code`: `embedding_disabled` (409), `invalid_host_key` (401),
`origin_not_allowed` or `component_not_allowed` (403), or an `invalid_*` code
with the offending `field` (400).

For a quick test from the Crew's own machine, without a host key:

```sh
kirocrew embed token --origin https://portal.example.com --component chat
```

## 5. Mount it in the host page

The dashboard serves a small script that builds the iframe:

```html
<div id="crew"></div>
<script src="https://crew.example.com/embed-sdk/kirocrew-embed.js"></script>
<script>
  KiroCrewEmbed.mount(document.getElementById("crew"), {
    baseUrl: "https://crew.example.com",
    component: "chat",
    // Your backend endpoint that calls /api/embed/tokens and returns the token.
    token: () => fetch("/crew-token").then((r) => r.json()).then((j) => j.token),
    autoResize: true,
  });
</script>
```

`token` may also be a token string. The custom element form is
`<kiro-crew-embed base-url="https://crew.example.com" component="chat"
token-url="/crew-token"></kiro-crew-embed>`, where `token-url` returns `{"token"}`.

## Troubleshooting

- **The frame shows a refusal.** The page's origin is not in `allowed_origins`
  (or not on the host key), embedding is off, or the token expired before the
  frame loaded. Mint a fresh token.
- **The frame keeps asking to sign in.** The dashboard is served over `http://`
  to a page on another site, so the browser drops the cookie. Serve it over HTTPS.
- **`embed_scope` in the browser console.** The embedded view tried an owner-admin
  action. Do that from your own dashboard.
