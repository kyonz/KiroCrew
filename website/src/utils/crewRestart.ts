import { useSyncExternalStore } from 'react'

/** A hosted Crew's drain, as its gateway's `crew_restart` frame says it
 *  (`kiro_crew/hosted_drain.py`): `draining` while running work finishes and no
 *  new turn starts, `restarting` once it has and the stop comes next. `reason`
 *  says what follows the stop: the Crew comes back (`restart`) or stays down
 *  (`stop`).
 *
 *  The frame is one-shot, and a Crew that comes back after a restart is a new
 *  gateway with no drain to report, so the phase is forgotten whenever a socket
 *  opens (`clearCrewRestart`); a Crew still draining sends it again on that
 *  socket. Kept outside the Redux store: the shell banner and the offline cause
 *  are its only readers. It sits outside hooks/websocket/ so the banner reads it
 *  directly: that directory is reached only through the useWebSocket facade,
 *  which the shell's tests replace with a mock. */
export type CrewRestartPhase = 'draining' | 'restarting'
export type CrewRestartReason = 'restart' | 'stop'
export interface CrewRestart { phase: CrewRestartPhase; reason: CrewRestartReason }

let current: CrewRestart | null = null
const listeners = new Set<() => void>()

function set(next: CrewRestart | null): void {
  if (current === next || (current && next && current.phase === next.phase && current.reason === next.reason)) return
  current = next
  for (const listener of listeners) listener()
}

/** Fold one `crew_restart` frame's data in; a phase this bundle does not know clears it. */
export function applyCrewRestartFrame(data: unknown): void {
  const d = (data ?? {}) as { phase?: unknown; reason?: unknown }
  if (d.phase !== 'draining' && d.phase !== 'restarting') {
    set(null)
    return
  }
  set({ phase: d.phase, reason: d.reason === 'restart' ? 'restart' : 'stop' })
}

/** A socket opened: whatever drain the last gateway reported is over, or is reported again. */
export function clearCrewRestart(): void {
  set(null)
}

export function crewRestartNow(): CrewRestart | null {
  return current
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

export function useCrewRestart(): CrewRestart | null {
  return useSyncExternalStore(subscribe, crewRestartNow, crewRestartNow)
}
