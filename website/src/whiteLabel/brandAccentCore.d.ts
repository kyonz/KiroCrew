// Types for the dependency-free brand accent core (brandAccentCore.js).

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
export const BRAND_ACCENT_MIN_CONTRAST: number

/** WCAG contrast between two sRGB colours. */
export function rgbContrast(a: readonly [number, number, number], b: readonly [number, number, number]): number

/** The accent family *color* gives *mode*, or `null` when *color* is not `#rrggbb`. */
export function deriveBrandAccent(color: unknown, mode: BrandAccentMode): BrandAccentFamily | null
