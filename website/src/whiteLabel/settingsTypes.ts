/**
 * The owner's view of `dashboard.white_label` (`GET`/`PUT /api/white-label`),
 * as Settings > Branding edits it.
 */

/** The config section, every field present. `logo`/`favicon` are file names
 *  the upload route sets; they are not editable through `PUT /api/white-label`. */
export interface WhiteLabelConfig {
  product_name: string
  short_name: string
  logo: string
  favicon: string
  theme_color: string
  /** Absent from an older gateway, which paints no brand accent. */
  brand_accent?: boolean
  lock_theme: boolean
  hidden_surfaces: string[]
  support_url: string
  show_powered_by: boolean
  /** Fields the organization manages for a hosted Crew (Private Shared Crews):
   *  read-only here, refused by the gateway. Absent from an older gateway. */
  managed_fields?: string[]
}

export interface WhiteLabelAsset {
  url: string
  bytes: number
  content_type: string
}

export type WhiteLabelAssetKind = 'logo' | 'favicon'

export interface WhiteLabelSettings {
  config: WhiteLabelConfig
  assets: Record<WhiteLabelAssetKind, WhiteLabelAsset | null>
}

/** What `PUT /api/white-label` accepts: any of the editable fields. */
export type WhiteLabelPatch = Partial<Omit<WhiteLabelConfig, 'logo' | 'favicon' | 'managed_fields'>>

/** Field length limits the gateway enforces; checked here first so a typo is
 *  caught in the field rather than after a round trip. */
export const PRODUCT_NAME_MAX = 40
export const SHORT_NAME_MAX = 16
/** Uploads above this are refused by the gateway (1 MiB). */
export const ASSET_MAX_BYTES = 1024 * 1024
/** Image types the gateway accepts; SVG is refused on purpose (script-capable). */
export const ASSET_TYPES: readonly string[] = ['image/png', 'image/jpeg', 'image/webp', 'image/x-icon', 'image/vnd.microsoft.icon']
export const ASSET_ACCEPT = '.png,.jpg,.jpeg,.webp,.ico,image/png,image/jpeg,image/webp,image/x-icon'

/** The query key Settings > Branding reads and writes. */
export const WHITE_LABEL_QUERY_KEY = ['whiteLabel'] as const
