import { afterEach, describe, it, expect } from 'vitest'
import { applyCrewRestartFrame, clearCrewRestart, crewRestartNow } from './crewRestart'

afterEach(() => { clearCrewRestart() })

describe('the crew_restart frame', () => {
  it('keeps the phase and reason it names, and clears on anything else', () => {
    applyCrewRestartFrame({ phase: 'draining', reason: 'restart', remaining_seconds: 600 })
    expect(crewRestartNow()).toEqual({ phase: 'draining', reason: 'restart' })
    // A reason this bundle does not know reads as a stop, the wording that promises less.
    applyCrewRestartFrame({ phase: 'restarting', reason: 'later' })
    expect(crewRestartNow()).toEqual({ phase: 'restarting', reason: 'stop' })
    applyCrewRestartFrame({ phase: '' })
    expect(crewRestartNow()).toBeNull()
    applyCrewRestartFrame(null)
    expect(crewRestartNow()).toBeNull()
  })
})
