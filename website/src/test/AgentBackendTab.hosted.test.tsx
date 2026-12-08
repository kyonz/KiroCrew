/**
 * A Crew a Private Shared Crews server hosts is reached only through the relay, so
 * a harness whose sign-in cannot finish from a browser on another machine is shown
 * as "Not available on this hosted Crew", with the reason and no Use button
 * (`remote_sign_in` on its `GET /api/acp-backends` row, `kiro_crew.hosted_sign_in`).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'

import type { AcpBackendProbe } from '../api/client'
import { acpProbeBlocksUse, acpProbeState, hostedUnavailableLine, serverCredentialPhrase } from '../api/acpBackend'

const { patchConfigMock, kirocrewConfigMock, schemaMock, acpBackendsMock, acpBackendRecheckMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn(() => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({ agent: { acp_backend: 'kas' } })),
  schemaMock: vi.fn(),
  acpBackendsMock: vi.fn(),
  acpBackendRecheckMock: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    kirocrewConfig: kirocrewConfigMock,
    patchConfig: patchConfigMock,
    acpBackends: acpBackendsMock,
    acpBackendRecheck: acpBackendRecheckMock,
  },
}))

vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () => schemaMock(),
}))

vi.mock('../pages/developer/LimitedLoginCard', () => ({
  LimitedLoginCard: ({ backend }: { backend: string }) => <div data-testid={`limited-login-card-${backend}`} />,
}))

vi.mock('../pages/developer/KiroAccountStatusLine', () => ({
  KiroAccountStatusLine: () => <div data-testid="kiro-account-status-line" />,
}))

import { schemaWith, probeRow, wrap } from './AgentBackendTabTestUtils'

const hosted = (row: AcpBackendProbe, supported: boolean, reason: string = ''): AcpBackendProbe => ({
  ...row,
  remote_sign_in: {
    supported,
    methods: supported ? ['kiro_device'] : [],
    reason: reason as NonNullable<AcpBackendProbe['remote_sign_in']>['reason'],
    server_name: 'Acme Crews',
  },
})

const rows = [
  hosted(probeRow('kas'), true),
  hosted(probeRow('kiro'), false, 'no_terminal'),
  hosted(probeRow('antigravity'), false, 'local_browser_only'),
]

beforeEach(() => {
  localStorage.clear()
  patchConfigMock.mockClear()
  kirocrewConfigMock.mockResolvedValue({ agent: { acp_backend: 'kas' } })
  acpBackendsMock.mockReset()
  acpBackendRecheckMock.mockReset()
  schemaMock.mockReturnValue(schemaWith(['kiro', 'kas', 'antigravity']))
  acpBackendsMock.mockResolvedValue({
    backends: rows,
    hosted: { server_name: 'Acme Crews', kind: 'team', service_account: false, may_sign_in: true },
  })
})

describe('the probe verdict on a hosted Crew', () => {
  it('blocks a harness the Crew cannot sign in, and only that', () => {
    expect(acpProbeState(rows[1])).toBe('hosted_unavailable')
    expect(acpProbeBlocksUse(rows[1])).toBe(true)
    expect(acpProbeState(rows[0])).toBe('installed')
    // No field (a Crew no server hosts, an older gateway) is never a block.
    expect(acpProbeBlocksUse(probeRow('antigravity'))).toBe(false)
  })

  it('words each reason in one sentence, naming no host', () => {
    expect(hostedUnavailableLine(rows[2])).toBe(
      "Not available on this hosted Crew: Google Antigravity signs in only through a browser on the Crew's own machine, which nobody using this Crew can reach.",
    )
    expect(hostedUnavailableLine(hosted(probeRow('kas'), false, 'server_managed'))).toContain(
      "its server manages this Crew's Kiro account",
    )
    expect(hostedUnavailableLine(rows[0])).toBe('')
  })

  it('points the owner of a team Crew at a service account for Claude Code', () => {
    const claude = (reason: string): AcpBackendProbe => {
      const row = hosted(probeRow('claude'), false, reason)
      return { ...row, remote_sign_in: { ...row.remote_sign_in!, server_credential: 'ANTHROPIC_API_KEY' } }
    }
    expect(hostedUnavailableLine(claude('needs_service_account'))).toBe(
      "Not available on this hosted Crew: a team Crew never gets its owner's own Claude Code sign-in. An admin can add an Anthropic API key to a service account, and the owner can then move this Crew onto it.",
    )
    expect(hostedUnavailableLine(claude('service_account_lacks_key'))).toBe(
      'Not available on this hosted Crew: the service account it runs on carries no key Claude Code can use. An admin can add an Anthropic API key to that account.',
    )
  })

  it('names a credential it has no phrase for by its variable', () => {
    expect(serverCredentialPhrase('KIRO_API_KEY')).toBe('a Kiro API key')
    expect(serverCredentialPhrase('OTHER_KEY')).toBe('OTHER_KEY')
    expect(serverCredentialPhrase(undefined)).toBe('its key')
  })
})

describe('Settings > Agent Harness on a hosted Crew', () => {
  it('shows an unavailable harness with its reason and no switch', async () => {
    wrap()
    fireEvent.click(await screen.findByRole('radio', { name: 'Kiro CLI' }))
    const row = screen.getByRole('radio', { name: 'Kiro CLI' }).closest('label') as HTMLElement
    expect(within(row).getByTestId('agent-hosted-unavailable').textContent).toBe('Not available on this hosted Crew')
    // The longest status a row carries wraps inside the row on a phone rather than
    // running past its padding: the badge may wrap, and nothing above it holds it wide.
    const badge = within(row).getByTestId('agent-hosted-unavailable')
    expect(badge).toHaveClass('whitespace-normal', 'max-w-full')
    for (let el = badge.parentElement; el && el !== row; el = el.parentElement) expect(el).toHaveClass('max-w-full')
    expect((await screen.findByTestId('agent-harness-hosted-unavailable')).textContent).toBe(
      'Not available on this hosted Crew: Kiro CLI signs in from a terminal, and this Crew has no Terminal you can open. A personal Crew offers one.',
    )
    expect(screen.getByRole('button', { name: 'Use Kiro CLI' })).toBeDisabled()
    expect(screen.queryByText('New sessions switch from Kiro Agent to Kiro CLI.')).toBeNull()
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('offers Claude Code on a team Crew whose service account carries its key', async () => {
    schemaMock.mockReturnValue(schemaWith(['kiro', 'kas', 'claude']))
    acpBackendsMock.mockResolvedValue({
      backends: [
        hosted(probeRow('kas'), true),
        { ...hosted(probeRow('claude'), true), remote_sign_in: { supported: true, methods: ['server_key'], reason: '', server_credential: 'ANTHROPIC_API_KEY', server_name: 'Acme Crews' } },
      ],
      hosted: { server_name: 'Acme Crews', kind: 'team', service_account: true, may_sign_in: true },
    })
    wrap()
    const row = (await screen.findByRole('radio', { name: 'Claude Code' })).closest('label') as HTMLElement
    expect(within(row).queryByTestId('agent-hosted-unavailable')).toBeNull()
  })

  it("offers the owner's limited Claude login on an owner-run team Crew", async () => {
    schemaMock.mockReturnValue(schemaWith(['kiro', 'kas', 'claude']))
    acpBackendsMock.mockResolvedValue({
      backends: [
        hosted(probeRow('kas'), true),
        { ...hosted(probeRow('claude'), true), remote_sign_in: { supported: true, methods: ['limited_token'], reason: '', server_credential: 'ANTHROPIC_API_KEY', server_name: 'Acme Crews' } },
      ],
      hosted: { server_name: 'Acme Crews', kind: 'team', service_account: false, may_sign_in: true },
    })
    wrap()
    fireEvent.click(await screen.findByRole('radio', { name: 'Claude Code' }))
    expect(await screen.findByTestId('limited-login-card-claude')).toBeInTheDocument()
    // Kiro Agent's row has no such sign-in, so no card.
    fireEvent.click(screen.getByRole('radio', { name: 'Kiro Agent' }))
    await waitFor(() => expect(screen.queryByTestId('limited-login-card-claude')).toBeNull())
  })

  it('leaves a harness the Crew can sign in as it was', async () => {
    wrap()
    await screen.findByRole('radio', { name: 'Kiro CLI' })
    const row = screen.getByRole('radio', { name: 'Kiro Agent' }).closest('label') as HTMLElement
    expect(within(row).queryByTestId('agent-hosted-unavailable')).toBeNull()
  })
})
