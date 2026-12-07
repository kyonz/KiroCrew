/**
 * What a Crew's record means for the screens: what its viewer may do with it,
 * how its ghost reads its state, and how a browser opens it.
 */
import type { AvatarFaceState } from '../../lib/crewAvatarState'
import { safeHttpUrl } from '../../lib/safeUrl'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { PortalApiError, portalApi } from '../api'
import type { Crew, CrewState } from '../types'

export interface CrewPermissions {
  open: boolean
  start: boolean
  stop: boolean
  share: boolean
  rename: boolean
  runAs: boolean
  delete: boolean
}

/** What the viewer's `access` lets them do with `crew`. */
export function crewPermissions(crew: Pick<Crew, 'access' | 'kind'>): CrewPermissions {
  const access = crew.access
  const manage = access === 'owner' || access === 'admin'
  return {
    open: Boolean(access),
    start: Boolean(access),
    stop: manage,
    share: manage && crew.kind === 'team',
    rename: manage,
    runAs: manage,
    delete: manage,
  }
}

export const TRANSITIONAL: ReadonlySet<CrewState> = new Set(['provisioning', 'starting', 'stopping'])

/** The ghost's face for a Crew's state: at work while it moves, upset when it failed. */
export function avatarState(state: CrewState): AvatarFaceState {
  if (TRANSITIONAL.has(state)) return 'working'
  if (state === 'failed') return 'error'
  return 'idle'
}

export function isUp(crew: Pick<Crew, 'state' | 'connected'>): boolean {
  return crew.state === 'running' && crew.connected
}

/** The avatar record `CrewAvatar` draws for a Crew's server-chosen look. */
export function crewAvatar(crew: Pick<Crew, 'look'>): { kind: 'icon'; pose: string; bg: string } | undefined {
  return crew.look?.pose ? { kind: 'icon', pose: crew.look.pose, bg: crew.look.bg } : undefined
}

/**
 * Celebrate a person's first Crew coming up, once per person per browser:
 * true the first time it is asked for `memberId`.
 */
export function claimFirstRunning(memberId: string): boolean {
  const key = `kc-ghost-first-crew:${memberId}`
  if (safeGetItem(key)) return false
  return safeSetItem(key, '1')
}

export class PopupBlocked extends Error {
  constructor() {
    super('popup_blocked')
    this.name = 'PopupBlocked'
  }
}

/**
 * Open `crew` (at `path`) for this browser: the server mints a one-time link
 * that signs the browser in to the Crew. A new tab is opened synchronously,
 * inside the click, so a popup blocker lets it through; it is pointed at the
 * link once the server answers. `sameTab` (the open route) replaces this page.
 * Resolves to the URL opened; throws `PopupBlocked` after sending this tab
 * there when no new tab could be opened.
 */
export async function openCrewInBrowser(crew: Pick<Crew, 'id'>, { path = '', sameTab = false } = {}): Promise<string> {
  let tab: Window | null = null
  if (!sameTab) {
    tab = window.open('about:blank', '_blank')
    if (tab) tab.opener = null
  }
  try {
    const answer = await portalApi.openCrew(crew.id, path)
    const url = safeHttpUrl(answer.url)
    if (!url) throw new PortalApiError(0, 'bad_url', '')
    if (tab) tab.location.href = url
    else if (sameTab) window.location.replace(url)
    else {
      window.location.assign(url)
      throw new PopupBlocked()
    }
    return url
  } catch (err) {
    if (tab) tab.close()
    throw err
  }
}

/** The portal address that opens `crew` for whoever follows it. */
export function crewLink(crew: Pick<Crew, 'id'>, path = ''): string {
  const url = new URL(`/crews/${encodeURIComponent(crew.id)}/open`, window.location.origin)
  if (path) url.searchParams.set('path', path)
  return url.href
}
