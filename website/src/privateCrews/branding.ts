/**
 * The server's organization branding (`GET /api/v1/info`) mapped onto the
 * dashboard's own branding seams, so every shared component reads it the way
 * it reads a white-labelled gateway's:
 *
 * - the product name: the server writes `<meta name="kirocrew-product-name">`
 *   into the page (`whiteLabel/runtimeProductName.ts` applies it before i18n);
 * - the rail's name and logo, and the white label (`useBranding`,
 *   `useWhiteLabel`): `brandingFromInfo` feeds `BrandingValueProvider`;
 * - the ghost mascot: `whiteLabel.mascot`, which the onboarding aside, the
 *   looking ghost and the first-run confetti read;
 * - the accent colour: `accentTokens` writes the theme's accent tokens on the
 *   document, as concrete colours (see `hooks/themeCss.ts` on why a token must
 *   never be a `color-mix()` expression).
 */
import type { Branding } from '../hooks/useBranding'
import { relativeLuminance } from '../lib/iconContrast'
import { readWhiteLabel } from '../whiteLabel/whiteLabel'
import type { ServerInfo } from './types'

const HEX = /^#([0-9a-fA-F]{6})$/

/** A same-origin path or an `https://` URL; anything else draws no logo. */
export function safeLogoUrl(value: string | null | undefined): string {
  const v = (value ?? '').trim()
  if (v.startsWith('/') && !v.startsWith('//')) return v
  try {
    return new URL(v).protocol === 'https:' ? v : ''
  } catch {
    return ''
  }
}

export function brandingFromInfo(info: ServerInfo | undefined, productName: string): Partial<Branding> {
  if (!info) return { botName: productName }
  const whiteLabel = readWhiteLabel({
    active: Boolean(info.logo_url || info.accent_color || info.product_name),
    product_name: info.product_name,
    short_name: info.short_name ?? '',
    lock_theme: info.lock_theme,
    hidden_surfaces: info.hidden_surfaces,
    support_url: info.support_url ?? '',
    show_powered_by: info.show_powered_by,
    theme_color: info.accent_color ?? '',
    mascot: info.mascot,
  })
  return {
    botName: info.product_name || productName,
    avatar: safeLogoUrl(info.logo_url),
    whiteLabel,
  }
}

function rgb(hex: string): [number, number, number] | null {
  const m = HEX.exec(hex)
  if (!m) return null
  const n = parseInt(m[1], 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function toHex([r, g, b]: [number, number, number]): string {
  return `#${[r, g, b].map(c => Math.round(c).toString(16).padStart(2, '0')).join('')}`
}

/** The accent tokens a `#rrggbb` organization colour sets, or null for any other value. */
export function accentTokens(color: string | null | undefined): Record<string, string> | null {
  const c = rgb((color ?? '').trim())
  if (!c) return null
  const lum = relativeLuminance(c[0], c[1], c[2])
  // Hover lifts a dark accent toward white and deepens a light one.
  const toward = lum > 0.5 ? 0 : 255
  const hover = toHex(c.map(v => v * 0.85 + toward * 0.15) as [number, number, number])
  const [r, g, b] = c
  return {
    '--accent': toHex(c),
    '--accent-hover': hover,
    '--accent-subtle': `rgba(${r},${g},${b},.14)`,
    '--accent-glow': `rgba(${r},${g},${b},.22)`,
    '--ring': toHex(c),
    // 0.179: where black and white text meet in contrast (hooks/themeCss.ts).
    '--accent-fg': lum > 0.179 ? '#000' : '#fff',
  }
}

/** Apply (or, with no colour, clear) the organization accent on `root`. */
export function applyAccent(color: string | null | undefined, root: HTMLElement = document.documentElement): void {
  const tokens = accentTokens(color)
  for (const name of ['--accent', '--accent-hover', '--accent-subtle', '--accent-glow', '--ring', '--accent-fg']) {
    if (tokens) root.style.setProperty(name, tokens[name])
    else root.style.removeProperty(name)
  }
}
