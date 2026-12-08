/**
 * The embedding catalogue: which dashboard components a host console may frame,
 * and the `/embed/*` route each one lives at.
 *
 * The ids are a fixed, shared contract: the gateway lists the same five in
 * `GET /api/embed/catalog` and validates token `components` against them, and
 * `packages/kirocrew-embed` builds iframe URLs from them. Adding one is a change
 * on all three sides (`embedProtocolParity.test.ts` pins the SDK copy).
 */
import { matchPath } from 'react-router-dom'

export const EMBED_COMPONENT_IDS = ['chat', 'sessions', 'settings', 'projects', 'channels'] as const
export type EmbedComponentId = (typeof EMBED_COMPONENT_IDS)[number]

export interface EmbedCatalogEntry {
  readonly id: EmbedComponentId
  /** The react-router pattern the component renders at. */
  readonly route: string
  /** The catalog key of the component's display name. */
  readonly labelKey: string
  /** Whether the session tab strip belongs above it (the chat surfaces and their settings). */
  readonly tabStrip: boolean
  /** Whether a narrow frame draws it in the phone form, as the dashboard does
   *  below 768px. The chat surfaces stay desktop at any width (the IDE plugins'
   *  side panels: Enter sends, the full icon row shows); a page with a list
   *  beside a detail cannot share a narrow frame's width and drills in instead. */
  readonly phoneForm: boolean
}

export const EMBED_CATALOG: readonly EmbedCatalogEntry[] = [
  { id: 'chat', route: '/embed/chat/:slug?', labelKey: 'embed.components.chat', tabStrip: true, phoneForm: false },
  { id: 'sessions', route: '/embed/sessions', labelKey: 'embed.components.sessions', tabStrip: true, phoneForm: false },
  { id: 'settings', route: '/embed/settings', labelKey: 'embed.components.settings', tabStrip: true, phoneForm: false },
  { id: 'projects', route: '/embed/projects', labelKey: 'embed.components.projects', tabStrip: false, phoneForm: true },
  { id: 'channels', route: '/embed/channels', labelKey: 'embed.components.channels', tabStrip: false, phoneForm: true },
]

/** Whether *pathname* is an embed frame held to the desktop form however narrow
 *  it is: every `/embed/` path except a component drawn in the phone form. */
export function embedFrameKeepsDesktopForm(pathname: string): boolean {
  if (!pathname.startsWith('/embed/')) return false
  return !EMBED_CATALOG.some(e => e.phoneForm && matchPath(e.route, pathname))
}

/** A chat slug as it may appear in an embed path. */
export const EMBED_SLUG_RE = /^[A-Za-z0-9._:-]{1,128}$/

export function isEmbedComponentId(value: unknown): value is EmbedComponentId {
  return typeof value === 'string' && (EMBED_COMPONENT_IDS as readonly string[]).includes(value)
}

export function embedCatalogEntry(id: EmbedComponentId): EmbedCatalogEntry {
  return EMBED_CATALOG.find(e => e.id === id)!
}

/** The `/embed/*` path that shows *id*, with *slug* for the chat component. */
export function embedPath(id: EmbedComponentId, slug?: string | null): string {
  if (id === 'chat' && slug) return `/embed/chat/${encodeURIComponent(slug)}?sid=${encodeURIComponent(slug)}`
  return `/embed/${id}`
}

/** Which component *pathname* shows, and its slug, or `null` off the catalogue. */
export function embedComponentForPath(pathname: string): { id: EmbedComponentId; slug?: string } | null {
  for (const entry of EMBED_CATALOG) {
    const match = matchPath(entry.route, pathname)
    if (!match) continue
    const slug = match.params.slug
    return slug ? { id: entry.id, slug } : { id: entry.id }
  }
  return null
}

/**
 * Whether a token scoped to *allowed* may show *id*. An empty list means every
 * component, as `dashboard.embedding.components` defines it.
 */
export function embedComponentAllowed(id: EmbedComponentId, allowed: readonly string[]): boolean {
  return allowed.length === 0 || allowed.includes(id)
}
