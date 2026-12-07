/**
 * The white label's brand accent: one `#rrggbb` brand colour
 * (`dashboard.white_label.theme_color`) turned into the dashboard's whole
 * accent family, for each mode, and painted over the theme palettes.
 *
 * Derivation (`deriveBrandAccent`), per mode:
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
import { contrastRatio, relativeLuminance } from '../lib/iconContrast'

export const BRAND_ACCENT_META = 'kirocrew-brand-accent'
export const BRAND_ACCENT_STYLE_ID = 'kc-brand-accent'

export type BrandAccentMode = 'dark' | 'light'

/** The accent tokens one mode paints. */
export interface BrandAccentFamily {
  '--accent': string
  '--accent-fg': string
  '--accent-hover': string
  '--accent-subtle': string
  '--accent-glow': string
  '--ring': string
}

/** WCAG's minimum for meaningful non-text content (a button fill, a focus ring). */
export const BRAND_ACCENT_MIN_CONTRAST = 3

/** The stock palettes' page backgrounds (`--bg`), the surface the accent sits on. */
const MODE_BACKGROUND: Record<BrandAccentMode, Rgb> = {
  dark: [0x12, 0x14, 0x1a],
  light: [0xfa, 0xfa, 0xfa],
}
/** The stock palettes' `--accent-subtle` / `--accent-glow` alphas. */
const MODE_ALPHAS: Record<BrandAccentMode, { subtle: number; glow: number }> = {
  dark: { subtle: 0.2, glow: 0.35 },
  light: { subtle: 0.12, glow: 0.18 },
}
const LIGHTNESS_STEP = 0.005
const HOVER_STEP = 0.08
const HEX = /^#([0-9a-f]{6})$/i

type Rgb = [number, number, number]

function parseHex(value: unknown): Rgb | null {
  if (typeof value !== 'string') return null
  const m = HEX.exec(value.trim())
  if (!m) return null
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff]
}

function toHex([r, g, b]: Rgb): string {
  return `#${[r, g, b].map(c => c.toString(16).padStart(2, '0')).join('')}`
}

function rgbToHsl([r, g, b]: Rgb): [number, number, number] {
  const rn = r / 255
  const gn = g / 255
  const bn = b / 255
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const l = (max + min) / 2
  if (max === min) return [0, 0, l]
  const d = max - min
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  let h: number
  if (max === rn) h = (gn - bn) / d + (gn < bn ? 6 : 0)
  else if (max === gn) h = (bn - rn) / d + 2
  else h = (rn - gn) / d + 4
  return [h / 6, s, l]
}

function hueToChannel(p: number, q: number, t: number): number {
  let x = t
  if (x < 0) x += 1
  if (x > 1) x -= 1
  if (x < 1 / 6) return p + (q - p) * 6 * x
  if (x < 1 / 2) return q
  if (x < 2 / 3) return p + (q - p) * (2 / 3 - x) * 6
  return p
}

function hslToRgb(h: number, s: number, l: number): Rgb {
  const to255 = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 255)
  if (s === 0) return [to255(l), to255(l), to255(l)]
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s
  const p = 2 * l - q
  return [to255(hueToChannel(p, q, h + 1 / 3)), to255(hueToChannel(p, q, h)), to255(hueToChannel(p, q, h - 1 / 3))]
}

function luminance(rgb: Rgb): number {
  return relativeLuminance(rgb[0], rgb[1], rgb[2])
}

/** WCAG contrast between two sRGB colours. */
export function rgbContrast(a: Rgb, b: Rgb): number {
  return contrastRatio(luminance(a), luminance(b))
}

/** *rgb* moved in lightness (lighter for dark mode) until it reaches 3:1 on *mode*'s background. */
function reachContrast(rgb: Rgb, mode: BrandAccentMode): Rgb {
  const bg = MODE_BACKGROUND[mode]
  if (rgbContrast(rgb, bg) >= BRAND_ACCENT_MIN_CONTRAST) return rgb
  const [h, s, l] = rgbToHsl(rgb)
  const dir = mode === 'dark' ? 1 : -1
  // Bounded: pure white and pure black both clear 3:1 on their stock backgrounds.
  for (let i = 1; i <= Math.ceil(1 / LIGHTNESS_STEP); i++) {
    const next = hslToRgb(h, s, Math.min(1, Math.max(0, l + dir * i * LIGHTNESS_STEP)))
    if (rgbContrast(next, bg) >= BRAND_ACCENT_MIN_CONTRAST) return next
  }
  return mode === 'dark' ? [255, 255, 255] : [0, 0, 0]
}

function hover(rgb: Rgb): Rgb {
  const [h, s, l] = rgbToHsl(rgb)
  return hslToRgb(h, s, l <= 1 - HOVER_STEP - 0.04 ? l + HOVER_STEP : l - HOVER_STEP)
}

function rgba([r, g, b]: Rgb, alpha: number): string {
  return `rgba(${r},${g},${b},${alpha})`
}

/** The accent family *color* gives *mode*, or `null` when *color* is not `#rrggbb`. */
export function deriveBrandAccent(color: unknown, mode: BrandAccentMode): BrandAccentFamily | null {
  const brand = parseHex(color)
  if (!brand) return null
  const accent = reachContrast(brand, mode)
  const black: Rgb = [0, 0, 0]
  const white: Rgb = [255, 255, 255]
  const fg = rgbContrast(accent, black) >= rgbContrast(accent, white) ? '#000000' : '#ffffff'
  const { subtle, glow } = MODE_ALPHAS[mode]
  const hex = toHex(accent)
  return {
    '--accent': hex,
    '--accent-fg': fg,
    '--accent-hover': toHex(hover(accent)),
    '--accent-subtle': rgba(brand, subtle),
    '--accent-glow': rgba(brand, glow),
    '--ring': hex,
  }
}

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
