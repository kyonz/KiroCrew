import { describe, it, expect } from 'vitest'
import { CLOSE_CREW_RESTARTING, classifyClose, nextOfflineCause } from './relayClose'
import { offlineReason } from '../../utils/offlineReason'
import en from '../../i18n/locales/en.manual.json'

describe('the restart close', () => {
  it('reads 4412 as restarting, and keeps it until the relay says the Crew is gone', () => {
    expect(CLOSE_CREW_RESTARTING).toBe(4412)
    expect(classifyClose(4412)).toBe('restarting')
    expect(nextOfflineCause(undefined, 'restarting', 4412, false)).toBe('restarting')
    expect(nextOfflineCause('restarting', 'offline', 1006, false)).toBe('restarting')
    // The relay stopped holding for the new Crew: the generic wording again.
    expect(nextOfflineCause('restarting', 'offline', 4404, false)).toBeUndefined()
  })

  it('reads any drop as restarting while the Crew said it was draining', () => {
    expect(nextOfflineCause(undefined, 'offline', 1006, false, true)).toBe('restarting')
    // A refusal and an ended session still say what they are.
    expect(nextOfflineCause(undefined, 'refused', 4403, false, true)).toBe('refused')
    expect(nextOfflineCause(undefined, 'offline', 1006, true, true)).toBe('session_ended')
  })

  it('words the outage as a restart, in a browser and in a relay window', () => {
    expect(offlineReason('restarting', false)).toBe(en.app.crew_restarting)
    expect(offlineReason('restarting', true)).toBe(en.app.crew_restarting)
  })
})
