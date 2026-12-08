/**
 * A Crew a Private Shared Crews server hosts is reached only through the relay, so
 * a harness whose sign-in cannot finish from a browser on another machine is shown
 * as "Not available on this hosted Crew", with the reason and no Use button
 * (`remote_sign_in` on its `GET /api/acp-backends` row, `kiro_crew.hosted_sign_in`).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, within } from '@testing-library/react'

import type { AcpBackendProbe } from '../api/client'
import { acpProbeBlocksUse, acpProbeState, hostedUnavailableLine } from '../api/acpBackend'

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

  it('leaves a harness the Crew can sign in as it was', async () => {
    wrap()
    await screen.findByRole('radio', { name: 'Kiro CLI' })
    const row = screen.getByRole('radio', { name: 'Kiro Agent' }).closest('label') as HTMLElement
    expect(within(row).queryByTestId('agent-hosted-unavailable')).toBeNull()
  })
})
