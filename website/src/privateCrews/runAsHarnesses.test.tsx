/**
 * A service account can hold Claude Code's Anthropic API key: Settings > Run as
 * offers it as a write-only field beside the Kiro key, the account's card says
 * which keys it holds, and choosing who a Crew runs as says which harnesses the
 * account signs in (`harnesses` on `GET /api/v1/run-as`).
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { portalApi } from './api'
import { RunAsSection } from './settings/RunAsSection'
import { CreateCrewDialog, RunAsDialog } from './crews/CrewDialogs'
import type { Crew, RunAsChoices, SettingsView } from './types'

const ANTHROPIC_REF = 'vault:run_as.service_accounts.claude-bot.env.ANTHROPIC_API_KEY'
const KIRO_REF = 'vault:run_as.service_accounts.claude-bot.env.KIRO_API_KEY'

function view(settings: Record<string, unknown>, secrets: SettingsView['secrets'] = {}): SettingsView {
  return {
    section: { id: 'run_as', kind: 'config', component: 'kc-settings-run-as', secret_paths: ['service_accounts.*.env.*'] },
    settings, source: 'saved', file_sets: false, updated_at: 1_700_000_000, updated_by: 'm1', secrets,
  } as SettingsView
}

const CHOICES: RunAsChoices = {
  kinds: {
    personal: { default: 'owner', choices: [{ value: 'owner', mode: 'owner', name: 'Ada', description: '', harnesses: [] }] },
    team: {
      default: 'service:claude-bot',
      choices: [
        { value: 'owner', mode: 'owner', name: 'Ada', description: '', harnesses: [] },
        { value: 'service:claude-bot', mode: 'service', name: 'Claude bot', description: 'For the platform team', harnesses: ['claude'] },
        { value: 'service:eng-bot', mode: 'service', name: 'Engineering bot', description: '', harnesses: ['kiro', 'kas'] },
      ],
    },
  },
  kiro_key: { set: true, hint: 'abcd', updated_at: 1_700_000_000 },
  harness_credentials: [
    { env: 'KIRO_API_KEY', harnesses: ['kiro', 'kas'] },
    { env: 'ANTHROPIC_API_KEY', harnesses: ['claude'] },
  ],
}

function renderWith(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
}

beforeEach(() => {
  portalApi.rememberCsrf('csrf-r')
  server.use(http.get('*/api/v1/run-as', () => HttpResponse.json(CHOICES)))
})

describe('Settings > Run as', () => {
  it('shows which harness keys each service account holds', async () => {
    server.use(http.get('*/api/v1/admin/settings/run_as', () => HttpResponse.json(view(
      { service_accounts: [{ id: 'claude-bot', name: 'Claude bot', env: { KIRO_API_KEY: KIRO_REF, ANTHROPIC_API_KEY: ANTHROPIC_REF } }] },
      {
        [KIRO_REF.slice(6)]: { name: KIRO_REF.slice(6), hint: 'abcd', updated_at: 1_700_000_000 },
        [ANTHROPIC_REF.slice(6)]: { name: ANTHROPIC_REF.slice(6), hint: 'wxyz', updated_at: 1_700_000_000 },
      },
    ))))
    renderWith(<RunAsSection />)
    expect(await screen.findByText('Kiro key ••••abcd · Anthropic key ••••wxyz')).toBeVisible()
  })

  it('stores an Anthropic API key typed into a service account as a sealed secret', async () => {
    let saved: { settings?: { service_accounts?: { env?: Record<string, unknown> }[] } } | null = null
    server.use(
      http.get('*/api/v1/admin/settings/run_as', () => HttpResponse.json(view({}))),
      http.put('*/api/v1/admin/settings/run_as', async ({ request }) => {
        saved = await request.json() as typeof saved
        return HttpResponse.json(view({ service_accounts: [{ id: 'claude-bot', env: { ANTHROPIC_API_KEY: ANTHROPIC_REF } }] }))
      }),
    )
    renderWith(<RunAsSection />)
    fireEvent.click(await screen.findByTestId('add-service-account'))
    const dialog = await screen.findByTestId('service-account-dialog')
    fireEvent.change(within(dialog).getByLabelText(/^ID/), { target: { value: 'claude-bot' } })
    expect(within(dialog).getByText(/run Claude Code with no sign-in/)).toBeVisible()
    const input = within(dialog).getByLabelText('Anthropic API key (Claude Code)')
    fireEvent.change(input, { target: { value: 'sk-ant-example-key-wxyz' } })
    fireEvent.click(screen.getByTestId('account-apply'))
    fireEvent.click(await screen.findByTestId('settings-save'))
    await waitFor(() => expect(saved).not.toBeNull())
    const env = saved!.settings!.service_accounts![0].env!
    expect(env).toEqual({ ANTHROPIC_API_KEY: { set: 'sk-ant-example-key-wxyz' } })
  })
})

describe('choosing who a Crew runs as', () => {
  it('says which harnesses the chosen service account signs in', async () => {
    renderWith(<CreateCrewDialog open onClose={() => {}} onCreated={() => {}} />)
    server.use(http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [], default_profile: '' })))
    fireEvent.click(await screen.findByRole('radio', { name: /Team/ }))
    const notice = await screen.findByTestId('run-as-harnesses')
    expect(notice.textContent).toBe("A Crew on Claude bot runs Claude Code on the organization's keys, with no sign-in.")
  })

  it('says nothing about harnesses for a Crew on its owner', async () => {
    const crew = { id: 'c1', name: 'Release helpers', kind: 'team', run_as: 'owner', state: 'stopped' } as Crew
    renderWith(<RunAsDialog crew={crew} onClose={() => {}} onSaved={() => {}} />)
    await screen.findByRole('combobox', { name: 'Runs as' })
    expect(screen.queryByTestId('run-as-harnesses')).toBeNull()
  })
})
