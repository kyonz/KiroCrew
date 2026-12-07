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
 * - the accent colour: the dashboard's own brand accent
 *   (`whiteLabel/brandAccent.ts`), painted per mode by `applyBrandAccent`, so an
 *   organization colour derives the same accent family here, on a hosted Crew's
 *   dashboard and in the portal's web components (which run a copy of its core).
 */
import type { Branding } from '../hooks/useBranding'
import { readWhiteLabel } from '../whiteLabel/whiteLabel'
import type { ServerInfo } from './types'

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
