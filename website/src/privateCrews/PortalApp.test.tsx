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
    expect(screen.getByTestId('crews-group-mine')).toHaveTextContent('Your Crews')
    expect(screen.getByTestId('crews-group-shared')).toHaveTextContent('Shared with you')
    // A teammate reads who shared it, and a stopped Crew offers to start on open.
    expect(screen.getByText('Shared with you by Grace Hopper')).toBeVisible()
    expect(screen.getByTestId('crews-group-shared')).toHaveTextContent('Start and open')
    expect(screen.getByTestId('stat-row')).toHaveTextContent('Running')
    expect(screen.getByText('Administration')).toBeVisible()
    expect(screen.getByText('Members')).toBeVisible()
    view.unmount()
  })

  it('counts a Crew shared with an admin as shared with them, not as admin access', async () => {
    const grace = { id: 'm2', name: 'Grace Hopper', email: 'grace@example.com' }
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [
        crew({}),
        crew({ id: 'c2', name: 'Research notebook', kind: 'team', access: 'admin', shared_with_you: true, owner_id: 'm2', owner: grace, share_count: 2 }),
        crew({ id: 'c3', name: 'Docs team', kind: 'team', access: 'admin', shared_with_you: false, can_open: false, owner_id: 'm2', owner: grace,
          state: 'stopped', connected: false }),
      ] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
    )
    const view = renderPortal('/crews')
    const shared = await screen.findByTestId('crews-group-shared')
    expect(shared).toHaveTextContent('Research notebook')
    expect(shared).toHaveTextContent('Shared with you by Grace Hopper')
    expect(shared).not.toHaveTextContent('Admin access')
    // The admin still manages the Crew shared with them.
    expect(shared.querySelector('[data-testid="crew-share"]')).not.toBeNull()
    const others = screen.getByTestId('crews-group-admin')
    expect(others).toHaveTextContent('Docs team')
    expect(others).not.toHaveTextContent('Research notebook')
    expect(others).toHaveTextContent('Admin access')
    // An admin opens only a Crew shared with them.
    expect(others.querySelector('[data-testid="crew-open"]')).toBeDisabled()
    expect(screen.getByTestId('stat-row')).toHaveTextContent(/Shared with you\s*1/)
    view.unmount()
  })

  it('moves a long state badge under the Crew name instead of cutting the name short', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [crew({ state: 'draining', restarting: true })] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
    )
    const view = renderPortal('/crews')
    expect(await screen.findByTestId('crew-state')).toHaveTextContent('Finishing current work')
    const row = screen.getByTestId('crew-title-row')
    // The row wraps, and the name asks for its whole width before it truncates.
    expect(row.className).toMatch(/\bflex-wrap\b/)
    expect(row.querySelector('h3')?.className).toMatch(/\bflex-auto\b/)
    view.unmount()
  })

  it('greets a set-password link by the person\'s name, not their username', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ error: { code: 'unauthorized', message: '' } }, { status: 401 })),
      http.post('*/auth/password/link', () => HttpResponse.json({ username: 'sam', name: 'Sam Rivera', email: 'sam@acme.example' })),
    )
    const view = renderPortal('/set-password?token=t-1')
    expect(await screen.findByText('Hi, Sam Rivera')).toBeVisible()
    expect(screen.queryByText('Hi, sam')).toBeNull()
    view.unmount()
  })

  it('walks a new administrator to the next setup step instead of saying all set', async () => {
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json({ ...INFO, providers: [] })),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
      http.get('*/api/v1/admin/runners', () => HttpResponse.json({ runners: [] })),
    )
    const view = renderPortal('/crews')
    const card = await screen.findByTestId('setup-checklist')
    expect(card).toHaveTextContent('1 of 4 steps done')
    expect(screen.getByTestId('setup-step-sign-in')).toHaveAttribute('data-done', 'false')
    expect(screen.getByTestId('setup-step-sandbox')).toHaveAttribute('data-done', 'true')
    expect(screen.getByTestId('setup-step-runner')).toHaveAttribute('data-done', 'false')
    expect(screen.getByTestId('setup-go-sign-in')).toHaveTextContent('Set up sign-in')
    expect(screen.queryByText("You're all set")).toBeNull()
    view.unmount()
  })

  it('shows who a share reaches by name and email, and an email invite as pending', async () => {
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [crew({ kind: 'team', share_count: 2 })] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'kubernetes' }], default_profile: 'default' })),
      http.get('*/api/v1/crews/c1/shares', () => HttpResponse.json({ shares: [
        { id: 's1', grantee_type: 'member', grantee: 'm2', label: 'm2', created_at: 1, member: { id: 'm2', name: 'Grace Hopper', email: 'grace@example.com' } },
        { id: 's2', grantee_type: 'email', grantee: 'linus@example.com', label: 'linus@example.com', created_at: 2 },
      ] })),
    )
    const view = renderPortal('/crews')
    fireEvent.click(await screen.findByTestId('crew-share'))
    const rows = await screen.findAllByTestId('share-row')
    expect(rows[0]).toHaveTextContent('Grace Hopper')
    expect(rows[0]).toHaveTextContent('grace@example.com')
    expect(rows[0]).not.toHaveTextContent('m2')
    expect(rows[1]).toHaveTextContent('linus@example.com')
    expect(rows[1]).toHaveTextContent('Invited')
    view.unmount()
  })

  it('reads the audit log as sentences with names, filtered by who and what', async () => {
    const seen: string[] = []
    server.use(
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/admin/members', () => HttpResponse.json({ members: [ADA] })),
      http.get('*/api/v1/admin/audit', ({ request }) => {
        seen.push(new URL(request.url).search)
        return HttpResponse.json({
          entries: [{ id: 1, at: 1_700_000_000, actor: 'm1', actor_label: 'Ada Lovelace', action: 'crew.start', target: 'c1', detail: null }],
          next_before: null,
          labels: { c1: 'Release helpers' },
        })
      }),
    )
    const view = renderPortal('/admin/audit')
    const row = await screen.findByTestId('audit-row')
    expect(row).toHaveTextContent('Ada Lovelace started a Crew · Release helpers')
    expect(seen[0]).not.toContain('actor=')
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
