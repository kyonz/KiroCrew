# White label (Branding)

Owner: the `dashboard.white_label` config section. This file is filled in by
part; the backend half (config, routes, pre-boot patching) is documented beside
this one.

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
| `theme_color` | Pre-boot only (the served `theme-color` meta and manifest). The dashboard shows it in the Branding preview. |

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
- **Appearance**: the credit and the theme lock, written as they change.
- **Navigation**: a checklist of the built-in surfaces from the surface registry
  (not the non-hideable ones, not the pinnable sub-items, not an unreleased
  preview surface unless it is already hidden). An id the registry does not know
  is kept when the list is rewritten.

Every write invalidates `['branding']`, so the shell follows without a reload; the
`{{productName}}` copy follows on the next load, for the reason above.
