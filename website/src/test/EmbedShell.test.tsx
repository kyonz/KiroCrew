/**
 * The `/embed/*` frame: the catalogue routes, the token scope, `?chrome=0`, and
 * the host channel's handshake. The IntelliJ / desktop embed (no token) must
 * keep its tab strip and every route.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import type { RootState } from '../store'
import type { EmbedContext } from '../api/client/embedding'
import { EMBED_PROTOCOL } from '../embed/protocol'

const embedContext = vi.fn<() => Promise<EmbedContext>>()
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, embedContext: () => embedContext() } }
})
vi.mock('../pages/ChatPage', () => ({
  default: ({ embedMode }: { embedMode: string }) => <div data-testid={`chat-page-${embedMode}`} />,
}))
vi.mock('../pages/EmbedSettingsPage', () => ({ default: () => <div data-testid="embed-settings-page" /> }))
vi.mock('../components/EmbedTabStrip', () => ({ default: () => <div data-testid="embed-tab-strip" /> }))
vi.mock('../selectionActions/SelectionActionLayer', () => ({ default: () => null }))
vi.mock('../pages/corePopoutPages', () => ({
  corePopoutPage: (route: string) => ({ route }),
  CorePopoutPage: ({ entry }: { entry: { route: string } }) => <div data-testid={`core-page-${entry.route.slice(1)}`} />,
}))

import EmbedShell from '../embed/EmbedShell'

const HOST = 'https://console.example.com'
const NOT_EMBEDDED: EmbedContext = { embedded: false, origin: null, components: [], expires_at: null, allow_theme_overrides: false, protocol: '' }
const embedded = (over: Partial<EmbedContext> = {}): EmbedContext => ({
  embedded: true, origin: HOST, components: [], expires_at: null, allow_theme_overrides: true, protocol: EMBED_PROTOCOL, ...over,
})

function renderAt(url: string) {
  const store = createTestStore({
    dashboard: { slots: [{ key: 'chat-1', title: 'First', running: false }], unreadSlots: [] },
    chat: { activeSlot: 'chat-1' },
  } as unknown as Partial<RootState>)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[url]}><EmbedShell /></MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

let parent: { postMessage: ReturnType<typeof vi.fn> }
beforeEach(() => {
  embedContext.mockReset()
  parent = { postMessage: vi.fn() }
  vi.spyOn(window, 'parent', 'get').mockReturnValue(parent as unknown as Window)
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('EmbedShell without an embed token', () => {
  it('keeps the tab strip and serves the chat routes', async () => {
    embedContext.mockResolvedValue(NOT_EMBEDDED)
    renderAt('/embed/sessions')
    expect(await screen.findByTestId('chat-page-sessions')).toBeTruthy()
    expect(screen.getByTestId('embed-tab-strip')).toBeTruthy()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })

  it('treats a failed context read as not embedded', async () => {
    embedContext.mockRejectedValue(new Error('offline'))
    renderAt('/embed/settings')
    expect(await screen.findByTestId('embed-settings-page')).toBeTruthy()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })

  it('serves the new projects and channels components without the strip', async () => {
    embedContext.mockResolvedValue(NOT_EMBEDDED)
    renderAt('/embed/projects')
    expect(await screen.findByTestId('core-page-projects')).toBeTruthy()
    expect(screen.queryByTestId('embed-tab-strip')).toBeNull()
  })
})

describe('EmbedShell with an embed token', () => {
  it('announces ready to the token origin only', async () => {
    embedContext.mockResolvedValue(embedded())
    renderAt('/embed/channels')
    expect(await screen.findByTestId('core-page-channels')).toBeTruthy()
    await waitFor(() => expect(parent.postMessage).toHaveBeenCalledWith(
      expect.objectContaining({ protocol: EMBED_PROTOCOL, type: 'ready', payload: expect.objectContaining({ component: 'channels' }) }),
      HOST,
    ))
    for (const call of parent.postMessage.mock.calls) expect(call[1]).toBe(HOST)
  })

  it('refuses a component the token does not name, and tells the host', async () => {
    embedContext.mockResolvedValue(embedded({ components: ['chat'] }))
    renderAt('/embed/projects')
    expect(await screen.findByTestId('embed-component-refused')).toBeTruthy()
    expect(screen.queryByTestId('core-page-projects')).toBeNull()
    await waitFor(() => expect(parent.postMessage).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'error', payload: expect.objectContaining({ code: 'component_not_allowed' }) }),
      HOST,
    ))
  })

  it('hides the tab strip under chrome=0', async () => {
    embedContext.mockResolvedValue(embedded())
    renderAt('/embed/chat/chat-1?chrome=0')
    expect(await screen.findByTestId('chat-page-chat')).toBeTruthy()
    expect(screen.queryByTestId('embed-tab-strip')).toBeNull()
  })

  it('opens no channel for a context with a wildcard origin', async () => {
    embedContext.mockResolvedValue(embedded({ origin: '*' }))
    renderAt('/embed/sessions')
    expect(await screen.findByTestId('chat-page-sessions')).toBeTruthy()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })
})
