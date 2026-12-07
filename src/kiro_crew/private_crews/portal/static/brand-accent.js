// The brand accent derivation: one `#rrggbb` brand colour turned into the
// accent family (`--accent`, `--accent-fg`, `--accent-hover`, `--accent-subtle`,
// `--accent-glow`, `--ring`) for one mode. The rules are documented on
// `brandAccent.ts`, which paints the result on the dashboard.
//
// This is a plain, dependency-free ES module on purpose: the Private Shared
// Crews portal's framework-free web components run it unbuilt, from a
// byte-for-byte copy at src/kiro_crew/private_crews/portal/static/brand-accent.js,
// so a brand colour derives the same family on both. Change it here, then copy
// it there; test_private_crews_portal.py fails while the copy differs, and
// brandAccentParity.test.ts pins the two outputs equal.

/** WCAG's minimum for meaningful non-text content (a button fill, a focus ring). */
export const BRAND_ACCENT_MIN_CONTRAST = 3

/** The stock palettes' page backgrounds (`--bg`), the surface the accent sits on. */
const MODE_BACKGROUND = {
  dark: [0x12, 0x14, 0x1a],
  light: [0xfa, 0xfa, 0xfa],
}
/** The stock palettes' `--accent-subtle` / `--accent-glow` alphas. */
const MODE_ALPHAS = {
  dark: { subtle: 0.2, glow: 0.35 },
  light: { subtle: 0.12, glow: 0.18 },
}
const LIGHTNESS_STEP = 0.005
const HOVER_STEP = 0.08
const HEX = /^#([0-9a-f]{6})$/i

function parseHex(value) {
  if (typeof value !== 'string') return null
  const m = HEX.exec(value.trim())
  if (!m) return null
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff]
}

function toHex([r, g, b]) {
  return `#${[r, g, b].map(c => c.toString(16).padStart(2, '0')).join('')}`
}

function rgbToHsl([r, g, b]) {
  const rn = r / 255
  const gn = g / 255
  const bn = b / 255
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const l = (max + min) / 2
  if (max === min) return [0, 0, l]
  const d = max - min
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  let h
  if (max === rn) h = (gn - bn) / d + (gn < bn ? 6 : 0)
  else if (max === gn) h = (bn - rn) / d + 2
  else h = (rn - gn) / d + 4
  return [h / 6, s, l]
}

function hueToChannel(p, q, t) {
  let x = t
  if (x < 0) x += 1
  if (x > 1) x -= 1
  if (x < 1 / 6) return p + (q - p) * 6 * x
  if (x < 1 / 2) return q
  if (x < 2 / 3) return p + (q - p) * (2 / 3 - x) * 6
  return p
}

function hslToRgb(h, s, l) {
  const to255 = v => Math.round(Math.min(1, Math.max(0, v)) * 255)
  if (s === 0) return [to255(l), to255(l), to255(l)]
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s
  const p = 2 * l - q
  return [to255(hueToChannel(p, q, h + 1 / 3)), to255(hueToChannel(p, q, h)), to255(hueToChannel(p, q, h - 1 / 3))]
}

/** sRGB channel (0-255) to linear light, per the WCAG relative-luminance definition. */
function linearize(channel) {
  const s = channel / 255
  return s <= 0.04045 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4)
}

function luminance([r, g, b]) {
  return 0.2126 * linearize(r) + 0.7152 * linearize(g) + 0.0722 * linearize(b)
}

/** WCAG contrast between two sRGB colours. */
export function rgbContrast(a, b) {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/** *rgb* moved in lightness (lighter for dark mode) until it reaches 3:1 on *mode*'s background. */
function reachContrast(rgb, mode) {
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

function hover(rgb) {
  const [h, s, l] = rgbToHsl(rgb)
  return hslToRgb(h, s, l <= 1 - HOVER_STEP - 0.04 ? l + HOVER_STEP : l - HOVER_STEP)
}

function rgba([r, g, b], alpha) {
  return `rgba(${r},${g},${b},${alpha})`
}

/** The accent family *color* gives *mode* (`'dark'` or `'light'`), or `null` when *color* is not `#rrggbb`. */
export function deriveBrandAccent(color, mode) {
  const brand = parseHex(color)
  if (!brand) return null
  const accent = reachContrast(brand, mode)
  const fg = rgbContrast(accent, [0, 0, 0]) >= rgbContrast(accent, [255, 255, 255]) ? '#000000' : '#ffffff'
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
