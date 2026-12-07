/**
 * One brand colour to the dashboard's accent tokens, with the formula the
 * dashboard and the Private Shared Crews portal paint their own accent with
 * (website/src/whiteLabel/brandAccentCore.js), so a host that passes the same
 * colour to every surface gets the same accent on each.
 */
import { deriveBrandAccent, type BrandAccentFamily, type BrandAccentMode } from '../../../website/src/whiteLabel/brandAccentCore.js'

export type { BrandAccentFamily }

/** The mode a `system` (or absent) mode resolves to in this browser right now. */
export function resolvedMode(mode: 'light' | 'dark' | 'system' | undefined): BrandAccentMode {
  if (mode === 'light' || mode === 'dark') return mode
  const media = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(prefers-color-scheme: dark)')
    : null
  return media?.matches ? 'dark' : 'light'
}

/**
 * The accent tokens `color` (`#rrggbb`) gives `mode`, ready for `setTheme({tokens})`
 * or for a host page's own CSS, or `null` when `color` is not `#rrggbb`.
 */
export function brandTokens(color: string, mode: 'light' | 'dark' | 'system' = 'system'): BrandAccentFamily | null {
  return deriveBrandAccent(color, resolvedMode(mode))
}
