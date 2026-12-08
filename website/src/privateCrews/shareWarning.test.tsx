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
import type { Crew, ServerInfo } from './types'

const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews', accent_color: null, logo_url: null, short_name: null,
  lock_theme: false, hidden_surfaces: [], support_url: null, show_powered_by: true, mascot: true,
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false, hosted_ui: true,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'member', status: 'active', provider: 'local', groups: [] }
const GRACE = { id: 'm2', name: 'Grace Hopper', email: 'grace@example.com' }
const HELD = [{ id: 'owner_kiro_key' }, { id: 'harness_login', harness: 'claude' }]

function crew(overrides: Partial<Crew> = {}): Crew {
  return {
    id: 'c1', endpoint_id: 'e1', name: 'Release helpers', owner_id: 'm1',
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

function serveCrews(crews: Crew[], credentials = HELD) {
  const bodies: Record<string, unknown>[] = []
  server.use(
    http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
    http.get('*/api/v1/crews', () => HttpResponse.json({ crews })),
    http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
    http.get('*/api/v1/crews/c1/shares', () => HttpResponse.json({ shares: [] })),
    http.get('*/api/v1/crews/c1/credentials', () => HttpResponse.json({ credentials, reported_at: 1_700_000_000 })),
    http.get('*/api/v1/directory', () => HttpResponse.json({ members: [GRACE], groups: [] })),
    http.post('*/api/v1/crews/c1/shares', async ({ request }) => {
      const body = await request.json() as Record<string, unknown>
      bodies.push(body)
      if (credentials.length && body.confirm_personal_credentials !== true) {
        return HttpResponse.json({ error: { code: 'personal_credentials_unconfirmed', message: 'Confirm first.', credentials } }, { status: 409 })
      }
      return HttpResponse.json({ share: { id: 's1', grantee_type: 'member', grantee: 'm2', label: 'm2', created_at: 1 } }, { status: 201 })
    }),
  )
  return bodies
}

async function pickGrace() {
  fireEvent.change(await screen.findByRole('combobox'), { target: { value: 'grace' } })
  const option = await screen.findByTestId('share-option')
  fireEvent.mouseDown(option)
  fireEvent.mouseUp(option)
}

describe('sharing a Crew that holds its owner\'s credentials', () => {
  beforeEach(() => {
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json(INFO)))
  })

  it('lists what teammates could reach and shares only once the owner confirms', async () => {
    const bodies = serveCrews([crew()])
    const view = renderPortal('/crews')
    fireEvent.click(await screen.findByTestId('crew-share'))
    const listed = await screen.findByTestId('share-warning-credentials')
    expect(listed).toHaveTextContent('Your Kiro API key')
    expect(listed).toHaveTextContent('Your Claude Code sign-in')
    expect(screen.getByTestId('share-warning-confirm')).not.toBeChecked()

    await pickGrace()
    expect(await screen.findByText('Confirm the warning above to share this Crew.')).toBeVisible()
    expect(bodies[0]).toEqual({ member_id: 'm2' })

    fireEvent.click(screen.getByTestId('share-warning-confirm'))
    expect(screen.queryByText('Confirm the warning above to share this Crew.')).toBeNull()
    await pickGrace()
    await waitFor(() => expect(bodies).toHaveLength(2))
    expect(bodies[1]).toEqual({ member_id: 'm2', confirm_personal_credentials: true })
    view.unmount()
  })

  it('shares a Crew holding nothing of its owner\'s without a warning', async () => {
    const bodies = serveCrews([crew()], [])
    const view = renderPortal('/crews')
    fireEvent.click(await screen.findByTestId('crew-share'))
    await screen.findByTestId('share-dialog')
    await pickGrace()
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toEqual({ member_id: 'm2' })
    expect(screen.queryByTestId('share-warning')).toBeNull()
    view.unmount()
  })
})

describe('one kind of Crew', () => {
  beforeEach(() => {
    portalApi.rememberCsrf('')
    server.use(http.get('*/api/v1/info', () => HttpResponse.json(INFO)))
  })

  it('says who a Crew is shared with instead of a personal or team kind', async () => {
    serveCrews([crew(), crew({ id: 'c2', name: 'Docs team', share_count: 2 })])
    const view = renderPortal('/crews')
    const cards = await screen.findAllByTestId('crew-card')
    expect(cards[0]).toHaveTextContent('Only you')
    expect(cards[1]).not.toHaveTextContent('Only you')
    for (const card of cards) {
      expect(card).not.toHaveTextContent(/Personal|Team Crew/)
      // Every Crew its owner manages can be shared.
      expect(card.querySelector('[data-testid="crew-share"]')).not.toBeNull()
    }
    view.unmount()
  })

  it('creates a Crew without asking for a kind', async () => {
    const created: Record<string, unknown>[] = []
    serveCrews([])
    server.use(
      http.get('*/api/v1/run-as', () => HttpResponse.json({ default: 'owner', choices: [{ id: 'owner', label: 'You' }], kiro_key: true })),
      http.post('*/api/v1/crews', async ({ request }) => {
        created.push(await request.json() as Record<string, unknown>)
        return HttpResponse.json({ crew: crew({ name: 'New one' }) }, { status: 201 })
      }),
    )
    const view = renderPortal('/crews')
    fireEvent.click((await screen.findAllByRole('button', { name: 'New Crew' }))[0])
    expect(await screen.findByText('Only you can open it until you share it.')).toBeVisible()
    expect(screen.queryByText(/Personal|Team Crew/)).toBeNull()
    const form = screen.getByTestId('create-crew')
    fireEvent.change(form.querySelector('input') as HTMLInputElement, { target: { value: 'New one' } })
    fireEvent.click(screen.getByTestId('create-crew-submit'))
    await waitFor(() => expect(created).toHaveLength(1))
    expect(created[0]).toMatchObject({ name: 'New one' })
    expect(created[0]).not.toHaveProperty('kind')
    view.unmount()
  })
})
