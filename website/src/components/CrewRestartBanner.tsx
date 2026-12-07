import { useAppSelector } from '../store'
import { useCrewRestart, type CrewRestart } from '../utils/crewRestart'
import type { OfflineCause } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'
import StatusNotice from './StatusNotice'

/** The words for a hosted Crew's drain and restart, or null when there is none.
 *  While the Crew drains its running work finishes and new messages wait; once
 *  its socket drops for the restart, the offline cause carries on the story
 *  until the new Crew answers. */
export function crewRestartCopy(restart: CrewRestart | null, offlineCause: OfflineCause | null): string | null {
  if (offlineCause === 'restarting') return i18nT('app.crew_restarting') as string
  if (!restart) return null
  if (restart.phase === 'draining') {
    return i18nT(restart.reason === 'restart' ? 'app.crew_restart_draining' : 'app.crew_stop_draining') as string
  }
  return i18nT(restart.reason === 'restart' ? 'app.crew_restarting' : 'app.crew_stopping') as string
}

/** A shell notice while a Private Shared Crews server drains or restarts this
 *  Crew. A status, not an error: nothing failed, and work in progress is kept. */
export default function CrewRestartBanner() {
  const restart = useCrewRestart()
  const offlineCause = useAppSelector(s => (s.dashboard.connected ? null : s.dashboard.offlineCause))
  const message = crewRestartCopy(restart, offlineCause)
  if (!message) return null
  return <StatusNotice testId="crew-restart-banner" tone="info" message={message} className="mx-3 mt-2 shrink-0" />
}
