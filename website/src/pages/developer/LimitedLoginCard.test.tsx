/**
 * A hosted Crew owner's limited Claude Code login card: the team warning the owner
 * confirms first, the sign-in address and pasted code, a pasted token, sign-out,
 * and what a teammate sees. The token never comes back from the gateway.
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { describe, expect, it } from 'vitest'
import { server } from '../../../integration/mocks/server'
import type { HarnessLimitedLogin } from '../../api/client'
import { LimitedLoginCard } from './LimitedLoginCard'

const BASE = '*/api/harness-limited-login/claude'
const URL = 'https://claude.ai/oauth/authorize?state=fake'

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <LimitedLoginCard backend="claude" name="Claude Code" />
    </QueryClientProvider>,
  )
}

/** Serves the status, and lets a write flip what it says. */
function serve(initial: HarnessLimitedLogin) {
  let status = initial
  const bodies: Record<string, unknown>[] = []
  server.use(
    http.get(BASE, () => HttpResponse.json(status)),
    http.post(`${BASE}/start`, async ({ request }) => {
      bodies.push(await request.json() as Record<string, unknown>)
      status = { ...status, flow: { state: 'awaiting_code', url: URL } }
      return HttpResponse.json({ url: URL, flow: { state: 'awaiting_code', url: URL } })
    }),
    http.post(`${BASE}/code`, async ({ request }) => {
      bodies.push(await request.json() as Record<string, unknown>)
      status = { ...status, stored: true, flow: undefined }
      return HttpResponse.json({ ok: true, stored: true })
    }),
    http.post(`${BASE}/token`, async ({ request }) => {
      const body = await request.json() as { token: string }
      bodies.push(body)
      if (!body.token.startsWith('sk-ant-oat')) {
        return HttpResponse.json({ error: 'x', code: 'limited_login_invalid_token' }, { status: 400 })
      }
      status = { ...status, stored: true }
      return HttpResponse.json({ ok: true, stored: true })
    }),
    http.delete(BASE, () => {
      status = { ...status, stored: false }
      return HttpResponse.json({ ok: true, stored: false })
    }),
  )
  return bodies
}

const OWNER_TEAM: HarnessLimitedLogin = { available: true, stored: false, team: true, may_sign_in: true, setup_supported: true }

describe('LimitedLoginCard', () => {
  it('has the team Crew owner confirm the warning, then signs in with the pasted code', async () => {
    const bodies = serve(OWNER_TEAM)
    renderCard()
    expect(await screen.findByTestId('limited-login-team-warning')).toHaveTextContent(
      "a teammate's agent can read it",
    )
    const start = screen.getByTestId('limited-login-start')
    expect(start).toBeDisabled()
    fireEvent.click(screen.getByTestId('limited-login-confirm'))
    expect(start).toBeEnabled()
    fireEvent.click(start)

    const open = await screen.findByTestId('limited-login-open')
    expect(open).toHaveAttribute('href', URL)
    expect(open).toHaveAttribute('target', '_blank')
    fireEvent.change(screen.getByTestId('limited-login-code'), { target: { value: 'abc#state' } })
    fireEvent.click(screen.getByTestId('limited-login-finish'))

    expect(await screen.findByTestId('limited-login-notice')).toHaveTextContent('Signed in.')
    await waitFor(() => expect(screen.getByTestId('limited-login-sign-out')).toBeVisible())
    expect(bodies).toEqual([{ confirm_team: true }, { code: 'abc#state' }])
  })

  it('keeps a pasted token and refuses another credential in plain words', async () => {
    const bodies = serve({ ...OWNER_TEAM, team: false })
    renderCard()
    expect(screen.queryByTestId('limited-login-team-warning')).toBeNull()
    const field = await screen.findByTestId('limited-login-token')
    expect(field).toHaveAttribute('type', 'password')
    fireEvent.change(field, { target: { value: 'sk-ant-api03-full-key' } })
    fireEvent.click(screen.getByTestId('limited-login-save-token'))
    expect(await screen.findByTestId('limited-login-error')).toHaveTextContent(
      "That isn't a token from claude setup-token.",
    )
    fireEvent.change(field, { target: { value: 'sk-ant-oat01-fake' } })
    fireEvent.click(screen.getByTestId('limited-login-save-token'))
    await waitFor(() => expect(screen.getByTestId('limited-login-sign-out')).toBeVisible())
    expect(bodies.at(-1)).toEqual({ token: 'sk-ant-oat01-fake', confirm_team: false })
  })

  it('signs out and says the token is revoked at claude.ai', async () => {
    serve({ ...OWNER_TEAM, stored: true })
    renderCard()
    fireEvent.click(await screen.findByTestId('limited-login-sign-out'))
    expect(await screen.findByTestId('limited-login-notice')).toHaveTextContent('claude.ai')
    await waitFor(() => expect(screen.getByTestId('limited-login-start')).toBeVisible())
  })

  it('shows a teammate the status and no way to change it', async () => {
    serve({ available: true, stored: true, team: true, may_sign_in: false, setup_supported: true })
    renderCard()
    expect(await screen.findByTestId('limited-login-owner-only')).toHaveTextContent(
      "This Crew's owner signed Claude Code in with a limited login.",
    )
    expect(screen.queryByTestId('limited-login-start')).toBeNull()
    expect(screen.queryByTestId('limited-login-token')).toBeNull()
    expect(screen.queryByTestId('limited-login-sign-out')).toBeNull()
  })

  it('offers only the pasted token where the Crew cannot run the command', async () => {
    serve({ ...OWNER_TEAM, team: false, setup_supported: false })
    renderCard()
    expect(await screen.findByTestId('limited-login-token')).toBeInTheDocument()
    expect(screen.queryByTestId('limited-login-start')).toBeNull()
  })

  it('renders nothing where the Crew does not offer it', async () => {
    let asked = false
    server.use(http.get(BASE, () => { asked = true; return HttpResponse.json({ available: false }) }))
    const { container } = renderCard()
    await waitFor(() => expect(asked).toBe(true))
    expect(container).toBeEmptyDOMElement()
  })
})
