/**
 * Private Shared Crews servers this gateway connected to: the list, each one's
 * Crews, and the two things that leave this page (sign in on the server, open a
 * Crew), over `handlers/private_servers.py`.
 *
 * Owner-only reads. A build that keeps the feature off (404 `PRIVATE_SERVERS_OFF`)
 * or a session that is not the owner (403 `owner_only`) reads as `hidden`, so the
 * section renders nothing there, as the Shared with me card does. So does a read
 * that got no answer at all (the gateway is down, which the page says elsewhere).
 */
import { useQuery } from '@tanstack/react-query'
import { api, ApiError, type PrivateServer, type PrivateServerCrews } from '../api/client'
import { parseErrorCode } from '../utils/errorReport'
import { isElectron } from '../lib/electron'
import { i18nT } from '../i18n/t'

export const PRIVATE_SERVERS_KEY = ['private-servers'] as const
export const PRIVATE_SERVER_CREWS_KEY = ['private-servers', 'crews'] as const

/** How often the Crews are read again while the page is open: their states change
 *  on the server, and nothing here is told. */
export const PRIVATE_SERVER_CREWS_POLL_MS = 60_000

/** How often the connect dialog asks whether the sign-in in the other tab finished. */
export const CONNECT_STATUS_POLL_MS = 1_500

const HIDDEN_CODES = new Set(['PRIVATE_SERVERS_OFF', 'owner_only'])

/** The refusal code of a failed call, or `''`. */
export function privateServerErrorCode(err: unknown): string {
  return parseErrorCode(err instanceof ApiError ? err.body : undefined) ?? ''
}

function hiddenBy(err: unknown): boolean {
  return !(err instanceof ApiError) || HIDDEN_CODES.has(privateServerErrorCode(err))
}

export function usePrivateServers(enabled = true): {
  hidden: boolean
  loading: boolean
  servers: PrivateServer[]
  error: unknown
} {
  const q = useQuery({
    queryKey: PRIVATE_SERVERS_KEY,
    queryFn: () => api.privateServers(),
    enabled,
    retry: (count, err) => !hiddenBy(err) && count < 1,
  })
  const hidden = !enabled || (q.isError && !q.data && hiddenBy(q.error))
  return {
    hidden,
    loading: q.isPending && enabled,
    servers: q.data?.servers ?? [],
    error: hidden ? null : q.error,
  }
}

export function usePrivateServerCrews(enabled: boolean): {
  byServer: Map<string, PrivateServerCrews>
  loading: boolean
  failed: boolean
} {
  const q = useQuery({
    queryKey: PRIVATE_SERVER_CREWS_KEY,
    queryFn: () => api.privateServerCrews(),
    enabled,
    refetchInterval: PRIVATE_SERVER_CREWS_POLL_MS,
  })
  return {
    byServer: new Map((q.data?.servers ?? []).map(s => [s.id, s])),
    loading: q.isPending && enabled,
    failed: q.isError,
  }
}

/** The origin the gateway sends the sign-in back to: this page's own. The gateway
 *  takes it only when it is loopback, and otherwise has the server show a code. */
export function connectOrigin(): string {
  return window.location.origin
}

/** A dashboard on loopback gets the code back by itself; anywhere else (a phone, a
 *  browser on another computer) the person types it. Said up front, so the
 *  dialog shows the code field before the server does. */
export function expectsPastedCode(hostname: string = window.location.hostname): boolean {
  const host = hostname.replace(/^\[|\]$/g, '').toLowerCase()
  return !(host === 'localhost' || host === '::1' || /^127(?:\.\d{1,3}){3}$/.test(host))
}

export type TabResult = { ok: true } | { ok: false; error: string }

/**
 * Open what `getUrl` answers in a new tab, from inside a click.
 *
 * A browser blocks a `window.open` made after an await, so the tab is opened at
 * once on a blank page with its opener cut and sent on when the gateway answered,
 * or closed when it refused. The desktop app hands every `window.open` to the
 * system browser and has no blocker, so there the address is opened once known.
 * Never throws.
 */
export async function openInNewTab(getUrl: () => Promise<string>): Promise<TabResult> {
  if (isElectron) {
    try {
      window.open(await getUrl(), '_blank', 'noopener')
      return { ok: true }
    } catch (err) {
      return { ok: false, error: privateServerErrorCode(err) || 'UNAVAILABLE' }
    }
  }
  const tab = window.open('about:blank', '_blank')
  if (!tab) return { ok: false, error: 'POPUP_BLOCKED' }
  try {
    tab.opener = null
  } catch { /* already cut */ }
  try {
    tab.location.replace(await getUrl())
    return { ok: true }
  } catch (err) {
    tab.close()
    return { ok: false, error: privateServerErrorCode(err) || 'UNAVAILABLE' }
  }
}

/** The desktop app's bridge that opens a private server's Crew in a window of the app. */
type PrivateCrewBridge = { open: (url: string) => Promise<{ ok: boolean; error?: string }> }

function privateCrewBridge(): PrivateCrewBridge | null {
  const b = (window as { privateCrewAPI?: Partial<PrivateCrewBridge> }).privateCrewAPI
  return b && typeof b.open === 'function' ? (b as PrivateCrewBridge) : null
}

/**
 * Open a private server's Crew at what `getUrl` answers (the gateway's open).
 *
 * In the desktop app the Crew opens in a window of the app (`privateCrewAPI`,
 * `electron/private-crew-window.js`), as a relay Crew does, never in the system
 * browser; a shell too old to have the bridge still hands it to the browser. In
 * a browser it opens in a new tab, as every Remote Crew does there
 * (`openInNewTab`). Never throws.
 */
export async function openPrivateCrew(getUrl: () => Promise<string>): Promise<TabResult> {
  const bridge = privateCrewBridge()
  if (!bridge) return openInNewTab(getUrl)
  try {
    const res = await bridge.open(await getUrl())
    // The window's own refusals (a link off a Crew domain) read as the generic one.
    return res && res.ok ? { ok: true } : { ok: false, error: 'UNAVAILABLE' }
  } catch (err) {
    return { ok: false, error: privateServerErrorCode(err) || 'UNAVAILABLE' }
  }
}

/** Plain text for a refusal the private server routes answer. */
export function privateServerRefusalText(code: string, fallback?: string): string {
  switch (code) {
    case 'INVALID_URL': return i18nT('components.privateServers.refusal_invalid_url')
    case 'NOT_A_SERVER': return i18nT('components.privateServers.refusal_not_a_server')
    case 'UNREACHABLE': return i18nT('components.privateServers.refusal_unreachable')
    case 'SIGNED_OUT': return i18nT('components.privateServers.refusal_signed_out')
    case 'FLOW_EXPIRED': return i18nT('components.privateServers.refusal_flow_expired')
    case 'INVALID_CODE': return i18nT('components.privateServers.refusal_invalid_code')
    case 'ACCESS_DENIED': return i18nT('components.privateServers.refusal_declined')
    case 'TOO_MANY_SERVERS': return i18nT('components.privateServers.refusal_too_many')
    case 'POPUP_BLOCKED': return i18nT('components.relayCrews.refusal_popup_blocked')
    case 'CREW_NOT_FOUND': return i18nT('components.privateServers.refusal_crew_gone')
    default: return fallback || i18nT('components.privateServers.refusal_generic')
  }
}
