/**
 * Settings > Embedding: the config writes, origin validation, the host key
 * shown once, revoke, and the "Try it" snippet. The API is mocked; the gateway
 * owns validation, the panel only mirrors it.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { EmbeddingConfig, EmbedHost } from '../api/client/embedding'

const BASE: EmbeddingConfig = {
  enabled: true,
  allowed_origins: ['https://console.example.com'],
  components: [],
  token_ttl_seconds: 3600,
  allow_theme_overrides: true,
}
const HOST_ROW: EmbedHost = {
  id: 'h1', name: 'Ops console', origins: ['https://console.example.com'], key_prefix: 'kce_h1_ab', created_at: 1_700_000_000, last_used_at: null,
}

const m = vi.hoisted(() => ({
  viewerOwnerOk: vi.fn(),
  embeddingConfig: vi.fn(),
  updateEmbeddingConfig: vi.fn(),
  embedHosts: vi.fn(),
  createEmbedHost: vi.fn(),
  revokeEmbedHost: vi.fn(),
  mintEmbedToken: vi.fn(),
  confirm: vi.fn(),
  copy: vi.fn(),
}))
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return {
    ...mod,
    api: {
      ...mod.api,
      viewerOwnerOk: m.viewerOwnerOk,
      embeddingConfig: m.embeddingConfig,
      updateEmbeddingConfig: m.updateEmbeddingConfig,
      embedHosts: m.embedHosts,
      createEmbedHost: m.createEmbedHost,
      revokeEmbedHost: m.revokeEmbedHost,
      mintEmbedToken: m.mintEmbedToken,
    },
  }
})
vi.mock('../lib/appConfirm', () => ({ askAppConfirm: m.confirm }))
vi.mock('../utils/clipboard', () => ({ copyToClipboard: m.copy }))

import { EmbeddingPanel } from '../pages/settings/EmbeddingPanel'

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><EmbeddingPanel /></QueryClientProvider>)
}

beforeEach(() => {
  for (const fn of Object.values(m)) fn.mockReset()
  m.viewerOwnerOk.mockResolvedValue(true)
  m.embeddingConfig.mockResolvedValue(BASE)
  m.updateEmbeddingConfig.mockImplementation(async (patch: Partial<EmbeddingConfig>) => ({ ...BASE, ...patch }))
  m.embedHosts.mockResolvedValue([HOST_ROW])
  m.copy.mockResolvedValue(true)
  // Each test that drives one of these sets its own answer; the default keeps a
  // stray call from answering with an earlier test's value.
  m.confirm.mockResolvedValue(false)
  m.createEmbedHost.mockRejectedValue(new Error('createEmbedHost: not set by this test'))
  m.revokeEmbedHost.mockRejectedValue(new Error('revokeEmbedHost: not set by this test'))
  m.mintEmbedToken.mockRejectedValue(new Error('mintEmbedToken: not set by this test'))
})

describe('EmbeddingPanel', () => {
  it('holds the panel for a teammate', async () => {
    m.viewerOwnerOk.mockResolvedValue(false)
    renderPanel()
    expect(await screen.findByTestId('embedding-owner-only')).toBeTruthy()
    expect(m.embeddingConfig).not.toHaveBeenCalled()
  })

  it('writes the master switch', async () => {
    renderPanel()
    await screen.findByTestId('embedding-panel')
    fireEvent.click(screen.getByRole('switch', { name: 'Allow embedding' }))
    await waitFor(() => expect(m.updateEmbeddingConfig).toHaveBeenCalledWith({ enabled: false }))
  })

  it('refuses an invalid origin before saving', async () => {
    renderPanel()
    await screen.findByTestId('embedding-panel')
    const box = screen.getByDisplayValue('https://console.example.com')
    fireEvent.change(box, { target: { value: 'https://console.example.com\nhttp://evil.example' } })
    expect(await screen.findByTestId('embedding-origins-problem')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Save origins' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(box, { target: { value: 'https://console.example.com\nhttps://two.example.com/' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save origins' }))
    await waitFor(() => expect(m.updateEmbeddingConfig).toHaveBeenCalledWith({
      allowed_origins: ['https://console.example.com', 'https://two.example.com'],
    }))
  })

  it('writes the components allowlist', async () => {
    renderPanel()
    await screen.findByTestId('embedding-panel')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Projects' }))
    await waitFor(() => expect(m.updateEmbeddingConfig).toHaveBeenCalledWith({ components: ['projects'] }))
  })

  it('shows a created host key once, then forgets it', async () => {
    m.createEmbedHost.mockResolvedValue({ host: { ...HOST_ROW, id: 'h2', name: 'Portal' }, key: 'kce_h2_secretvalue' })
    renderPanel()
    await screen.findAllByTestId('embedding-host-row')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Portal' } })
    fireEvent.change(screen.getByLabelText('Origins this key may mint for'), { target: { value: 'https://console.example.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Add host key/ }))
    await waitFor(() => expect(m.createEmbedHost).toHaveBeenCalledWith({ name: 'Portal', origins: ['https://console.example.com'] }))
    expect((await screen.findByTestId('embedding-new-key-value')).textContent).toBe('kce_h2_secretvalue')
    fireEvent.click(screen.getByRole('button', { name: /Copy key/ }))
    await waitFor(() => expect(m.copy).toHaveBeenCalledWith('kce_h2_secretvalue'))
    fireEvent.click(screen.getByRole('button', { name: "I've stored it" }))
    expect(screen.queryByTestId('embedding-new-key')).toBeNull()
  })

  it('will not create a key for an origin the config does not allow', async () => {
    renderPanel()
    await screen.findAllByTestId('embedding-host-row')
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Portal' } })
    fireEvent.change(screen.getByLabelText('Origins this key may mint for'), { target: { value: 'https://other.example.com' } })
    expect(await screen.findByTestId('embedding-host-origins-problem')).toBeTruthy()
    expect((screen.getByRole('button', { name: /Add host key/ }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('revokes a host after confirmation', async () => {
    m.confirm.mockResolvedValue(true)
    m.revokeEmbedHost.mockResolvedValue(undefined)
    renderPanel()
    const row = (await screen.findAllByTestId('embedding-host-row'))[0]
    fireEvent.click(within(row).getByRole('button', { name: 'Revoke Ops console' }))
    await waitFor(() => expect(m.revokeEmbedHost).toHaveBeenCalledWith('h1'))
  })

  it('mints a token and builds a snippet for the chosen origin', async () => {
    m.mintEmbedToken.mockResolvedValue({ token: 'tok.abc', expires_at: 1_700_003_600, embed_url: 'x' })
    renderPanel()
    await screen.findByTestId('embedding-panel')
    fireEvent.click(screen.getByRole('button', { name: /Mint token and snippet/ }))
    await waitFor(() => expect(m.mintEmbedToken).toHaveBeenCalledWith({ origin: 'https://console.example.com' }))
    const snippet = await screen.findByTestId('embedding-try-snippet')
    expect(snippet.textContent).toContain('/embed-sdk/kirocrew-embed.js')
    expect(snippet.textContent).toContain('token="tok.abc"')
    expect(snippet.textContent).toContain('component="chat"')
  })

  it('says why Try it is unavailable while embedding is off', async () => {
    m.embeddingConfig.mockResolvedValue({ ...BASE, enabled: false })
    renderPanel()
    expect(await screen.findByTestId('embedding-try-blocked')).toBeTruthy()
  })
})
