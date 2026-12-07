import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import OnboardingFlow from '../components/OnboardingFlow'
import { i18next } from '../i18n/all'
import { STOCK_WHITE_LABEL } from '../whiteLabel/whiteLabel'

// The "Pick your look" step under a white label that locks the theme: the mode
// row and the colour theme grid give way to the administrator's note, and the
// glass switch (a per-browser preference, not the theme) stays.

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

vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      kirocrewConfig: vi.fn().mockResolvedValue({ dashboard: { user_role: '', user_technical_level: '' } }),
      patchConfig: vi.fn().mockResolvedValue({}),
      themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: false }),
    },
  }
})

const modeLabel = () => i18next.t('components.onboardingFlow.mode_switch_label')
const themeLabel = () => i18next.t('components.onboardingFlow.color_theme')

describe('OnboardingFlow look step under a locked theme', () => {
  beforeEach(() => { localStorage.removeItem('mc-onboarding-step'); lockTheme.value = false })

  it('offers the mode and colour theme on a stock dashboard', () => {
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByRole('radiogroup', { name: modeLabel() })).toBeTruthy()
    expect(screen.getByRole('radiogroup', { name: themeLabel() })).toBeTruthy()
    expect(screen.queryByTestId('theme-locked-notice')).toBeNull()
  })

  it('replaces both pickers with the administrator note', () => {
    lockTheme.value = true
    renderWithProviders(<OnboardingFlow initialOpen onComplete={vi.fn()} />)
    expect(screen.getByTestId('theme-locked-notice')).toBeTruthy()
    expect(screen.queryByRole('radiogroup', { name: modeLabel() })).toBeNull()
    expect(screen.queryByRole('radiogroup', { name: themeLabel() })).toBeNull()
  })
})
