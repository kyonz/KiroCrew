/**
 * The dashboard's white label (`dashboard.white_label`), as the gateway
 * serves it on `GET /api/dashboard/branding` and on the owner's
 * `GET /api/white-label`.
 *
 * The wire is read defensively: a field of the wrong type, an older gateway
 * that sends no `white_label` at all, or a URL that is not what the field
 * allows reads as the stock value, so a malformed answer can only leave the
 * dashboard looking stock, never half-branded or pointing a link somewhere
 * unexpected.
 *
 * Spec: docs/system-specs/modules/white-label.md ("Frontend").
 */

/** `white_label` on `GET /api/dashboard/branding`. Every field optional on the wire. */
export interface WhiteLabelWire {
  active?: boolean
  product_name?: string
  short_name?: string
  /** `/api/white-label/assets/logo?v=<hash>`, or "" when none is uploaded. */
  logo_url?: string
  favicon_url?: string
  theme_color?: string
  /** The theme colour is also the dashboard's accent. Absent (older gateway) = on. */
  brand_accent?: boolean
  lock_theme?: boolean
  hidden_surfaces?: string[]
  support_url?: string
  show_powered_by?: boolean
  /** The ghost mascot; a Private Shared Crews server's `branding.mascot`. */
  mascot?: boolean
  /** The organization manages some fields (a Crew hosted by Private Shared Crews). */
  managed?: boolean
  managed_fields?: string[]
}

/** The white label as the dashboard uses it. */
export interface WhiteLabel {
  /** A product name, logo, favicon or theme colour is set. */
  active: boolean
  /** "" = the stock name. */
  productName: string
  shortName: string
  logoUrl: string
  faviconUrl: string
  themeColor: string
  /** Paint `themeColor` as the dashboard's accent (`brandAccent.ts`). */
  brandAccent: boolean
  lockTheme: boolean
  /** Nav ids of the surfaces the rail, search and routes leave out. */
  hiddenSurfaces: readonly string[]
  /** An absolute https URL, or "". */
  supportUrl: string
  showPoweredBy: boolean
  /** Draw the Kiro ghost mascot (the onboarding aside, the looking ghost, the
   *  first-run confetti). Off, those surfaces draw the product's plain mark. */
  mascot: boolean
}

export const STOCK_WHITE_LABEL: WhiteLabel = Object.freeze({
  active: false,
  productName: '',
  shortName: '',
  logoUrl: '',
  faviconUrl: '',
  themeColor: '',
  brandAccent: true,
  lockTheme: false,
  hiddenSurfaces: Object.freeze([]) as readonly string[],
  supportUrl: '',
  showPoweredBy: true,
  mascot: true,
})

/** The same nav-id shape the gateway validates (`hidden_surfaces`). */
const NAV_ID = /^[a-z0-9][a-z0-9_.-]{0,63}$/
const HEX_COLOR = /^#[0-9a-fA-F]{6}$/
/** Upper bound the gateway enforces too; a longer list is not one it wrote. */
const MAX_HIDDEN_SURFACES = 64

/**
 * Surfaces a white label can never hide. Hiding Sessions would leave nowhere
 * for `/` to land (it redirects there), and hiding Settings would take away the
 * Branding tab that un-hides it.
 */
export const NON_HIDEABLE_SURFACES: ReadonlySet<string> = new Set(['chat', 'settings'])

const str = (v: unknown): string => (typeof v === 'string' ? v.trim() : '')

/** Only an https URL may become a support link: anything else is a typo or a
 *  `javascript:` smuggle, and no link is safer than either. */
export function isSupportUrl(value: string): boolean {
  try {
    return new URL(value).protocol === 'https:'
  } catch {
    return false
  }
}

/** An asset URL is a same-origin path the gateway minted (`/api/...`), never
 *  another origin or a protocol-relative `//host`. */
function assetPath(v: unknown): string {
  const s = str(v)
  return s.startsWith('/') && !s.startsWith('//') ? s : ''
}

export function isHexColor(value: string): boolean {
  return HEX_COLOR.test(value)
}

export function isNavId(value: string): boolean {
  return NAV_ID.test(value)
}

/** Read `white_label` from a branding answer; anything malformed reads as stock. */
export function readWhiteLabel(wire: unknown): WhiteLabel {
  if (!wire || typeof wire !== 'object') return STOCK_WHITE_LABEL
  const w = wire as Record<string, unknown>
  const hidden = Array.isArray(w.hidden_surfaces)
    ? w.hidden_surfaces.filter((id): id is string => typeof id === 'string' && isNavId(id)).slice(0, MAX_HIDDEN_SURFACES)
    : []
  const supportUrl = str(w.support_url)
  const themeColor = str(w.theme_color)
  return {
    active: w.active === true,
    productName: str(w.product_name),
    shortName: str(w.short_name),
    logoUrl: assetPath(w.logo_url),
    faviconUrl: assetPath(w.favicon_url),
    themeColor: isHexColor(themeColor) ? themeColor : '',
    // Default on: only an explicit false keeps the theme's own accent.
    brandAccent: w.brand_accent !== false,
    lockTheme: w.lock_theme === true,
    hiddenSurfaces: hidden,
    supportUrl: isSupportUrl(supportUrl) ? supportUrl : '',
    // Default on: only an explicit false turns the credit off.
    showPoweredBy: w.show_powered_by !== false,
    // Default on, like the credit: only an explicit false hides the ghosts.
    mascot: w.mascot !== false,
  }
}

/** Whether the white label hides this surface. A non-hideable one never is. */
export function isSurfaceHidden(navId: string, hidden: readonly string[]): boolean {
  return !NON_HIDEABLE_SURFACES.has(navId) && hidden.includes(navId)
}

/**
 * The hidden surface a path belongs to, if any: the route itself or anything
 * under it. `/projects` owns `/projects/abc`, never `/projectsX`.
 */
export function hiddenSurfaceForPath(
  pathname: string,
  hidden: readonly string[],
  surfaces: readonly { navId: string; route: string }[],
): string | null {
  if (hidden.length === 0) return null
  for (const s of surfaces) {
    if (!isSurfaceHidden(s.navId, hidden) || s.route === '/' || !s.route) continue
    if (pathname === s.route || pathname.startsWith(`${s.route}/`)) return s.navId
  }
  return null
}
