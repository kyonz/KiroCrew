/**
 * The white label's brand accent: one `#rrggbb` brand colour
 * (`dashboard.white_label.theme_color`) turned into the dashboard's whole
 * accent family, for each mode, and painted over the theme palettes.
 *
 * Derivation (`deriveBrandAccent`, in the dependency-free `brandAccentCore.js`
 * that the Private Shared Crews portal's web components run from a byte-for-byte
 * copy, so both derive one family from one colour), per mode:
 * - `--accent` is the brand colour moved in HSL lightness, in small steps, just
 *   far enough to reach WCAG 3:1 against that mode's typical background
 *   (lighter in dark mode, darker in light mode). A colour that already reaches
 *   it is kept exactly.
 * - `--accent-fg` is black or white, whichever contrasts more with `--accent`.
 * - `--accent-hover` is `--accent` one lightness step away.
 * - `--accent-subtle` / `--accent-glow` are the brand colour at the alphas the
 *   stock palettes use (dark .2 / .35, light .12 / .18).
 * - `--ring` is `--accent`, which already clears 3:1 for a focus ring.
 * Every value is concrete: Tailwind wraps a token in its own `color-mix()` for
 * the `/40`-style utilities, and a nested `color-mix` does not survive that
 * (see `hooks/themeCss.ts`).
 *
 * Paint (`applyBrandAccent`): one `<style id="kc-brand-accent">` in the head,
 * keyed on `<html>`'s `data-mode` and excluding the High Contrast theme:
 *
 *   html:not([data-mode="light"]):not([data-theme^="highcontrast-"]) { … }
 *   html[data-mode="light"]:not([data-theme^="highcontrast-"]) { … }
 *
 * Both are specificity (0,2,1), above every palette (`:root` and
 * `[data-theme="…"]`, (0,1,0)), so the brand wins over the chosen theme; the
 * Contrast setting still wins because its palette is excluded; and an embedding
 * host's tokens still win because they are inline properties on `<html>`
 * (`embed/themeOverrides.ts`), which outrank any stylesheet rule. Before the
 * theme has run, `<html>` has no `data-mode`, so the dark rule matches, as the
 * stock `data-theme="dark"` shell does.
 *
 * The gateway injects `<meta name="kirocrew-brand-accent">` into the served
 * shell, which `main.tsx` applies before the first render
 * (`applyBrandAccentFromMeta`); `BrandingProvider` keeps it in step with the
 * branding read, so a save in Settings > Branding repaints without a reload.
 *
 * Spec: docs/system-specs/modules/white-label.md ("Frontend").
 */
import { deriveBrandAccent, type BrandAccentFamily, type BrandAccentMode } from './brandAccentCore'

export {
  BRAND_ACCENT_MIN_CONTRAST,
  deriveBrandAccent,
  rgbContrast,
  type BrandAccentFamily,
  type BrandAccentMode,
} from './brandAccentCore'

export const BRAND_ACCENT_META = 'kirocrew-brand-accent'
export const BRAND_ACCENT_STYLE_ID = 'kc-brand-accent'

const NOT_HIGH_CONTRAST = ':not([data-theme^="highcontrast-"])'
const MODE_SELECTOR: Record<BrandAccentMode, string> = {
  dark: `html:not([data-mode="light"])${NOT_HIGH_CONTRAST}`,
  light: `html[data-mode="light"]${NOT_HIGH_CONTRAST}`,
}

function block(mode: BrandAccentMode, family: BrandAccentFamily): string {
  const body = Object.entries(family).map(([k, v]) => `${k}:${v}`).join(';')
  return `${MODE_SELECTOR[mode]}{${body}}`
}

/** The stylesheet text that paints *color* as the accent, or `null` for a value that is not `#rrggbb`. */
export function brandAccentCss(color: unknown): string | null {
  const dark = deriveBrandAccent(color, 'dark')
  const light = deriveBrandAccent(color, 'light')
  if (!dark || !light) return null
  return `${block('dark', dark)}\n${block('light', light)}`
}

/**
 * Paint *color* as the accent, or remove the brand accent for anything that is
 * not `#rrggbb` (`''` included). `true` when a brand accent is painted.
 */
export function applyBrandAccent(color: unknown, doc: Document = document): boolean {
  const css = brandAccentCss(color)
  const held = doc.getElementById(BRAND_ACCENT_STYLE_ID)
  if (!css) {
    held?.remove()
    return false
  }
  if (held) {
    if (held.textContent !== css) held.textContent = css
    return true
  }
  const style = doc.createElement('style')
  style.id = BRAND_ACCENT_STYLE_ID
  style.textContent = css
  doc.head.appendChild(style)
  return true
}

/** The brand colour the served shell's meta carries, or `''`. */
export function readBrandAccentMeta(doc: Pick<Document, 'querySelector'> = document): string {
  const meta = doc.querySelector<HTMLMetaElement>(`meta[name="${BRAND_ACCENT_META}"]`)
  return meta?.content?.trim() ?? ''
}

/** Paint the served shell's brand accent before the first render; `true` when one is painted. */
export function applyBrandAccentFromMeta(doc: Document = document): boolean {
  const color = readBrandAccentMeta(doc)
  return color ? applyBrandAccent(color, doc) : false
}
