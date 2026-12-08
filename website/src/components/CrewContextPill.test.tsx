/**
 * The top bar's Crew pill: which Crew this is, at the top left of the "Run a
 * command" field (a phone: its header's leading cell), and a menu to the
 * Crews of Private Shared Crews servers.
 *
 * Visibility: inside a hosted Crew, or on this computer's Crew with a
 * connected server that answered its Crews; nowhere else. Inside a hosted Crew
 * it defaults to that Crew (name, server, role) and its menu is the person's
 * Crews on the server from the relay, left through the relay's open as a
 * top-level form. On this computer it defaults to "This Crew" and its menu is
 * "This Crew" then one group per server; a Crew opens in a new tab in a browser
 * and through the desktop app's bridge (never the system browser) there.
 */
import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import {
  api, type AcpBackendsAnswer, type HostedCrew, type HostedCrews, type PrivateServerCrews,
} from '../api/client'
import CrewContextPill from './CrewContextPill'
import { useCrewContext } from '../hooks/useCrewContext'
import { HOSTED_OPEN_PATH, openHostedCrew } from '../hooks/useHostedCrews'
import { renderWithProviders } from '../test/helpers'

const row = (over: Partial<HostedCrew>): HostedCrew => ({
  id: 'c-1', name: 'Design reviews', shared: true, role: 'owner', state: 'running',
  connected: true, current: false, ...over,
})

function hostedList(current: HostedCrew, others: HostedCrew[], portalUrl: string | null = 'https://crews.acme.example/crews'): HostedCrews {
  const cur = { ...current, current: true }
  return { server: { name: 'Acme Crews', portalUrl }, current: cur, crews: [...others, cur] }
}

const hostedAnswer: AcpBackendsAnswer = {
  backends: [],
  hosted: { server_name: 'Acme Crews', service_account: false, may_sign_in: true },
}

const server = (over: Partial<PrivateServerCrews> = {}): PrivateServerCrews => ({
  id: 'srv-1', name: 'Acme Crews', url: 'https://crews.acme.example', status: 'OK',
  crews: [
    { id: 'c-1', endpointId: 'e-1', name: 'Design reviews', shared: true, access: 'teammate', ownerName: 'Ada Lovelace', state: 'running', connected: true, lastActivityAt: null },
    { id: 'c-3', endpointId: 'e-3', name: 'Research notebook', shared: false, access: 'owner', ownerName: 'Grace Hopper', state: 'stopped', connected: false, lastActivityAt: null },
  ],
  ...over,
})

function Harness({ form }: { form: 'bar' | 'phone' }) {
  const ctx = useCrewContext()
  return ctx ? <CrewContextPill ctx={ctx} form={form} /> : <span data-testid="no-pill" />
}

function mount({ hosted, list, servers = [], form = 'bar' }: {
  hosted: boolean
  list?: HostedCrews
  servers?: PrivateServerCrews[]
  form?: 'bar' | 'phone'
}) {
  vi.spyOn(api, 'acpBackends').mockResolvedValue(hosted ? hostedAnswer : { backends: [] })
  const read = vi.spyOn(api, 'hostedCrews').mockResolvedValue(list as HostedCrews)
  vi.spyOn(api, 'privateServers').mockResolvedValue({
    servers: servers.map(s => ({ id: s.id, url: s.url, name: s.name, signedIn: true, member: { name: 'Grace Hopper', email: 'grace@acme.example' } })),
  })
  const crews = vi.spyOn(api, 'privateServerCrews').mockResolvedValue({ servers })
  renderWithProviders(<Harness form={form} />)
  return { read, crews }
}

const pill = () => screen.findByTestId('crew-pill')

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  // `openHostedCrew` leaves its form for the navigation it starts to discard.
  document.body.querySelectorAll(`form[action="${HOSTED_OPEN_PATH}"]`).forEach(f => f.remove())
  delete (window as { privateCrewAPI?: unknown }).privateCrewAPI
  cleanup()
  vi.restoreAllMocks()
})

describe('when the pill shows', () => {
  it('shows nothing on a Crew no server hosts with no private server, and never asks the relay', async () => {
    const { read } = mount({ hosted: false })
    await waitFor(() => expect(api.privateServers).toHaveBeenCalled())
    await waitFor(() => expect(api.acpBackends).toHaveBeenCalled())
    expect(screen.getByTestId('no-pill')).toBeTruthy()
    expect(read).not.toHaveBeenCalled()
  })

  it('shows nothing when every connected server is signed out or unreachable', async () => {
    const { crews } = mount({ hosted: false, servers: [server({ status: 'SIGNED_OUT', crews: [] }), server({ id: 'srv-2', status: 'UNREACHABLE', crews: [] })] })
    await waitFor(() => expect(crews).toHaveBeenCalled())
    expect(screen.getByTestId('no-pill')).toBeTruthy()
  })

  it('shows for a connected server that answered, even with no Crews yet', async () => {
    mount({ hosted: false, servers: [server({ crews: [] })] })
    const u = userEvent.setup()
    await u.click(await pill())
    expect(await screen.findByTestId('private-server-pill-empty')).toBeTruthy()
  })
})

describe('inside a hosted Crew', () => {
  it('defaults to this Crew: its mark, name, server and the Owner role, said whole in its name', async () => {
    mount({ hosted: true, list: hostedList(row({ role: 'owner' }), []) })
    const p = await pill()
    expect(p.getAttribute('data-kind')).toBe('hosted')
    expect(p.getAttribute('aria-label')).toBe("You're in Design reviews on Acme Crews. You own it.")
    expect(p.getAttribute('aria-haspopup')).toBe('menu')
    expect(within(p).getByText('Design reviews')).toBeTruthy()
    expect(within(p).getByTestId('crew-pill-server').textContent).toBe('Acme Crews')
    expect(within(p).getByTestId('crew-pill-role').textContent).toBe('Owner')
    expect(within(p).getByTestId('crew-pill-glyph').getAttribute('data-kind')).toBe('shared')
  })

  it("names a teammate's role and who shared it, and marks a Crew nobody shares as one person's", async () => {
    mount({ hosted: true, list: hostedList(row({ role: 'teammate', ownerName: 'Ada Lovelace' }), []) })
    const p = await pill()
    expect(p.getAttribute('aria-label')).toBe("You're in Design reviews on Acme Crews. Ada Lovelace shared it with you.")
    expect(within(p).getByTestId('crew-pill-role').textContent).toBe('Teammate')
    cleanup()
    vi.restoreAllMocks()
    mount({ hosted: true, list: hostedList(row({ id: 'c-2', name: "Ada's notebook", shared: false }), []) })
    const q = await pill()
    expect(q.getAttribute('aria-label')).toBe("You're in Ada's notebook on Acme Crews. You own it.")
    // Every Crew can be shared: the role says what the person is, never a kind.
    expect(within(q).getByTestId('crew-pill-role').textContent).toBe('Owner')
    expect(within(q).getByTestId('crew-pill-glyph').getAttribute('data-kind')).toBe('unshared')
  })

  it("lists the person's Crews on the server, this one checked, with their states and owners", async () => {
    mount({
      hosted: true,
      list: hostedList(row({ role: 'teammate', ownerName: 'Ada Lovelace' }), [
        row({ id: 'c-3', name: 'Research notebook', shared: false, state: 'stopped', connected: false }),
        row({ id: 'c-4', name: 'Launch room', role: 'owner', state: 'running' }),
        row({ id: 'c-5', name: 'Old box', shared: false, state: 'stopping', connected: false }),
      ]),
    })
    const u = userEvent.setup()
    await u.click(await pill())
    const menu = await screen.findByTestId('crew-pill-menu')
    expect(within(menu).queryByTestId('crew-pill-local-group')).toBeNull()
    const group = within(menu).getByTestId('hosted-crews-group')
    expect(within(group).getByText('Your Crews on Acme Crews')).toBeTruthy()
    const rows = within(group).getAllByTestId('hosted-crew-row')
    const text = (id: string) => rows.find(r => r.getAttribute('data-crew') === id)!.textContent
    expect(text('c-3')).toContain('Owner · Stopped · Starts when you open it')
    expect(text('c-4')).toContain('Owner · Running')
    expect(text('c-1')).toContain('Shared by Ada Lovelace · Running')
    // No row names a kind of Crew.
    for (const r of rows) expect(r.textContent).not.toMatch(/Private|Shared ·/)
    const current = rows.find(r => r.getAttribute('data-crew') === 'c-1')!
    expect(current.getAttribute('role')).toBe('menuitemradio')
    expect(current.getAttribute('aria-checked')).toBe('true')
    expect(rows.find(r => r.getAttribute('data-crew') === 'c-5')!.getAttribute('aria-disabled')).toBe('true')
  })

  it('reads the list again each time the menu opens', async () => {
    const { read } = mount({ hosted: true, list: hostedList(row({}), []) })
    const u = userEvent.setup()
    await pill()
    const before = read.mock.calls.length
    await u.click(await pill())
    await waitFor(() => expect(read.mock.calls.length).toBeGreaterThan(before))
  })

  it('leaves for another Crew through the relay as a top-level form POST naming only the Crew', async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(function (this: HTMLFormElement) {
      expect(this.method.toLowerCase()).toBe('post')
      expect(new URL(this.action).pathname).toBe(HOSTED_OPEN_PATH)
      expect([...new FormData(this).entries()]).toEqual([['crew', 'c-3']])
    })
    mount({ hosted: true, list: hostedList(row({}), [row({ id: 'c-3', name: 'Research notebook', shared: false, state: 'stopped' })]) })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Research notebook' }))
    expect(submit).toHaveBeenCalledTimes(1)
  })

  it('does not leave for the Crew on screen or a stopping one', async () => {
    const submit = vi.spyOn(HTMLFormElement.prototype, 'submit').mockImplementation(() => {})
    mount({ hosted: true, list: hostedList(row({}), [row({ id: 'c-5', name: 'Old box', state: 'stopping' })]) })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Old box' }))
    await u.click(screen.getByRole('menuitemradio', { name: 'Design reviews' }))
    expect(submit).not.toHaveBeenCalled()
  })

  it("ends with the portal's Crews page, and leaves it out with no portal", async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    mount({ hosted: true, list: hostedList(row({}), []) })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByTestId('hosted-crews-all'))
    expect(open).toHaveBeenCalledWith('https://crews.acme.example/crews', '_blank', 'noopener')
    await waitFor(() => expect(screen.queryByTestId('crew-pill-menu')).toBeNull())
    cleanup()
    vi.restoreAllMocks()
    mount({ hosted: true, list: hostedList(row({}), [], null) })
    await u.click(await pill())
    await screen.findByTestId('hosted-crews-group')
    expect(screen.queryByTestId('hosted-crews-all')).toBeNull()
  })
})

describe("on this computer's Crew with private servers", () => {
  it('defaults to This Crew, checked, then each server with its Crews and its portal', async () => {
    mount({ hosted: false, servers: [server(), server({ id: 'srv-2', name: 'Lab Crews', url: 'https://lab.example', crews: [] })] })
    const p = await pill()
    expect(p.getAttribute('data-kind')).toBe('local')
    expect(p.getAttribute('aria-label')).toBe("You're in this computer's own Crew.")
    expect(within(p).getByText('This Crew')).toBeTruthy()
    expect(within(p).getByTestId('crew-pill-glyph').getAttribute('data-kind')).toBe('local')
    expect(within(p).queryByTestId('crew-pill-role')).toBeNull()
    const u = userEvent.setup()
    await u.click(p)
    const menu = await screen.findByTestId('crew-pill-menu')
    const local = within(menu).getByTestId('crew-pill-local-row')
    // The row names the group, so the group draws no heading repeating it.
    expect(within(menu).getByTestId('crew-pill-local-group').getAttribute('aria-label')).toBe('This Crew')
    expect(within(menu).getAllByText('This Crew')).toHaveLength(1)
    expect(local.getAttribute('role')).toBe('menuitemradio')
    expect(local.getAttribute('aria-checked')).toBe('true')
    const groups = within(menu).getAllByTestId('private-server-pill-group')
    expect(groups.map(g => g.getAttribute('data-server'))).toEqual(['srv-1', 'srv-2'])
    expect(within(groups[0]).getByText('Acme Crews')).toBeTruthy()
    const rows = within(groups[0]).getAllByTestId('private-crew-pill-row')
    expect(rows.map(r => r.getAttribute('data-crew'))).toEqual(['c-1', 'c-3'])
    expect(rows[0].textContent).toContain('Shared by Ada Lovelace · Running')
    expect(rows[1].textContent).toContain('Owner · Stopped · Starts when you open it')
    expect(within(groups[1]).getByText('You have no Crews on Lab Crews yet.')).toBeTruthy()
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    await u.click(within(groups[0]).getByTestId('private-server-pill-all'))
    expect(open).toHaveBeenCalledWith('https://crews.acme.example/crews', '_blank', 'noopener')
  })

  it('opens a Crew in a new tab in a browser, through the gateway', async () => {
    const tab = { opener: {} as unknown, close: vi.fn(), location: { replace: vi.fn() } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    mount({ hosted: false, servers: [server()] })
    const openCall = vi.spyOn(api, 'privateServerOpen').mockResolvedValue({ url: 'https://abc.crews.acme.example/_kiro/relay/redeem?t=x', via: 'link' })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Research notebook' }))
    expect(openCall).toHaveBeenCalledWith('srv-1', 'c-3')
    await waitFor(() => expect(tab.location.replace).toHaveBeenCalledWith('https://abc.crews.acme.example/_kiro/relay/redeem?t=x'))
    expect(tab.opener).toBeNull()
  })

  it('opens a Crew inside the desktop app through its bridge, never in a browser tab', async () => {
    const bridgeOpen = vi.fn().mockResolvedValue({ ok: true })
    ;(window as { privateCrewAPI?: unknown }).privateCrewAPI = { open: bridgeOpen }
    const winOpen = vi.spyOn(window, 'open').mockReturnValue(null)
    mount({ hosted: false, servers: [server()] })
    vi.spyOn(api, 'privateServerOpen').mockResolvedValue({ url: 'http://kcr-0123456789abcdef.localhost:8484/', via: 'relay' })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Design reviews' }))
    await waitFor(() => expect(bridgeOpen).toHaveBeenCalledWith('http://kcr-0123456789abcdef.localhost:8484/'))
    expect(winOpen).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('crew-pill-menu')).toBeNull())
  })

  it("says so under the row when the desktop app's window could not open", async () => {
    ;(window as { privateCrewAPI?: unknown }).privateCrewAPI = { open: vi.fn().mockResolvedValue({ ok: false, error: 'INVALID_URL' }) }
    mount({ hosted: false, servers: [server()] })
    vi.spyOn(api, 'privateServerOpen').mockResolvedValue({ url: 'https://abc.crews.acme.example/', via: 'link' })
    const u = userEvent.setup()
    await u.click(await pill())
    await u.click(await screen.findByRole('menuitem', { name: 'Open Design reviews' }))
    expect(await screen.findByTestId('private-crew-pill-refusal')).toBeTruthy()
  })
})

describe('forms and placement', () => {
  it('the phone form carries its own hook for the 44px target and the name cap', async () => {
    mount({ hosted: true, list: hostedList(row({}), []), form: 'phone' })
    const p = await pill()
    expect(p.getAttribute('data-form')).toBe('phone')
    expect(p.classList.contains('tb-crew-pill')).toBe(true)
    expect(p.querySelector('.tb-crew-pill-name')).toBeTruthy()
    await userEvent.setup().click(p)
    const menu = await screen.findByTestId('crew-pill-menu')
    expect(menu.getAttribute('data-form')).toBe('phone')
    expect(menu.classList.contains('tb-crew-pill-menu')).toBe(true)
    const css = readFileSync(join(__dirname, '../styles/shell-chrome.css'), 'utf8')
    // 24px high plus 10px above and below: a 44px touch target.
    expect(css).toMatch(/\.tb-crew-pill\[data-form="phone"\]::after\{content:"";position:absolute;inset:-10px 0\}/)
    expect(css).toMatch(/\.tb-crew-pill\[data-form="phone"\] \.tb-crew-pill-name\{max-width:min\(128px,calc\(100vw - 250px\)\)\}/)
    // Its menu's one-line rows are 44px tall on a phone too.
    expect(css).toMatch(/\.tb-crew-pill-menu\[data-form="phone"\] \[role\^="menuitem"\]\{min-height:44px\}/)
    // The server and the role show only in the desktop field, and only with room.
    expect(css).toMatch(/\.tb-crew-pill \.tb-crew-pill-server,\.tb-crew-pill \.tb-crew-pill-role\{display:none\}/)
    expect(css).toMatch(/@container tb-search \(min-width: 300px\)\{\s*\.tb-crew-pill\[data-form="bar"\] \.tb-crew-pill-role\{display:inline\}/)
    expect(css).toMatch(/@container tb-search \(min-width: 440px\)\{\s*\.tb-crew-pill\[data-form="bar"\] \.tb-crew-pill-server\{display:inline\}/)
  })

  it('sits at the top left of the search field on a desktop bar and in the leading cell on a phone', () => {
    const src = readFileSync(join(__dirname, '../shell/topbar/shellHeader.tsx'), 'utf8')
    // One trigger element whether or not a pill shows; the pill lies over its left end.
    expect(src.split("{...uiLocation('shell.search')}").length).toBe(2)
    const group = src.slice(src.indexOf('data-testid="topbar-search-group"'))
    const overlay = group.indexOf('<div className="absolute left-0.5 top-0.5 bottom-0.5 flex items-center max-w-[60%]">')
    expect(overlay).toBeGreaterThan(group.indexOf('{searchTrigger}'))
    expect(group.indexOf('{searchTrigger}')).toBeGreaterThan(-1)
    expect(group.indexOf('<CrewPill ctx={crewContext} form="bar" />')).toBeGreaterThan(overlay)
    const css = readFileSync(join(__dirname, '../styles/shell-chrome.css'), 'utf8')
    expect(css).toMatch(/\.tb-search-group \.tb-search-trigger\{padding-left:calc\(var\(--tb-pill-w, 0px\) \+ 12px\)\}/)
    const lead = src.slice(src.indexOf('data-testid="topbar-lead"'))
    expect(lead.indexOf('<CrewPill ctx={crewContext} form="phone" />')).toBeLessThan(lead.indexOf('getTopBarWidgets()'))
    // A relay Crew's pane and the tab strip above it never draw it.
    expect(src).toMatch(/const crewContext = paneForm \|\| tabStripOnly \? null : crewContextRead/)
    // Inside a hosted Crew the pill is the one indicator: the Crew switcher is
    // drawn in neither the desktop bar nor the phone's leading cell.
    expect(src).toMatch(/const hostedPill = crewContext\?\.kind === 'hosted'/)
    expect(src.match(/<CrewSwitcher[ />]/g)?.length).toBe(2)
    expect(src).toContain('{!paneForm && !hostedPill && <CrewSwitcher />}')
    expect(src).toContain('{!paneForm && !hostedPill && <CrewSwitcher compact={membersRoute} />}')
  })
})

describe('the bar form', () => {
  it('reports its width to the search field so the label starts after it', async () => {
    vi.spyOn(api, 'acpBackends').mockResolvedValue(hostedAnswer)
    vi.spyOn(api, 'hostedCrews').mockResolvedValue(hostedList(row({}), []))
    vi.spyOn(api, 'privateServers').mockResolvedValue({ servers: [] })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ width: 151.2 } as DOMRect)
    renderWithProviders(<div className="tb-search-group" data-testid="group"><Harness form="bar" /></div>)
    await pill()
    expect(screen.getByTestId('group').style.getPropertyValue('--tb-pill-w')).toBe('152px')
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

describe("a person's own Crew on a private server", () => {
  it('reads Owner before its state, as the hosted menu does', async () => {
    mount({
      hosted: false,
      servers: [server({ crews: [
        { id: 'c-5', endpointId: 'e-5', name: 'Docs team', shared: true, access: 'owner', ownerName: 'Grace Hopper', state: 'running', connected: true, lastActivityAt: null },
      ] })],
    })
    const u = userEvent.setup()
    await u.click(await pill())
    const menu = await screen.findByTestId('crew-pill-menu')
    expect(within(menu).getByTestId('private-crew-pill-row').textContent).toContain('Owner · Running')
  })
})
