import { afterEach, describe, it, expect } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import CrewRestartBanner, { crewRestartCopy } from './CrewRestartBanner'
import { CrewStateBadge } from '../privateCrews/crews/CrewCard'
import { applyCrewRestartFrame, clearCrewRestart } from '../hooks/useWebSocket'
import { refusalReason } from '../chat-core/transport/sendTurn'
import { renderWithProviders, createTestStore } from '../test/helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import en from '../i18n/locales/en.manual.json'
import enMain from '../i18n/locales/en.json'

afterEach(() => { clearCrewRestart() })

describe('a send refused while the Crew restarts', () => {
  it('says so in the reader language, whoever refused it', () => {
    // The Crew's own refusal, and the relay's once its hold is full.
    expect(refusalReason({ error: 'This Crew is restarting.', code: 'crew_restarting' } as never)).toBe(en.app.crew_restarting_send_refused)
    expect(refusalReason({ error: { code: 'crew_restarting', message: 'x' }, code: 'crew_restarting' } as never)).toBe(en.app.crew_restarting_send_refused)
    expect(refusalReason({ error: 'slot busy' } as never)).toBe('slot busy')
    expect(refusalReason({ error: { code: 'other' } } as never)).toBeUndefined()
  })
})

describe('CrewRestartBanner', () => {
  it('words each phase for a restart and for a stop', () => {
    expect(crewRestartCopy({ phase: 'draining', reason: 'restart' }, null)).toBe(en.app.crew_restart_draining)
    expect(crewRestartCopy({ phase: 'draining', reason: 'stop' }, null)).toBe(en.app.crew_stop_draining)
    expect(crewRestartCopy({ phase: 'restarting', reason: 'restart' }, null)).toBe(en.app.crew_restarting)
    expect(crewRestartCopy({ phase: 'restarting', reason: 'stop' }, null)).toBe(en.app.crew_stopping)
    expect(crewRestartCopy(null, 'restarting')).toBe(en.app.crew_restarting)
    expect(crewRestartCopy(null, null)).toBeNull()
    expect(crewRestartCopy(null, 'refused')).toBeNull()
  })

  it('shows the drain while connected and the restart through the gap', () => {
    const store = createTestStore()
    store.dispatch(sseConnected())
    renderWithProviders(<CrewRestartBanner />, { store })
    expect(screen.queryByTestId('crew-restart-banner')).toBeNull()
    act(() => { applyCrewRestartFrame({ phase: 'draining', reason: 'restart' }) })
    expect(screen.getByTestId('crew-restart-banner').textContent).toContain(en.app.crew_restart_draining)
    act(() => {
      clearCrewRestart()
      store.dispatch(sseDisconnected('restarting'))
    })
    expect(screen.getByTestId('crew-restart-banner').textContent).toContain(en.app.crew_restarting)
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('crew-restart-banner')).toBeNull()
  })
})

describe('the portal Crew card', () => {
  it('says the Crew is finishing its work, then restarting, until it answers again', () => {
    const { rerender } = render(<CrewStateBadge crew={{ state: 'draining', connected: true, restarting: true }} />)
    expect(screen.getByTestId('crew-state').textContent).toBe(enMain.privateCrews.crew.state_draining)
    rerender(<CrewStateBadge crew={{ state: 'stopped', connected: false, restarting: true }} />)
    expect(screen.getByTestId('crew-state').textContent).toBe(enMain.privateCrews.crew.state_restarting)
    rerender(<CrewStateBadge crew={{ state: 'starting', connected: false, restarting: true }} />)
    expect(screen.getByTestId('crew-state').textContent).toBe(enMain.privateCrews.crew.state_restarting)
    rerender(<CrewStateBadge crew={{ state: 'running', connected: true, restarting: false }} />)
    expect(screen.getByTestId('crew-state').textContent).toBe(enMain.privateCrews.crew.state_running)
    // A plain stop drains too, and says the same while it does.
    rerender(<CrewStateBadge crew={{ state: 'draining', connected: true }} />)
    expect(screen.getByTestId('crew-state').textContent).toBe(enMain.privateCrews.crew.state_draining)
  })
})
