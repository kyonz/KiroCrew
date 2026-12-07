import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { STOCK_WHITE_LABEL } from '../whiteLabel/whiteLabel'

/**
 * Settings > Display > Theme under a white label that locks the theme
 * (`dashboard.white_label.lock_theme`): the theme and mode pickers are gone and
 * a note says the administrator set them. The gateway refuses the write too
 * (409 `theme_locked`), so a picker left on screen could only fail.
 */

const { lockTheme } = vi.hoisted(() => ({ lockTheme: { value: false } }))
vi.mock('../hooks/useBranding', async importOriginal => {
  const mod = await importOriginal<typeof import('../hooks/useBranding')>()
  return {
    ...mod,
    useBranding: () => ({
      botName: 'Kiro Crew', instanceLabel: '', avatar: '/logo.png', directLocal: false, desktopLauncher: false,
      remoteEditor: '', remoteEditorHost: '',
      whiteLabel: { ...STOCK_WHITE_LABEL, lockTheme: lockTheme.value },
    }),
  }
})

const { patchConfigMock, kirocrewConfigMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn((_path: string, _value: unknown) => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({})),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      kirocrewConfig: kirocrewConfigMock,
      patchConfig: patchConfigMock,
      installTheme: vi.fn(() => Promise.resolve({ ok: true })),
    },
    ApiError,
  }
})

const zoomCtx = {
  zoom: 100,
  zoomSupported: true,
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  reset: vi.fn(),
  family: 'sans',
  setFontFamily: vi.fn(),
  cycleFamily: vi.fn(),
}
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => zoomCtx,
}))

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({
    preference: 'dark',
    setTheme: vi.fn(),
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(),
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  CUSTOM_THEMES_CHANGED_EVENT: 'custom-themes-changed',
}))

vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({
    uiMode: 'chat',
    setUIMode: vi.fn(),
    toggleUIMode: vi.fn(),
  }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

import { DisplayPanel } from '../pages/settings/DisplayPanel'

const ROUTE = '/settings?tab=display&sub=theme'

describe('DisplayPanel → Theme under a locked white label', () => {
  beforeEach(() => { lockTheme.value = false })

  it('shows the theme and mode pickers on a stock dashboard', async () => {
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    expect(await screen.findByText('Mode')).toBeTruthy()
    expect(screen.queryByTestId('theme-locked-notice')).toBeNull()
  })

  it('hides both pickers and says the administrator set the theme', async () => {
    lockTheme.value = true
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    expect((await screen.findByTestId('theme-locked-notice')).textContent).toContain('administrator')
    expect(screen.queryByText('Mode')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Dark' })).toBeNull()
  })
})
