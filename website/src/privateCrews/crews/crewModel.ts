/**
 * What a Crew's record means for the screens: what its viewer may do with it,
 * how its ghost reads its state, and how a browser opens it.
 */
import type { AvatarFaceState } from '../../lib/crewAvatarState'
import { safeHttpUrl } from '../../lib/safeUrl'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { PortalApiError, portalApi } from '../api'
import { openCrewPath } from '../routes'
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

/** Whether `crew` is shared with its viewer: a teammate's always is, and an
 *  admin's is when a share names them too. Groups the Crew and words its card
 *  as shared, while `access` keeps saying what the viewer may do with it. */
export function sharedWithViewer(crew: Pick<Crew, 'access' | 'shared_with_you'>): boolean {
  return crew.access === 'teammate' || Boolean(crew.shared_with_you)
}

/** Whether `crew` is shared at all: with its viewer, or (its owner's or an
 *  admin's view) with anyone. Every Crew can be shared; this says whether it is. */
export function isShared(crew: Pick<Crew, 'access' | 'shared_with_you' | 'share_count'>): boolean {
  return sharedWithViewer(crew) || (crew.share_count ?? 0) > 0
}

/** What the viewer's `access` lets them do with `crew`. */
export function crewPermissions(crew: Pick<Crew, 'access' | 'can_open'>): CrewPermissions {
  const access = crew.access
  const manage = access === 'owner' || access === 'admin'
  return {
    // An admin reaches every Crew here but opens only one shared with them.
    open: crew.can_open ?? Boolean(access),
    start: Boolean(access),
    stop: manage,
    share: manage,
    rename: manage,
    runAs: manage,
    delete: manage,
  }
}

export const TRANSITIONAL: ReadonlySet<CrewState> = new Set(['provisioning', 'starting', 'draining', 'stopping'])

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
 * Open `crew` (at `path`) for this browser.
 *
 * From a page (`sameTab` false): a new tab is opened synchronously, inside the
 * click, so a popup blocker lets it through, on the portal's own open address
 * (`/crews/<id>/open`). That page holds the portal's themed ghost loader while
 * a stopped Crew starts and only then hands the tab to the Crew, so the person
 * never sits on the Crew's own boot shell. Throws `PopupBlocked` after sending
 * this tab there when no new tab could be opened.
 *
 * On the open page itself (`sameTab`): the server mints a one-time link that
 * signs the browser in to the Crew, and this page is replaced by it.
 * Resolves to the URL opened.
 */
export async function openCrewInBrowser(crew: Pick<Crew, 'id'>, { path = '', sameTab = false } = {}): Promise<string> {
  if (!sameTab) {
    const target = openCrewPath(crew.id, path || undefined)
    const tab = window.open(target, '_blank')
    if (!tab) {
      window.location.assign(target)
      throw new PopupBlocked()
    }
    tab.opener = null
    return target
  }
  const answer = await portalApi.openCrew(crew.id, path)
  const url = safeHttpUrl(answer.url)
  if (!url) throw new PortalApiError(0, 'bad_url', '')
  window.location.replace(url)
  return url
}

/** The portal address that opens `crew` for whoever follows it. */
export function crewLink(crew: Pick<Crew, 'id'>, path = ''): string {
  const url = new URL(`/crews/${encodeURIComponent(crew.id)}/open`, window.location.origin)
  if (path) url.searchParams.set('path', path)
  return url.href
}
