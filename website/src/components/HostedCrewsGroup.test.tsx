/**
 * The Crew switcher inside a Crew a Private Shared Crews server hosts: the chip
 * says which Crew of which server this is and the person's role in it, the menu
 * lists the person's other Crews there from the relay's own list, and choosing
 * one leaves through the relay's open as a top-level form. A Crew no server
 * hosts never asks the relay. The local switcher lists the Crews of connected
 * private servers in its Remote Crews list.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {
  api, type AcpBackendsAnswer, type HostedCrew, type HostedCrews, type InstanceView,
  type PrivateServerCrews, type SsoStatus,
} from '../api/client'
import TeamCrewsSwitcher from './TeamCrewsGroup'
import { setCrewPins, setStableOrder } from './InstanceTabBar'
import { HOSTED_OPEN_PATH, openHostedCrew } from '../hooks/useHostedCrews'
import { createTestStore, renderWithProviders } from '../test/helpers'

const okSso: SsoStatus = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }

const row = (over: Partial<HostedCrew>): HostedCrew => ({
  id: 'c-1', name: 'Design reviews', kind: 'team', role: 'owner', state: 'running',
  connected: true, current: false, ...over,
})

function hostedList(current: HostedCrew, others: HostedCrew[], portalUrl: string | null = 'https://crews.acme.example/crews'): HostedCrews {
  const cur = { ...current, current: true }
  return { server: { name: 'Acme Crews', portalUrl }, current: cur, crews: [...others, cur] }
}

const hostedAnswer: AcpBackendsAnswer = {
  backends: [],
  hosted: { server_name: 'Acme Crews', kind: 'team', service_account: false, may_sign_in: true },
}

function mount({ hosted, list, servers = [], instances = [], wrap }: {
  hosted: boolean
  list?: HostedCrews
  servers?: PrivateServerCrews[]
  instances?: InstanceView[]
  wrap?: (ui: React.ReactElement) => React.ReactElement
}) {
  vi.spyOn(api, 'listInstances').mockResolvedValue({ active: true, instances, warm_set_cap: 5, sso: okSso })
  vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [] })
  vi.spyOn(api, 'acpBackends').mockResolvedValue(hosted ? hostedAnswer : { backends: [] })
  const read = vi.spyOn(api, 'hostedCrews').mockResolvedValue(list as HostedCrews)
  vi.spyOn(api, 'privateServers').mockResolvedValue({
    servers: servers.map(s => ({ id: s.id, url: s.url, name: s.name, signedIn: true, member: { name: 'Ada Lovelace', email: 'ada@acme.example' } })),
  })
  vi.spyOn(api, 'privateServerCrews').mockResolvedValue({ servers })
  const store = createTestStore({ instances: { warm: {}, activeId: null, mru: [], unread: {} } })
  const ui = <TeamCrewsSwitcher variant="inline" />
  renderWithProviders(wrap ? wrap(ui) : ui, { store })
  return { read }
}

const chip = () => screen.findByRole('button', { name: /^You're in / })

beforeEach(() => {
  localStorage.clear()
  setCrewPins([])
  setStableOrder(false)
})

afterEach(() => {
  // `openHostedCrew` leaves its form for the navigation it starts to discard.
  document.body.querySelectorAll(`form[action="${HOSTED_OPEN_PATH}"]`).forEach(f => f.remove())
  cleanup()
  vi.restoreAllMocks()
})

describe('HostedCrewSwitcher', () => {
  it("says on the chip that the owner is in their team Crew on the server, with the Owner role", async () => {
    mount({ hosted: true, list: hostedList(row({ role: 'owner' }), []) })
    const c = await chip()
    expect(c.getAttribute('aria-label')).toBe("You're in Design reviews, a Shared Crew on Acme Crews. You own it.")
    expect(within(c).getByText('Design reviews')).toBeTruthy()
    expect(within(c).getByTestId('hosted-crew-server').textContent).toBe('Acme Crews')
    expect(within(c).getByTestId('hosted-crew-role').textContent).toBe('Owner')
    expect(within(c).getByTestId('hosted-crew-glyph').getAttribute('data-kind')).toBe('team')
  })

  it("says a teammate's role and who shared the Crew, and marks a personal Crew with its lock", async () => {
    mount({ hosted: true, list: hostedList(row({ role: 'teammate', ownerName: 'Ada Lovelace' }), []) })
    const c = await chip()
    expect(c.getAttribute('aria-label')).toBe("You're in Design reviews, a Shared Crew on Acme Crews. Ada Lovelace shared it with you.")
    expect(within(c).getByTestId('hosted-crew-role').textContent).toBe('Teammate')
    cleanup()
    vi.restoreAllMocks()
    mount({ hosted: true, list: hostedList(row({ id: 'c-2', name: "Ada's notebook", kind: 'personal' }), []) })
    const p = await chip()
    expect(p.getAttribute('aria-label')).toBe("You're in Ada's notebook, a Private Crew on Acme Crews. You own it.")
    expect(within(p).getByTestId('hosted-crew-glyph').getAttribute('data-kind')).toBe('personal')
  })

  it('in a phone bar, the chip still names the Crew and its accessible name still carries the role', async () => {
    mount({
      hosted: true,
      list: hostedList(row({ role: 'teammate', ownerName: 'Ada Lovelace' }), []),
      wrap: ui => <header className="topbar topbar-phone topbar-single">{ui}</header>,
    })
    const c = await chip()
    expect(c.closest('.topbar-phone')).toBeTruthy()
    expect(within(c).getByText('Design reviews')).toBeTruthy()
    expect(c.getAttribute('aria-label')).toContain('Ada Lovelace shared it with you.')
    // The pieces the phone's stylesheet drops are the ones it names.
    expect(within(c).getByTestId('hosted-crew-role')).toBeTruthy()
    expect(within(c).getByTestId('hosted-crew-server').classList.contains('tb-hosted-server')).toBe(true)
  })

  it("lists the person's Crews on the server from the relay, this one checked, each with its state and owner", async () => {
    mount({
      hosted: true,
      list: hostedList(row({ role: 'teammate', ownerName: 'Ada Lovelace' }), [
        row({ id: 'c-3', name: 'Research notebook', kind: 'personal', state: 'stopped', connected: false }),
        row({ id: 'c-4', name: 'Launch room', role: 'owner', state: 'running' }),
        row({ id: 'c-5', name: 'Old box', kind: 'personal', state: 'stopping', connected: false }),
      ]),
    })
    const u = userEvent.setup()
    // The chip opens the menu itself: a hosted Crew has no local tab to show.
    await u.click(await chip())
    const group = await screen.findByTestId('hosted-crews-group')
    expect(within(group).getByText('Your Crews on Acme Crews')).toBeTruthy()
    const rows = within(group).getAllByTestId('hosted-crew-row')
    const text = (id: string) => rows.find(r => r.getAttribute('data-crew') === id)!.textContent
    expect(text('c-3')).toContain('Private · Stopped · Starts when you open it')
    expect(text('c-4')).toContain('Shared · Running · Owner')
    expect(text('c-1')).toContain('Shared by Ada Lovelace')
    const current = rows.find(r => r.getAttribute('data-crew') === 'c-1')!
    expect(current.getAttribute('role')).toBe('menuitemradio')
    expect(current.getAttribute('aria-checked')).toBe('true')
    expect(within(current).getByTestId('hosted-crew-current')).toBeTruthy()
    expect(rows.find(r => r.getAttribute('data-crew') === 'c-5')!.getAttribute('aria-disabled')).toBe('true')
    // The local switcher's own actions have nothing to act on here.
    expect(screen.queryByText(/Keep tab order fixed/i)).toBeNull()
  })

  it('opens another Crew through the relay as a top-level form POST naming only the Crew', async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(function (this: HTMLFormElement) {
      expect(this.method.toLowerCase()).toBe('post')
      expect(new URL(this.action).pathname).toBe(HOSTED_OPEN_PATH)
      expect([...new FormData(this).entries()]).toEqual([['crew', 'c-3']])
    })
    mount({
      hosted: true,
      list: hostedList(row({}), [row({ id: 'c-3', name: 'Research notebook', kind: 'personal', state: 'stopped' })]),
    })
    const u = userEvent.setup()
    await u.click(await chip())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Research notebook' }))
    expect(submit).toHaveBeenCalledTimes(1)
  })

  it('does not submit for the Crew on screen or a stopping one', async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {})
    mount({
      hosted: true,
      list: hostedList(row({}), [row({ id: 'c-5', name: 'Old box', state: 'stopping' })]),
    })
    const u = userEvent.setup()
    await u.click(await chip())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Old box' }))
    await u.click(screen.getByRole('menuitemradio', { name: 'Design reviews' }))
    expect(submit).not.toHaveBeenCalled()
  })

  it("ends the menu with the portal's Crews page in a new tab, and leaves it out with no portal", async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    mount({ hosted: true, list: hostedList(row({}), []) })
    const u = userEvent.setup()
    await u.click(await chip())
    await u.click(await screen.findByTestId('hosted-crews-all'))
    expect(screen.queryByTestId('hosted-crews-group')).toBeNull()
    expect(open).toHaveBeenCalledWith('https://crews.acme.example/crews', '_blank', 'noopener')
    cleanup()
    vi.restoreAllMocks()
    mount({ hosted: true, list: hostedList(row({}), [], null) })
    await u.click(await chip())
    await screen.findByTestId('hosted-crews-group')
    expect(screen.queryByTestId('hosted-crews-all')).toBeNull()
  })

  it('never asks the relay on a Crew no server hosts', async () => {
    const { read } = mount({ hosted: false })
    await screen.findByTestId('crew-switcher-add')
    await waitFor(() => expect(api.acpBackends).toHaveBeenCalled())
    expect(read).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: /^You're in / })).toBeNull()
  })
})

describe('openHostedCrew', () => {
  it('builds a hidden POST form with one crew field and submits it', () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {})
    openHostedCrew({ id: 'c-9' })
    const form = document.body.querySelector(`form[action="${HOSTED_OPEN_PATH}"]`) as HTMLFormElement
    expect(form.method.toLowerCase()).toBe('post')
    expect(form.style.display).toBe('none')
    expect([...new FormData(form).entries()]).toEqual([['crew', 'c-9']])
    expect(submit).toHaveBeenCalledTimes(1)
  })
})

describe('private servers in the local Crew switcher', () => {
  const server = (over: Partial<PrivateServerCrews> = {}): PrivateServerCrews => ({
    id: 'srv-1', name: 'Acme Crews', url: 'https://crews.acme.example', status: 'OK',
    crews: [
      { id: 'c-1', endpointId: 'e-1', name: 'Design reviews', kind: 'team', access: 'teammate', ownerName: 'Ada Lovelace', state: 'running', connected: true, lastActivityAt: null },
      { id: 'c-3', endpointId: 'e-3', name: 'Research notebook', kind: 'personal', access: 'owner', ownerName: 'Grace Hopper', state: 'stopped', connected: false, lastActivityAt: null },
    ],
    ...over,
  })

  it("lists a connected server's Crews under Remote Crews and opens one in a new tab through the gateway", async () => {
    const tab = { opener: {} as unknown, close: vi.fn(), location: { replace: vi.fn() } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    mount({ hosted: false, servers: [server()] })
    const openCall = vi.spyOn(api, 'privateServerOpen').mockResolvedValue({ url: 'https://abc.crews.acme.example/_kiro/relay/redeem?t=x' })
    const u = userEvent.setup()
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    const group = await screen.findByTestId('private-server-crews-group')
    expect(within(group).getByText('Remote Crews')).toBeTruthy()
    const rows = within(group).getAllByTestId('private-crew-switcher-row')
    expect(rows.map(r => r.getAttribute('data-crew'))).toEqual(['c-1', 'c-3'])
    expect(rows[0].textContent).toContain('Shared · Running · Shared by Ada Lovelace · Acme Crews')
    expect(rows[1].textContent).toContain('Private · Stopped · Acme Crews')
    await u.click(rows[1])
    expect(openCall).toHaveBeenCalledWith('srv-1', 'c-3')
    await waitFor(() => expect(tab.location.replace).toHaveBeenCalledWith('https://abc.crews.acme.example/_kiro/relay/redeem?t=x'))
    expect(tab.opener).toBeNull()
  })

  it('shows no rows for a server that is signed out or unreachable', async () => {
    mount({ hosted: false, servers: [server({ status: 'SIGNED_OUT', crews: [] }), server({ id: 'srv-2', status: 'UNREACHABLE', crews: [] })] })
    await screen.findByTestId('crew-switcher-add')
    await waitFor(() => expect(api.privateServerCrews).toHaveBeenCalled())
    expect(screen.queryByTestId('private-server-crews-group')).toBeNull()
  })
})
