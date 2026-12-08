import type { PrivateServerCrew } from '../api/client'
import type { AvatarFaceState } from '../lib/crewAvatarState'
import { i18nT } from '../i18n/t'

type CrewStateView = { label: string; variant: 'ok' | 'err' | 'warn' | 'aim' | 'muted'; face: AvatarFaceState }

/**
 * A private Crew's state in the server portal's own words and badge colours
 * (`privateCrews/crews/CrewCard`'s `CrewStateBadge`), so the same Crew reads the
 * same here and there: Running only once it answers through the relay.
 */
export function privateCrewState(crew: Pick<PrivateServerCrew, 'state' | 'connected'>): CrewStateView {
  switch (crew.state) {
    case 'running':
      return crew.connected
        ? { label: i18nT('privateCrews.crew.state_running'), variant: 'ok', face: 'idle' }
        : { label: i18nT('privateCrews.crew.state_connecting'), variant: 'warn', face: 'working' }
    case 'provisioning': return { label: i18nT('privateCrews.crew.state_provisioning'), variant: 'aim', face: 'working' }
    case 'starting': return { label: i18nT('privateCrews.crew.state_starting'), variant: 'aim', face: 'working' }
    case 'draining': return { label: i18nT('privateCrews.crew.state_draining'), variant: 'aim', face: 'working' }
    case 'stopping': return { label: i18nT('privateCrews.crew.state_stopping'), variant: 'aim', face: 'working' }
    case 'failed': return { label: i18nT('privateCrews.crew.state_failed'), variant: 'err', face: 'error' }
    default: return { label: i18nT('privateCrews.crew.state_stopped'), variant: 'muted', face: 'idle' }
  }
}

/** The person's role in a private server's Crew, for its row: Owner, "Shared by
 *  <owner>" (Teammate when the server named nobody), or nothing for an admin's view. */
export function privateCrewRole(crew: Pick<PrivateServerCrew, 'access' | 'ownerName'>): string {
  if (crew.access === 'owner') return i18nT('components.hostedCrews.role_owner')
  if (crew.access !== 'teammate') return ''
  return crew.ownerName
    ? i18nT('components.privateServers.shared_by', { name: crew.ownerName })
    : i18nT('components.hostedCrews.role_teammate')
}
