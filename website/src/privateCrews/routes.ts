/**
 * The portal's addresses. The server serves the portal page for each prefix
 * here (`kiro_crew.private_crews.portal.SPA_PATHS` mirrors this list), so a
 * reload or a shared link lands on the same screen.
 */
export const ROUTES = {
  crews: '/crews',
  keys: '/keys',
  members: '/admin/members',
  runners: '/admin/runners',
  audit: '/admin/audit',
  settings: '/admin/settings',
  signIn: '/sign-in',
  setup: '/setup',
  setPassword: '/set-password',
} as const

/** The address that opens Crew `id`, landing on `path` inside it when given. */
export function openCrewPath(id: string, path?: string): string {
  const base = `${ROUTES.crews}/${encodeURIComponent(id)}/open`
  return path ? `${base}?${new URLSearchParams({ path })}` : base
}

export function settingsPath(section?: string): string {
  return section ? `${ROUTES.settings}/${encodeURIComponent(section)}` : ROUTES.settings
}

/** The hash routes of the portal before this one, onto today's paths. */
const LEGACY: Record<string, string> = {
  crews: ROUTES.crews,
  tokens: ROUTES.keys,
  'admin/members': ROUTES.members,
  'admin/runners': ROUTES.runners,
  'admin/audit': ROUTES.audit,
  'set-password': ROUTES.setPassword,
}

/**
 * The path a legacy `#/...` address means, or null for any other hash. A
 * set-password link (`/#/set-password?token=...`) keeps its query; an open
 * link (`#/open/<id>?path=`) becomes the Crew's open address.
 */
export function legacyHashRoute(hash: string): string | null {
  if (!hash.startsWith('#/')) return null
  const [rawPath, query = ''] = hash.slice(2).split('?')
  const path = rawPath.replace(/\/+$/, '')
  const params = new URLSearchParams(query)
  if (path.startsWith('open/')) {
    const id = decodeURIComponent(path.slice(5))
    return id ? openCrewPath(id, params.get('path') || undefined) : ROUTES.crews
  }
  if (path === 'admin/settings' || path.startsWith('admin/settings/')) {
    return settingsPath(path.slice('admin/settings/'.length) || undefined)
  }
  const target = LEGACY[path] ?? (path === '' ? ROUTES.crews : null)
  if (!target) return null
  return query ? `${target}?${query}` : target
}
