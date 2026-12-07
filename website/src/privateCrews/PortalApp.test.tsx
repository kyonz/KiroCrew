import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from '../test/helpers'
import { portalApi } from './api'
import { PortalApp } from './PortalApp'
import { seedGatewayReads } from './queryClient'
import { BRAND_ACCENT_STYLE_ID, brandAccentCss } from '../whiteLabel/brandAccent'
import type { Crew, ServerInfo } from './types'

const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews', accent_color: null, logo_url: null, short_name: null,
  lock_theme: false, hidden_surfaces: [], support_url: null, show_powered_by: true, mascot: true,
  public_url: 'https://crews.example.com', providers: [{ id: 'okta', name: 'Okta' }],
  dev_login: false, local_login: true, setup_required: false, hosted_ui: true,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }

function crew(overrides: Partial<Crew>): Crew {
  return {
    id: 'c1', endpoint_id: 'e1', name: 'Release helpers', kind: 'personal', owner_id: 'm1',
    owner: { id: 'm1', name: 'Ada Lovelace', email: 'ada@example.com' }, profile_id: 'default',
    run_as: 'owner', run_as_label: '', desired: 'running', state: 'running', state_detail: '',
    connected: true, url: '', access: 'owner', can_open: true, share_count: 0,
    look: { pose: 'pose-1', bg: '#6b4bd6' }, created_at: 1_700_000_000, updated_at: 1_700_000_000,
    last_activity_at: null, ...overrides,
  }
}

function renderPortal(route: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  seedGatewayReads(client)
  return render(
    <QueryClientProvider client={client}>
      <Provider store={createTestStore()}>
        <ThemeProvider>
          <MemoryRouter initialEntries={[route]}>
            <PortalApp />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

describe('the portal', () => {
  beforeEach(() => {
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json(INFO)))
  })

  it('paints the organization colour with the dashboard brand accent, not inline tokens', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ ...INFO, accent_color: '#1a7f37' })),
      http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })),
    )
    renderPortal('/crews')
    await waitFor(() => expect(document.getElementById(BRAND_ACCENT_STYLE_ID)?.textContent).toBe(brandAccentCss('#1a7f37')))
    expect(document.documentElement.style.getPropertyValue('--accent')).toBe('')
    document.getElementById(BRAND_ACCENT_STYLE_ID)?.remove()
  })

  it('shows sign-in with each provider and the password form to a visitor', async () => {
    server.use(http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })))
    const view = renderPortal('/crews')
    expect(await screen.findByRole('button', { name: 'Continue with Okta' })).toBeVisible()
    expect(document.querySelector('input[type="password"]')).not.toBeNull()
    view.unmount()
  })

  it('shows first-boot setup while the server has no administrator', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ ...INFO, setup_required: true })),
      http.get('*/api/v1/setup', () => HttpResponse.json({ required: true, code_required: true, password_min_length: 12 })),
    )
    const view = renderPortal('/')
    expect(await screen.findByText('Setup code')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Create administrator' })).toBeVisible()
    view.unmount()
  })

  it('lists a member\'s Crews, grouped, inside the shell', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [
        crew({}),
        crew({ id: 'c2', name: 'Docs team', kind: 'team', access: 'teammate', owner_id: 'm2', state: 'stopped', connected: false,
          owner: { id: 'm2', name: 'Grace Hopper', email: 'grace@example.com' } }),
      ] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
    )
    const view = renderPortal('/crews')
    expect(await screen.findByText('Release helpers')).toBeVisible()
    expect(screen.getByText('Docs team')).toBeVisible()
    expect(screen.getByText('Your Crews')).toBeVisible()
    expect(screen.getByText('Shared with you')).toBeVisible()
    expect(screen.getByText('Administration')).toBeVisible()
    expect(screen.getByText('Members')).toBeVisible()
    view.unmount()
  })

  it('hides the administration pages from a member', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: { ...ADA, role: 'member' }, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [], default_profile: '' })),
    )
    const view = renderPortal('/admin/members')
    expect(await screen.findByText('Nothing here')).toBeVisible()
    expect(screen.queryByText('Administration')).toBeNull()
    expect(screen.queryByText('Members')).toBeNull()
    view.unmount()
  })

  it('saves a Kiro key from the Keys page with the CSRF value', async () => {
    let sent: { key?: string } | null = null
    let csrf: string | null = null
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'csrf-k' })),
      http.get('*/api/v1/me/kiro-key', () => HttpResponse.json({ set: false, hint: null, updated_at: null })),
      http.get('*/api/v1/tokens', () => HttpResponse.json({ tokens: [] })),
      http.put('*/api/v1/me/kiro-key', async ({ request }) => {
        sent = await request.json() as { key?: string }
        csrf = request.headers.get('X-PCS-CSRF')
        return HttpResponse.json({ set: true, hint: 'abcd', updated_at: 1_700_000_000 })
      }),
    )
    const view = renderPortal('/keys')
    const input = await screen.findByPlaceholderText('Paste your Kiro API key')
    fireEvent.change(input, { target: { value: 'ksk_live_example_key_abcd' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(sent).toEqual({ key: 'ksk_live_example_key_abcd' }))
    expect(csrf).toBe('csrf-k')
    view.unmount()
  })
})
