/**
 * Where the shell puts a hosted Crew's restart banner: across the top of the
 * content column, on desktop and on a phone. As a direct child of the shell
 * grid it was auto-placed into the rail's narrow column and pushed the app aside.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { applyCrewRestartFrame, clearCrewRestart } from '../utils/crewRestart'
import App from '../App'
import en from '../i18n/locales/en.manual.json'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { credits_used: 0, credits_covered: 3044, credits_plan: 10000, resets: '2026-07-01', plan: 'KIRO POWER', cost_usd: 0, overage_rate: '0.04' } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    members: vi.fn().mockResolvedValue({ members: [] }),
  },
  isAuthBannerShown: () => false,
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

afterEach(() => {
  clearCrewRestart()
  vi.restoreAllMocks()
})

/** The banner's place in the shell: the grid area of the shell child holding it. */
function bannerArea(): string {
  const shell = screen.getByTestId('dashboard-shell')
  let node: HTMLElement | null = screen.getByTestId('crew-restart-banner')
  while (node && node.parentElement !== shell) node = node.parentElement
  return node?.style.gridArea ?? ''
}

describe('the crew restart banner in the shell', () => {
  it('spans the content column while the Crew drains and while it restarts', () => {
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('crew-restart-banner')).toBeNull()
    act(() => { applyCrewRestartFrame({ phase: 'draining', reason: 'restart' }) })
    expect(screen.getByTestId('crew-restart-banner')).toHaveTextContent(en.app.crew_restart_draining)
    expect(bannerArea()).toBe('content')
    act(() => {
      clearCrewRestart()
      store.dispatch(sseDisconnected('restarting'))
    })
    expect(screen.getByTestId('crew-restart-banner')).toHaveTextContent(en.app.crew_restarting)
    expect(bannerArea()).toBe('content')
  })
})
