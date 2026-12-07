# White label (Branding)

Owner: `kiro_crew.white_label` and `config.sections_white_label` (the
`dashboard.white_label` section).

Branding is the white-label half of **Crew Anywhere**, the umbrella name for bringing a
hosted Kiro Crew into other organisations' consoles: Branding renames and re-themes a
hosted dashboard, and Embedding (a separate spec) lets another console embed parts
of it. Code and config keep descriptive names: `dashboard.white_label`,
`kiro_crew/white_label/`.

## 1. Purpose and boundaries

An operator who hosts a Crew for other people can show it under their own product
name, logo, favicon and colour, lock the theme, hide navigation entries they do not
offer, and point the support links at their own help desk.

`hidden_surfaces` is **cosmetic, not a security control**. It hides entries from the
rail, the command palette and direct navigation in the dashboard; every route behind
a hidden surface still answers whoever its own checks admit. What a person may do is
decided by governance profiles ([governance](governance.md)) and each route's own
gate, never by this list.

## 2. Config (`dashboard.white_label`)

`config/sections_white_label.py` owns the DTO, `white_label_config_from` (the
lenient load-time parser) and `validate_white_label_patch` (the strict owner-write
validator). Both apply the same per-field rules (`_check_field`); the parser reads a
value that breaks its rule as the field's default and logs one warning naming
`dashboard.white_label.<field>`, so a hand edit can only fall back to the stock
look.

| Field | Type | Default | Rule |
|---|---|---|---|
| `product_name` | str | `""` | Stripped, at most `PRODUCT_NAME_MAX` (40) code points, no control or format characters. Empty keeps Kiro Crew. |
| `short_name` | str | `""` | Same rule, at most `SHORT_NAME_MAX` (16). The manifest's `short_name`; empty falls back to `product_name`. |
| `logo` | str | `""` | The stored asset's file name (`ASSET_FILE_RE`, kind `logo`). Written only by the upload route. |
| `favicon` | str | `""` | Same, kind `favicon`. |
| `theme_color` | str | `""` | `#rrggbb`, stored lower-case. |
| `brand_accent` | bool | `true` | While `theme_color` is set, the dashboard also paints it as its accent (Frontend, below). Off keeps the theme's own accent. |
| `lock_theme` | bool | `false` | Theme lock (section 5). |
| `hidden_surfaces` | list[str] | `[]` | Nav ids matching `HIDDEN_SURFACE_RE`, at most `HIDDEN_SURFACES_MAX` (64), duplicates dropped. Cosmetic. |
| `support_url` | str | `""` | An absolute `https` URL, at most 2048 characters, no whitespace, no userinfo, a valid port. |
| `show_powered_by` | bool | `true` | While `product_name` is set, the About panel and sign-in screen show a powered-by line. |
| `managed_fields` | list[str] | `[]` | The fields an organization manages, from `WHITE_LABEL_MANAGEABLE_FIELDS` (every field above but `favicon`). Written only by `kirocrew private-crews join`, never by an owner route; an unknown name is dropped. |

**Organization-managed fields.** A Crew hosted by a Private Shared Crews server
gets its organization's branding from `join` on every start
([private-crews](private-crews.md), section 4), which lists each field it wrote in
`managed_fields`. The organization's value wins: an owner write that touches a
managed field is refused whole with 409 `{"error","field","code":
"white_label_managed"}`, the asset routes refuse a managed `logo` the same way, and
the panel shows those fields read-only. A config that cannot be read manages
nothing, so the refusal never hides a `config_unreadable`. A Crew not hosted that
way has an empty list and behaves as before.

Branding is **active** (`WhiteLabelConfig.active`) when `product_name`, `logo`,
`favicon` or `theme_color` is set. No field is `restart=True`: every reader takes the
live config.

## 3. Routes

Registered by `dashboard/routes/white_label.py` (`register`), after every other slice; handlers
in `white_label/routes.py`. Every write runs through `update_config_locked` under
both config locks (`run_config_write`), then one live-config cycle
(`_hot_apply_after_write`, read through the `handlers.core` facade), so the next branding read and the next
served shell see it. Labels in `dashboard/route_access.py`, all `unstable`.

| Method | Route | Who | Action | What |
|---|---|---|---|---|
| `GET` | `/api/white-label` | owner | `white_label.read` | `{"config": {every field}, "assets": {"logo": {"url","bytes","content_type"} \| null, "favicon": ...}}`. An asset whose file is missing reads as `null`. |
| `PUT` | `/api/white-label` | owner | `white_label.write` | A partial object of the editable fields (`WHITE_LABEL_EDITABLE_FIELDS`, not `logo`/`favicon`/`managed_fields`). The whole body is validated first: a refusal is 400 `{"error","field","code":"invalid_field"}`, or 409 `white_label_managed` for a managed field, and writes nothing. Answers the GET shape. |
| `PUT` | `/api/white-label/assets/{kind}` | owner | `white_label.write` | `{kind}` is `logo` or `favicon`: two literal routes each, so the public read's bypass and the LTS allowlist name exactly the routes that serve it. The raw body is the image. Answers the GET shape. |
| `DELETE` | `/api/white-label/assets/{kind}` | owner | `white_label.write` | Clears the field and removes the stored files of that kind. |
| `GET` | `/api/white-label/assets/{kind}` | anyone | `branding.asset.read` | The stored image (section 4). |

The owner routes use `require_owner_dashboard_request`; a teammate, an app token and
an internal caller are refused. A refused config write answers with its code:
`config_unreadable` (500), `config_write_failed` (500), or the
`ConfigWriteRefused` code such as `file_pending_review` (409).

The public read is named `branding.asset.read`, outside `white_label.*`, because that
area is owner administration and an embedded page must still be able to show the
logo.

`GET /api/dashboard/branding` (authenticated, `handlers/core.py`) carries
`"white_label": {"active", "product_name", "short_name", "logo_url", "favicon_url",
"theme_color", "brand_accent", "lock_theme", "hidden_surfaces", "support_url",
"show_powered_by", "managed", "managed_fields"}`
(`white_label.view.branding_payload`), where each `*_url` is
`/api/white-label/assets/<kind>?v=<hash>` or `""`. Its `bot_name` falls back to
`product_name` when `dashboard.bot_name` is unset, and to Kiro Crew after that.

## 4. Assets

`white_label/assets.py` stores uploads under `<data home>/white_label/`
(`ASSET_DIR_NAME`).

- **Sniffed, not trusted.** The format comes from the magic bytes (`sniff_format`):
  PNG, JPEG, WebP or ICO. The request's `Content-Type` is ignored. SVG is refused
  (415 `asset_svg_refused`): it is a document that can carry script, and the read is
  unauthenticated. Anything else is 415 `asset_unsupported_type`, an empty body 415
  `asset_empty`.
- **Capped.** `MAX_ASSET_BYTES` is 1 MiB. A larger `Content-Length` is refused before
  reading, and the body read stops one chunk past the cap (413 `asset_too_large`).
- **Content-addressed.** The stored name is `<kind>-<sha256[:12]>.<ext>`, written with
  `atomic_write` (fsync). The name is what the config records, and its hash is the
  cache version. After the config points at the new file, the other files of that
  kind are removed (`remove_other_assets`, which touches only names this store
  writes). A config write that fails removes the new file unless the config already
  named it.
- **Served as what it is.** `read_asset` reads at most the cap plus one byte and
  serves the file only when its bytes still sniff as the format its name records.
  The response carries `X-Content-Type-Options: nosniff`, `Content-Security-Policy:
  default-src 'none'; sandbox`, an `ETag` of the hash (with a 304 for a matching
  `If-None-Match`), and `Cache-Control: public, max-age=31536000, immutable` when the
  request's `?v=` equals the stored hash, else `no-cache`.
- **Perimeter.** The two asset paths are method-scoped token-auth bypasses for `GET`
  and `HEAD` only (`token_auth_paths.WHITE_LABEL_ASSET_PATHS`,
  [dashboard-token-auth](dashboard-token-auth.md)), and are on the LTS gate's
  closed-gate allowlist, so the sign-in screen can show them. `PUT` and `DELETE` on
  the same paths stay on the token gate.
- **Sandbox.** `white_label` is a `READONLY`, precreated, no-follow directory leaf for
  every OS sandbox and is on `_WRITE_PROTECTED_HOME_PATHS` for the file-edit tool
  ([security](security.md)). It holds no credential, but the gateway shows these
  files to every visitor before sign-in, so an agent must not be able to replace
  them; nothing in a sandbox needs to write them.

## 5. Pre-boot patching

The browser draws the tab title, favicon and toolbar colour, and installs the app,
before the dashboard holds a token, so these cannot wait for the branding read.
`white_label/shell.py` patches the static files the gateway serves while Branding is
active:

- **`index.html`** (`handlers/core.index`, through `branded_index_html`): `<title>`
  becomes `product_name`; the `theme-color` meta takes `theme_color`; the
  `<link rel="icon">` points at the favicon (else the logo) with its Content-Type;
  the `apple-touch-icon` points at the logo; `<meta name="kirocrew-product-name"
  content="...">` is injected before `</head>` when `product_name` is set; and
  `<meta name="kirocrew-brand-accent" content="#rrggbb">` (`BRAND_ACCENT_META`)
  when `theme_color` is set and `brand_accent` is on. Every
  value is HTML-escaped. A tag the shell lacks is inserted before `</head>`. The
  favicon href keeps the base path the build gave the stock icon, so a sub-path
  mount keeps working.
- **`manifest.json`** (`handlers/core.pwa_file`, through `branded_manifest`): `name`,
  `short_name` and `theme_color` are replaced, Kiro Crew in the description and
  screenshot labels is renamed, and an uploaded logo (else favicon) becomes the only
  icon at a path relative to the manifest; the screenshots, which show the stock
  icon, are dropped with it. Served as `application/manifest+json`.
- **`/logo.png` and `/favicon.ico`** (`handlers/core.logo`): a configured
  `dashboard.avatar` wins, then the Branding logo (for `/favicon.ico`, the Branding
  favicon first, then the logo), then the stock image.

While Branding is inactive, or the config cannot be read, the shell and manifest are
served byte for byte as built. The patch is operator configuration that is public by
design (the class of `/api/theme/boot`), identical for every caller, so the shell
stays request-independent (`test_served_shell_is_auth_independent`). The last result
per document is memoised against the input string and the config.

## 6. Theme lock

While `lock_theme` is on, `PUT /api/config/theme` refuses 409
`{"error", "code": "theme_locked"}` a body that would change `mode`,
`schedule_light`, `schedule_dark` or `color` from what is stored
(`handlers/core._theme_lock_refuses`). A body re-sending the stored values, and the
language, translucent-panels, onboarding and acknowledgement keys the same route
carries, still write. The owner unlocks through `PUT /api/white-label`.

## 7. Tests

`test/test_white_label_config.py` (parser and validator), `test_white_label_assets.py`
(sniffing, cap, SVG, storage), `test_white_label_shell.py` (shell and manifest
patch, stock byte identity, escaping, base path, the brand-accent meta),
`test_white_label_routes.py` (the routes over HTTP, the branding read, the theme
lock, the logo precedence, the served shell and manifest, the auth bypass, the LTS
allowlist and the sandbox leaf). Frontend: `website/src/whiteLabel/brandAccent.test.ts`
(the contrast floor in both modes, the foreground choice, determinism, refused
input, the style element, the High Contrast exclusion, the embed override) and
`brandAccentLive.test.tsx` (`BrandingProvider` painting and removing it);
`brandAccentParity.test.ts` pins the portal's copy of the core byte for byte and
value for value, and `test_private_crews_portal.py` pins the same copy from the
Python side.

## Frontend

The dashboard reads the white label from two places and nowhere else:

- **Before the first render**, the product name. A white-labelled gateway injects
  `<meta name="kirocrew-product-name" content="…">` into the served `index.html`.
  `website/src/whiteLabel/runtimeProductName.ts`, imported by `main.tsx` right
  after the extension root, reads it and calls `setRuntimeProductName()`
  (`website/src/i18n/index.ts`), so every `{{productName}}` catalog string renders
  the operator's name from the first paint. Precedence, highest first: an
  edition's compiled `setProductName()`, then this runtime meta, then the stock
  name. The edition root is imported first, so its call lands first and the
  runtime setter steps aside (`false`) rather than overwrite it; after
  `initI18n()` the runtime setter changes nothing and never throws, because the
  meta is data, not code. A changed product name therefore shows in catalog copy
  after a reload. `getProductName()` is the reader for the few surfaces outside the
  catalog (the About hero, the update rows, the default card author), which used
  to hardcode the stock name. `UPSTREAM_PRODUCT_NAME` stays the stock name
  whatever is set: it is only for attribution.
- **A host without a gateway**, the Private Shared Crews portal, has no branding
  route to read: it maps its own server's branding onto the same `Branding`
  value with `BrandingValueProvider` (`website/src/hooks/useBranding.tsx`), so
  every reader below sees it unchanged.
- **After boot**, everything else, from `white_label` on
  `GET /api/dashboard/branding`, the `['branding']` query `BrandingProvider`
  already keeps. `useBranding().whiteLabel` exposes it (readers use
  `useWhiteLabel()`, which answers the stock white label for a branding value
  that carries none), read through
  `readWhiteLabel()` (`website/src/whiteLabel/whiteLabel.ts`): an absent field, a
  wrong type, a `support_url` that is not `https:`, an asset URL that is not a
  same-origin path, a theme colour that is not `#rrggbb` or a malformed nav id
  reads as the stock value, so a bad answer can only leave the dashboard looking
  stock. An older gateway that sends no `white_label` is the stock dashboard.

What each field does in the dashboard:

| Field | Where it shows |
|---|---|
| `product_name` | `botName` falls back to it when `dashboard.bot_name` is unset (the rail label, the tab title). The About hero names it. |
| `logo_url` | The avatar and rail logo when no `dashboard.avatar` is configured (`/logo.png` serves the same image; the hashed URL refreshes it after an upload without a reload). |
| `favicon_url` | The tab icon, under a theme pack's or an edition's own favicon and above the generated instance icon (`shell/branding.ts`). |
| `hidden_surfaces` | Left out of the rail, the phone rail and the Apps group (`useAppRailOrder`, the one derivation every rail list reads), of Search Everywhere (`pagesProvider`, including an extra page under a hidden route such as `/apps/library`), and a direct visit redirects to `/` (`useHiddenSurfaceRoute`, applied by `MainRoutes` in `App.tsx`). Sessions (`chat`) and Settings are never hidden: `/` lands on Sessions, and Settings holds the Branding tab that un-hides a page (`NON_HIDEABLE_SURFACES`). Cosmetic only, as on the backend: the surfaces' APIs answer anyone the governance profile allows. |
| `lock_theme` | Settings > Display > Theme and the onboarding look step show `whiteLabel.theme_locked` in place of the theme and mode pickers (`whiteLabel/ThemeLockedNotice.tsx`). The onboarding step keeps the Translucent panels switch, a per-browser preference. |
| `support_url` | A support link in the About hero, and the target of the prerelease "report it" link there. The other tracker surfaces keep the feedback-tracker seam (`website/docs/extension-seams.md`). |
| `show_powered_by` | With a product name set that is not the upstream one, the About hero shows `whiteLabel.powered_by` ("Powered by Kiro Crew"); off hides it. |
| `theme_color` | The served `theme-color` meta and manifest, and, while `brand_accent` is on, the dashboard's accent (below). The Branding preview shows it. |
| `brand_accent` | Whether `theme_color` becomes the accent. An absent field (an older gateway) reads as on. |
| `mascot` | Not a gateway field: a gateway never sends it, so the dashboard always reads it on. A Private Shared Crews server's `branding.mascot` reaches it through the portal's `BrandingValueProvider` ([private-crews](private-crews.md), section 5). Off, `LookingGhost` draws the product's initial on its disc, and `FirstRunConfetti` and `OnboardingChapterShell`'s aside draw no ghosts. |

### Settings > Branding

`website/src/pages/settings/BrandingPanel.tsx`, the `branding` tab in the System
group. The tab is listed only while `useViewerIsNotOwner()` does not say the viewer
is a teammate, and the panel itself waits for that check before it reads, so a
teammate never sends `GET /api/white-label` and sees `owner_only` instead.

- **Identity**: product name, short name, support link and brand colour share one
  Save, which sends only the changed fields (`brandingDraft.ts`). The gateway's
  limits are checked in the field first (40 and 16 characters, no control
  characters, `https:` only, `#rrggbb`), and a `400 {"error","field"}` refusal is
  shown under the field it names.
- **Logo and browser icon** (`BrandingAssetField.tsx`): Upload sends the file as
  the raw `PUT /api/white-label/assets/{kind}` body, after a local size (1 MiB) and
  type (PNG, JPEG, WebP, ICO; never SVG) check; Remove sends `DELETE`. Each
  refetches the settings and the branding, so the rail and the tab icon follow.
- **Preview** (`BrandingPreview.tsx`): the tab and the rail's brand row under the
  unsaved draft.
- **Appearance**: the credit, the brand accent ("Use the brand color as the
  accent") and the theme lock, written as they change. The preview's sample
  button wears the accent derived from the draft colour for the painted mode, or
  the theme's own accent while the switch is off.
- **Navigation**: a checklist of the built-in surfaces from the surface registry
  (not the non-hideable ones, not the pinnable sub-items, not an unreleased
  preview surface unless it is already hidden). An id the registry does not know
  is kept when the list is rewritten.

- **Managed by the organization**: while `config.managed_fields` is non-empty an
  info notice (`branding-managed`, `managed_notice`) heads the panel, and each
  managed field is disabled with `managed_field` as its hint: the text inputs,
  the logo's Upload and Remove, the two switches and the navigation checklist.
  Unmanaged fields stay editable.

### Brand accent

`website/src/whiteLabel/brandAccent.ts` derives the accent family from the one
brand colour, per mode, as concrete values (no `color-mix`, which Tailwind's
alpha utilities cannot nest). The derivation itself is the dependency-free ES
module `brandAccentCore.js` beside it, which the Private Shared Crews portal
uses too: its React page through `brandAccent.ts`, and its framework-free web
components through a byte-for-byte copy at
`src/kiro_crew/private_crews/portal/static/brand-accent.js`
([private-crews](private-crews.md), "Theming the components"). There is no
second formula; change the core and copy it, and the tests below fail while the
two differ.

- `--accent`: the colour moved in HSL lightness in small steps, lighter for
  dark mode and darker for light mode, until it reaches WCAG 3:1 against that
  mode's stock background (`#12141a`, `#fafafa`). A colour that already does
  is kept exactly.
- `--accent-fg`: black or white, whichever contrasts more with `--accent`.
- `--accent-hover`: `--accent` one lightness step (0.08) away.
- `--accent-subtle` / `--accent-glow`: the brand colour at the stock palettes'
  alphas (dark .2 / .35, light .12 / .18).
- `--ring`: `--accent`.
- `--accent-text`: the brand colour as text, mixed toward white (dark) or black
  (light) until it reads at WCAG 4.5:1 on the rail (`#2c2a31`, `#f0f0f0`); the
  stock Kiro palettes print accent text in a literal tint, which they keep as
  the fallback when no brand colour is set.
- `--nav-active-fg` / `--nav-active-bg` / `--nav-active-border`: the selected
  nav row (`.nav-active`, `styles/chat-transcript.css`) in the brand colour:
  `--accent-text`, and the colour at alpha .22 / .34 (dark) or .14 / .26
  (light). Unbranded, `.nav-active` falls back to the stock literals, so the
  default look does not change.

It is painted by one `<style id="kc-brand-accent">`, whose selectors outrank
every theme palette, skip the High Contrast theme so the Contrast setting still
wins, and lose to an embedding host's inline tokens (paint order:
[themes](themes.md), "Brand accent"). `main.tsx` applies it from the served
meta before the first render; `BrandingProvider` then follows the branding read
(`themeColor` and `brandAccent`), so a save in Settings > Branding repaints
without a reload, and removes the element when the colour is unset or the
switch is off. Until the read lands, the meta's paint is left as it is. A value
that is not `#rrggbb` paints nothing.

Every write invalidates `['branding']`, so the shell follows without a reload; the
`{{productName}}` copy follows on the next load, for the reason above.
