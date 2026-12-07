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
 * - `--accent-text` is accent-coloured TEXT: the brand colour mixed toward
 *   white (dark) or black (light) until it reads at WCAG 4.5:1, for the places
 *   the stock Kiro palettes print accent text in a literal tint
 *   (`styles/chat-transcript.css`), which fall back to those literals unbranded.
 * - `--nav-active-bg` / `--nav-active-border` tint the selected nav row and
 *   list row with the brand colour, and `--nav-active-fg` is `--accent-text`,
 *   so a branded rail's active row is the brand's, not the stock lavender.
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
import { deriveBrandAccent, rgbContrast, type BrandAccentFamily, type BrandAccentMode } from './brandAccentCore'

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

/** The backgrounds accent text sits on, per mode: the rail and its active row. */
const TEXT_BACKGROUND: Record<BrandAccentMode, [number, number, number]> = {
  dark: [0x2c, 0x2a, 0x31],
  light: [0xf0, 0xf0, 0xf0],
}
const TEXT_MIN_CONTRAST = 4.5

function hexRgb(hex: string): [number, number, number] {
  const n = Number.parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function mix(a: [number, number, number], b: [number, number, number], t: number): [number, number, number] {
  return [0, 1, 2].map(i => Math.round(a[i] + (b[i] - a[i]) * t)) as [number, number, number]
}

const toHex = (rgb: [number, number, number]) => `#${rgb.map(c => c.toString(16).padStart(2, '0')).join('')}`

/** The brand colour as text: mixed toward white (dark) or black (light) until it reads at 4.5:1. */
export function brandAccentText(color: string, mode: BrandAccentMode): string {
  const brand = hexRgb(color)
  const toward: [number, number, number] = mode === 'dark' ? [255, 255, 255] : [0, 0, 0]
  for (let step = 0; step <= 20; step++) {
    const next = mix(brand, toward, step / 20)
    if (rgbContrast(next, TEXT_BACKGROUND[mode]) >= TEXT_MIN_CONTRAST) return toHex(next)
  }
  return toHex(toward)
}

function navTokens(color: string, mode: BrandAccentMode): Record<string, string> {
  const [r, g, b] = hexRgb(color)
  const text = brandAccentText(color, mode)
  return {
    '--accent-text': text,
    '--nav-active-fg': text,
    '--nav-active-bg': `rgba(${r},${g},${b},${mode === 'dark' ? 0.22 : 0.14})`,
    '--nav-active-border': `rgba(${r},${g},${b},${mode === 'dark' ? 0.34 : 0.26})`,
  }
}

function block(mode: BrandAccentMode, family: BrandAccentFamily, extra: Record<string, string> = {}): string {
  const body = Object.entries({ ...family, ...extra }).map(([k, v]) => `${k}:${v}`).join(';')
  return `${MODE_SELECTOR[mode]}{${body}}`
}

/** The stylesheet text that paints *color* as the accent, or `null` for a value that is not `#rrggbb`. */
export function brandAccentCss(color: unknown): string | null {
  const dark = deriveBrandAccent(color, 'dark')
  const light = deriveBrandAccent(color, 'light')
  if (!dark || !light) return null
  const hex = String(color)
  return `${block('dark', dark, navTokens(hex, 'dark'))}\n${block('light', light, navTokens(hex, 'light'))}`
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
