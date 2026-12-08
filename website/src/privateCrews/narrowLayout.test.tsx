/**
 * The portal's placement on a narrow screen, pinned as layout classes: what
 * wraps instead of squeezing, what keeps the page gutter, and where a phone's
 * touch target grows. Each case is a measured defect at 320px (or a 768px
 * tablet); jsdom has no layout, so the classes that fix it are the contract.
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it } from 'vitest'
import { server } from '../../integration/mocks/server'
import { ThemeProvider } from '../hooks/useTheme'
import { createTestStore } from '../test/helpers'
import { ICON_ACTION_ROW_CLS } from '../utils/touchActions'
import { IconButton } from '../components/ui'
import { portalApi } from './api'
import { PortalApp } from './PortalApp'
import { seedGatewayReads } from './queryClient'
import { StatRow } from './art'
import { CREW_GRID } from './pages/CrewsPage'
import { SetupChecklist } from './pages/SetupChecklist'
import { RAIL_EXPANDED_MIN_WIDTH, railStartsCollapsed } from './shell/PortalShell'
import { CardHead, GroupHeaderRow } from './settings/fields'
import type { Crew, ServerInfo } from './types'

const INFO: ServerInfo = {
  api_version: 1, product_name: 'Acme Crews', accent_color: null, logo_url: null, short_name: null,
  lock_theme: false, hidden_surfaces: [], support_url: null, show_powered_by: true, mascot: true,
  public_url: 'https://crews.example.com', providers: [], dev_login: false, local_login: true,
  setup_required: false, hosted_ui: true,
}
const ADA = { id: 'm1', email: 'ada@example.com', name: 'Ada Lovelace', role: 'admin', status: 'active', provider: 'local', groups: [] }

function crew(overrides: Partial<Crew>): Crew {
  return {
    id: 'c1', endpoint_id: 'e1', name: 'Docs team', kind: 'team', owner_id: 'm1',
    owner: { id: 'm1', name: 'Ada Lovelace', email: 'ada@example.com' }, profile_id: 'default',
    run_as: 'owner', run_as_label: '', desired: 'stopped', state: 'stopped', state_detail: '',
    connected: false, url: '', access: 'owner', can_open: true, share_count: 1,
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

describe('the Crews page on a narrow screen', () => {
  beforeEach(() => {
    portalApi.rememberCsrf('')
    server.use(
      http.get('*/api/v1/info', () => HttpResponse.json(INFO)),
      http.get('*/api/v1/me', () => HttpResponse.json({ member: ADA, csrf: 'c' })),
      http.get('*/api/v1/crews', () => HttpResponse.json({ crews: [crew({})] })),
      http.get('*/api/v1/profiles', () => HttpResponse.json({ profiles: [{ id: 'default', name: 'Default', backend: 'runner' }], default_profile: 'default' })),
      http.get('*/api/v1/crews/c1/shares', () => HttpResponse.json({ shares: [
        { id: 's1', crew_id: 'c1', grantee_type: 'email', grantee: 'priya.natarajan@acme.example', granted_by: 'm1', created_at: 1, label: 'priya.natarajan@acme.example' },
      ] })),
      http.get('*/api/v1/directory', () => HttpResponse.json({ members: [], groups: [] })),
    )
  })

  it('never makes a card wider than the page, and wraps its actions instead of breaking their labels', async () => {
    // 300px was the column floor: a 320px phone has 288px, and the cards ran 12px past the gutter.
    expect(CREW_GRID).toContain('minmax(min(300px,100%),1fr)')
    const view = renderPortal('/crews')
    const card = await screen.findByTestId('crew-card')
    expect(card.parentElement).toHaveClass(...CREW_GRID.split(' '))
    const actions = within(card).getByTestId('crew-actions')
    expect(actions).toHaveClass('flex-wrap', '[&_button]:whitespace-nowrap')
    // The icon actions stay together at the end of whichever line they land on.
    expect(within(card).getByTestId('crew-share').parentElement).toHaveClass('ml-auto')
    view.unmount()
  })

  it('keeps an invited email whole by moving its badge under it', async () => {
    const view = renderPortal('/crews')
    fireEvent.click(await screen.findByTestId('crew-share'))
    const row = await screen.findByTestId('share-row')
    const title = within(row).getByTestId('share-row-title')
    expect(title).toHaveClass('flex-wrap')
    expect(within(title).getByText('Invited')).toBeVisible()
    const address = within(title).getByText(/priya/)
    expect(address).toHaveClass('[overflow-wrap:anywhere]')
    expect(address).not.toHaveClass('truncate')
    // The remove button is a lone 22px glyph: its hit area grows to 44px on touch.
    expect(within(row).getByRole('button', { name: /priya/ })).toHaveClass('mc-touch-hit')
    view.unmount()
  })
})

describe('portal building blocks on a narrow screen', () => {
  it('lays out four stats as two rows of two, or one row of four, never three and one', () => {
    render(<StatRow stats={[{ label: 'A', value: 1 }, { label: 'B', value: 2 }, { label: 'C', value: 3 }, { label: 'D', value: 4 }]} />)
    const grid = screen.getByTestId('stat-row-grid')
    expect(screen.getByTestId('stat-row')).toHaveClass('@container/stats')
    expect(grid).toHaveClass('grid-cols-2')
    expect(grid.className).toContain('@[36rem]/stats:[grid-template-columns:repeat(var(--stat-cols),minmax(0,1fr))]')
    expect(grid.style.getPropertyValue('--stat-cols')).toBe('4')
    expect(grid.className).not.toContain('auto-fit')
  })

  it('steps a stat label down a size in a phone-wide row instead of breaking the word', () => {
    render(<StatRow stats={[{ label: 'Administrators', value: 1 }, { label: 'People', value: 6 }]} />)
    for (const label of screen.getAllByTestId('stat-card-label')) {
      expect(label).toHaveClass('text-[11px]', '@[22rem]/stats:text-[13px]')
      expect(label).not.toHaveClass('text-[13px]')
    }
  })

  it('puts a setup step\'s action under its text when the card is narrow', () => {
    render(
      <MemoryRouter>
        <SetupChecklist
          celebrate={false}
          onDismiss={() => {}}
          steps={[
            { id: 'sign_in', label: 'Choose how your team signs in', hint: '', done: true, action: 'Set up', go: () => {} },
            { id: 'runner', label: 'Connect a runner', hint: 'Your profile runs Crews on a runner.', done: false, action: 'Add a runner', go: () => {} },
          ]}
        />
      </MemoryRouter>,
    )
    const step = screen.getByTestId('setup-step-runner')
    expect(step.parentElement).toHaveClass('@container/steps')
    expect(step).toHaveClass('grid-cols-[auto_minmax(0,1fr)]', '@[30rem]/steps:grid-cols-[auto_minmax(0,1fr)_auto]')
    // Narrow: the action starts on the text's edge, in the text's column.
    expect(screen.getByTestId('setup-go-runner')).toHaveClass('col-start-2', '@[30rem]/steps:col-start-3', 'whitespace-nowrap')
    expect(screen.getByTestId('setup-dismiss')).toHaveClass('mc-touch-hit')
  })

  it('puts a settings group\'s add button under its heading when the section is narrow', () => {
    render(<GroupHeaderRow title="Service accounts" description="Kiro keys the organization holds." action={<button type="button">Add service account</button>} />)
    const row = screen.getByTestId('settings-group-header-row')
    expect(row.parentElement).toHaveClass('@container/group')
    // Narrow-first: a column, then a row once the section is 26rem wide.
    expect(row).toHaveClass('flex-col', '@[26rem]/group:flex-row')
    expect(screen.getByRole('button', { name: 'Add service account' }).parentElement).toHaveClass('px-4', '@[26rem]/group:pl-0')
  })

  it('lets a card\'s badges wrap under its name and gives its icon actions touch-sized cells', () => {
    render(
      <CardHead title={<span>Build farm (containers)</span>} subtitle="ghcr.io/acme/crew:latest">
        <IconButton aria-label="Edit">e</IconButton>
        <IconButton aria-label="Remove">r</IconButton>
      </CardHead>,
    )
    expect(screen.getByTestId('card-head-title')).not.toHaveClass('truncate')
    expect(screen.getByTestId('card-head-actions')).toHaveClass(...ICON_ACTION_ROW_CLS.split(' '))
  })

  it('starts the rail collapsed on a tablet unless the person chose', () => {
    expect(railStartsCollapsed(null, 768)).toBe(true)
    expect(railStartsCollapsed(null, RAIL_EXPANDED_MIN_WIDTH)).toBe(false)
    expect(railStartsCollapsed('0', 768)).toBe(false)
    expect(railStartsCollapsed('1', 1440)).toBe(true)
  })
})
