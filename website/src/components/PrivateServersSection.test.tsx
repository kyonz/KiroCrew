import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { server } from '../../integration/mocks/server'
import { renderWithProviders } from '../test/helpers'
import PrivateServersSection from './PrivateServersSection'
import type { PrivateServer, PrivateServerCrews } from '../api/client'

const URL_A = 'https://crews.example.com'

const serverA: PrivateServer = {
  id: 'ps-aaaaaaaaaaaa', url: URL_A, name: 'Example Crews', signedIn: true,
  member: { name: 'Ada', email: 'ada@example.com' },
}

function fakeTab() {
  return { opener: {} as unknown, close: vi.fn(), location: { replace: vi.fn() } }
}

afterEach(() => {
  vi.restoreAllMocks()
})

function listServers(servers: PrivateServer[], crews: PrivateServerCrews[] = []) {
  server.use(
    http.get('*/api/private-servers', () => HttpResponse.json({ servers })),
    http.get('*/api/private-servers/crews', () => HttpResponse.json({ servers: crews })),
  )
}

function probeAnswer() {
  return http.post('*/api/private-servers/probe', async ({ request }) => {
    expect(await request.json()).toEqual({ url: URL_A })
    return HttpResponse.json({
      id: serverA.id,
      server: { url: URL_A, productName: 'Example Crews', accentColor: null, logoUrl: null, providers: ['dev'] },
    })
  })
}

async function typeAddressAndContinue() {
  fireEvent.change(await screen.findByTestId('private-server-url'), { target: { value: URL_A } })
  fireEvent.click(screen.getByTestId('private-server-continue'))
  expect(await screen.findByTestId('private-server-identity')).toHaveTextContent('Example Crews')
}

describe('PrivateServersSection: connect', () => {
  it('signs in on the server in a new tab and finishes when the gateway says so', async () => {
    let connected = false
    server.use(
      http.get('*/api/private-servers', () => HttpResponse.json({ servers: connected ? [serverA] : [] })),
      http.get('*/api/private-servers/crews', () => HttpResponse.json({ servers: [] })),
      probeAnswer(),
      http.post('*/api/private-servers/connect', async ({ request }) => {
        // Only this page's origin is sent; the gateway picks its own callback path.
        expect(await request.json()).toEqual({ url: URL_A, origin: window.location.origin })
        return HttpResponse.json({
          state: 'st-1', authorizeUrl: `${URL_A}/connect?state=st-1`, pasteCode: false,
          server: { url: URL_A, productName: 'Example Crews', accentColor: null, logoUrl: null, providers: [] },
        })
      }),
      http.get('*/api/private-servers/connect/status', ({ request }) => {
        expect(new URL(request.url).searchParams.get('state')).toBe('st-1')
        connected = true
        return HttpResponse.json({ status: 'connected', server: serverA })
      }),
    )
    const tab = fakeTab()
    const open = vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    renderWithProviders(<PrivateServersSection />)
    expect(await screen.findByTestId('private-servers-empty')).toBeVisible()
    fireEvent.click(screen.getByTestId('private-server-add'))
    await typeAddressAndContinue()
    fireEvent.click(screen.getByTestId('private-server-sign-in'))
    // The tab opens inside the click, cut from this page, then goes to the server.
    expect(open).toHaveBeenCalledWith('about:blank', '_blank')
    await waitFor(() => expect(tab.location.replace).toHaveBeenCalledWith(`${URL_A}/connect?state=st-1`))
    expect(tab.opener).toBeNull()
    expect(await screen.findByTestId('private-server-connected')).toHaveTextContent('Connected to Example Crews')
    // The list reads again and shows the server.
    expect(await screen.findByTestId('private-server-card')).toHaveTextContent('Ada on crews.example.com')
  })

  it('takes a pasted code where the server shows one', async () => {
    listServers([])
    server.use(
      probeAnswer(),
      http.post('*/api/private-servers/connect', () => HttpResponse.json({
        state: 'st-2', authorizeUrl: `${URL_A}/connect?state=st-2`, pasteCode: true,
        server: { url: URL_A, productName: 'Example Crews', accentColor: null, logoUrl: null, providers: [] },
      })),
      http.post('*/api/private-servers/connect/finish', async ({ request }) => {
        expect(await request.json()).toEqual({ state: 'st-2', code: 'ABCD-EFGH-JKLM' })
        return HttpResponse.json({ server: serverA })
      }),
    )
    vi.spyOn(window, 'open').mockReturnValue(fakeTab() as unknown as Window)
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-add'))
    await typeAddressAndContinue()
    fireEvent.click(screen.getByTestId('private-server-sign-in'))
    fireEvent.change(await screen.findByTestId('private-server-code'), { target: { value: ' ABCD-EFGH-JKLM ' } })
    fireEvent.click(screen.getByTestId('private-server-finish'))
    expect(await screen.findByTestId('private-server-connected')).toHaveTextContent('Connected to Example Crews')
  })

  it('says a wrong code did not work and goes back to sign in again', async () => {
    listServers([])
    server.use(
      probeAnswer(),
      http.post('*/api/private-servers/connect', () => HttpResponse.json({
        state: 'st-3', authorizeUrl: `${URL_A}/connect`, pasteCode: true,
        server: { url: URL_A, productName: 'Example Crews', accentColor: null, logoUrl: null, providers: [] },
      })),
      http.post('*/api/private-servers/connect/finish', () =>
        HttpResponse.json({ error: 'invalid code', code: 'INVALID_CODE' }, { status: 400 })),
    )
    vi.spyOn(window, 'open').mockReturnValue(fakeTab() as unknown as Window)
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-add'))
    await typeAddressAndContinue()
    fireEvent.click(screen.getByTestId('private-server-sign-in'))
    fireEvent.change(await screen.findByTestId('private-server-code'), { target: { value: 'nope' } })
    fireEvent.click(screen.getByTestId('private-server-finish'))
    expect(await screen.findByTestId('private-server-connect-error')).toHaveTextContent("That code didn't work")
    expect(screen.getByTestId('private-server-sign-in')).toBeVisible()
  })

  it('says an address is not a server', async () => {
    listServers([])
    server.use(http.post('*/api/private-servers/probe', () =>
      HttpResponse.json({ error: 'no', code: 'NOT_A_SERVER' }, { status: 502 })))
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-add'))
    fireEvent.change(await screen.findByTestId('private-server-url'), { target: { value: URL_A } })
    fireEvent.click(screen.getByTestId('private-server-continue'))
    expect(await screen.findByTestId('private-server-connect-error')).toHaveTextContent("isn't a Crew server")
  })
})

describe('PrivateServersSection: the connect dialog', () => {
  it('opens on the address field, with its primary action in the footer', async () => {
    listServers([])
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-add'))
    const field = await screen.findByTestId('private-server-url')
    await waitFor(() => expect(field).toHaveFocus())
    const footer = screen.getByTestId('private-server-continue').closest('.border-t')
    expect(footer).not.toBeNull()
    expect(footer).not.toContainElement(field)
  })
})

describe('PrivateServersSection: remote Crews', () => {
  const signedOut: PrivateServer = { id: 'ps-bbbbbbbbbbbb', url: 'https://b.example.com', name: 'B Crews', signedIn: true, member: null }
  const gone: PrivateServer = { id: 'ps-cccccccccccc', url: 'https://c.example.com', name: 'C Crews', signedIn: true, member: null }
  const crews: PrivateServerCrews[] = [
    {
      id: serverA.id, name: serverA.name, url: URL_A, status: 'OK', crews: [
        { id: 'c-aaaaaaaaaaaaaaaaaaaa', endpointId: 'ep-1', name: 'Platform team', kind: 'team', access: 'teammate', ownerName: 'Grace', state: 'running', connected: true, lastActivityAt: null },
        { id: 'c-bbbbbbbbbbbbbbbbbbbb', endpointId: 'ep-2', name: 'My sandbox', kind: 'personal', access: 'owner', ownerName: 'Ada', state: 'stopped', connected: false, lastActivityAt: null },
      ],
    },
    { id: signedOut.id, name: signedOut.name, url: signedOut.url, status: 'SIGNED_OUT', crews: [] },
    { id: gone.id, name: gone.name, url: gone.url, status: 'UNREACHABLE', crews: [] },
  ]

  it('says a server lists no Crews yet and links to the server to create one', async () => {
    listServers([serverA], [{ id: serverA.id, name: serverA.name, url: URL_A, status: 'OK', crews: [] }])
    renderWithProviders(<PrivateServersSection />)
    expect(await screen.findByTestId('private-server-empty')).toHaveTextContent('You have no Crews on Example Crews yet.')
    expect(screen.getByTestId('private-server-create')).toHaveAttribute('href', URL_A)
  })

  it("lists each server's Crews under its name and says why a server has none", async () => {
    listServers([serverA, signedOut, gone], crews)
    renderWithProviders(<PrivateServersSection />)
    const list = await screen.findByRole('list', { name: 'Crews on Example Crews' })
    const rows = within(list).getAllByTestId('private-crew-row')
    expect(rows.map(r => r.getAttribute('aria-label'))).toEqual(['Open Platform team', 'Open My sandbox'])
    // The server portal's own state words, as badges.
    expect(within(rows[0]).getByTestId('private-crew-state')).toHaveTextContent('Running')
    expect(rows[0]).toHaveTextContent('Shared by Grace')
    expect(within(rows[1]).getByTestId('private-crew-state')).toHaveTextContent('Stopped')
    expect(rows[1]).toHaveTextContent('Starts when you open it')
    const cards = screen.getAllByTestId('private-server-card')
    expect(within(cards[1]).getByTestId('private-server-signed-out')).toHaveTextContent('B Crews no longer accepts this sign-in')
    expect(within(cards[1]).getByTestId('private-server-reconnect')).toBeVisible()
    expect(within(cards[2]).getByTestId('private-server-unreachable')).toHaveTextContent("Can't reach C Crews right now")
    expect(within(cards[2]).queryByTestId('private-server-reconnect')).toBeNull()
  })

  it('opens a Crew in a new tab at the address the gateway answers', async () => {
    listServers([serverA], crews.slice(0, 1))
    server.use(http.post('*/api/private-servers/:id/open', async ({ params, request }) => {
      expect(params.id).toBe(serverA.id)
      expect(await request.json()).toEqual({ crewId: 'c-aaaaaaaaaaaaaaaaaaaa' })
      return HttpResponse.json({ url: 'https://ep-1.crews.example.com/_kiro/relay/redeem?ticket=t', via: 'link' })
    }))
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open Platform team' }))
    await waitFor(() => expect(tab.location.replace).toHaveBeenCalledWith('https://ep-1.crews.example.com/_kiro/relay/redeem?ticket=t'))
  })

  it("opens a Crew inside the desktop app through its bridge, never the system browser", async () => {
    listServers([serverA], crews.slice(0, 1))
    server.use(http.post('*/api/private-servers/:id/open', () =>
      HttpResponse.json({ url: 'https://ep-1.crews.example.com/_kiro/relay/redeem?ticket=t', via: 'link' })))
    const bridgeOpen = vi.fn().mockResolvedValue({ ok: true })
    ;(window as { privateCrewAPI?: unknown }).privateCrewAPI = { open: bridgeOpen }
    // The desktop shell hands every window.open to the system browser.
    const open = vi.spyOn(window, 'open')
    try {
      renderWithProviders(<PrivateServersSection />)
      fireEvent.click(await screen.findByRole('button', { name: 'Open Platform team' }))
      await waitFor(() => expect(bridgeOpen).toHaveBeenCalledWith('https://ep-1.crews.example.com/_kiro/relay/redeem?ticket=t'))
      expect(open).not.toHaveBeenCalled()
      expect(screen.queryByTestId('private-crew-refusal')).toBeNull()
    } finally {
      delete (window as { privateCrewAPI?: unknown }).privateCrewAPI
    }
  })

  it('closes the tab and says why when an open is refused', async () => {
    listServers([serverA], crews.slice(0, 1))
    server.use(http.post('*/api/private-servers/:id/open', () =>
      HttpResponse.json({ error: 'gone', code: 'SIGNED_OUT' }, { status: 409 })))
    const tab = fakeTab()
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open Platform team' }))
    expect(await screen.findByTestId('private-crew-refusal')).toHaveTextContent('no longer accepts this sign-in')
    expect(tab.close).toHaveBeenCalled()
  })

  it('opens Connect again on the server step for a signed-out server', async () => {
    listServers([signedOut], crews.slice(1, 2))
    server.use(http.post('*/api/private-servers/probe', async ({ request }) => {
      expect(await request.json()).toEqual({ url: signedOut.url })
      return HttpResponse.json({ id: signedOut.id, server: { url: signedOut.url, productName: 'B Crews', accentColor: null, logoUrl: null, providers: [] } })
    }))
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-reconnect'))
    expect(await screen.findByTestId('private-server-identity')).toHaveTextContent('B Crews')
    expect(screen.getByTestId('private-server-sign-in')).toBeVisible()
    // A phone's dialog has no room for Back, Cancel and Sign in in words: Back
    // shows only its arrow there and keeps its name, and the row may wrap.
    const footer = screen.getByTestId('private-server-connect-footer')
    expect(footer).toHaveClass('flex-wrap')
    const back = within(footer).getByRole('button', { name: 'Back' })
    expect(within(back).getByText('Back')).toHaveClass('sr-only', 'sm:not-sr-only')
  })

  it('keeps the server name whole and the account line readable beside the buttons', async () => {
    listServers([signedOut], crews.slice(1, 2))
    renderWithProviders(<PrivateServersSection />)
    await screen.findByTestId('private-server-reconnect')
    const who = screen.getByTestId('private-server-who')
    // A flex floor under the name block wraps the buttons below it on a phone;
    // with none it shrank to one truncated letter.
    expect(who.className).toMatch(/\bbasis-\[12rem\]/)
    const [name, account] = Array.from(who.children) as HTMLElement[]
    expect(name).toHaveTextContent(signedOut.name)
    expect(name.className).not.toMatch(/\btruncate\b/)
    expect(account).toHaveAttribute('title', account.textContent ?? '')
  })

  it('lines the Crew rows up with the server above and lets a narrow row wrap', async () => {
    listServers([serverA], crews.slice(0, 1))
    renderWithProviders(<PrivateServersSection />)
    const row = await screen.findByRole('button', { name: 'Open Platform team' })
    // One number written twice: the list's pull-back cancels the row's own inset.
    expect(row).toHaveClass('px-2')
    expect(row.closest('ul')).toHaveClass('-mx-2')
    // A phone leaves the text a narrow column beside Open: it wraps, never runs under it.
    expect(within(row).getByTestId('crew-open-row-name').className).not.toMatch(/\btruncate\b/)
    expect(within(row).getByTestId('crew-open-row-status')).toHaveClass('flex-wrap')
  })

  it('disconnects after a confirm and reads the list again', async () => {
    let servers = [serverA]
    server.use(
      http.get('*/api/private-servers', () => HttpResponse.json({ servers })),
      http.get('*/api/private-servers/crews', () => HttpResponse.json({ servers: [] })),
      http.delete('*/api/private-servers/:id', ({ params }) => {
        expect(params.id).toBe(serverA.id)
        servers = []
        return HttpResponse.json({ ok: true, revoked: true })
      }),
    )
    renderWithProviders(<PrivateServersSection />)
    fireEvent.click(await screen.findByTestId('private-server-disconnect'))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disconnect' }))
    expect(await screen.findByTestId('private-servers-empty')).toBeVisible()
  })

  it('renders nothing in a build that keeps private servers off', async () => {
    let read = false
    server.use(http.get('*/api/private-servers', () => {
      read = true
      return HttpResponse.json({ error: 'off', code: 'PRIVATE_SERVERS_OFF' }, { status: 404 })
    }))
    const view = renderWithProviders(<PrivateServersSection />)
    await waitFor(() => expect(read).toBe(true))
    await waitFor(() => expect(view.container).toBeEmptyDOMElement())
  })
})
