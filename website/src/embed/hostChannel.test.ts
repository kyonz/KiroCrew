import { afterEach, describe, expect, it, vi } from 'vitest'
import { HostChannel } from './hostChannel'
import { EMBED_PROTOCOL } from './protocol'

const HOST = 'https://console.example.com'

function setup() {
  const parent = { postMessage: vi.fn() }
  const channel = new HostChannel(HOST, { self: window, parent: parent as unknown as Window })
  return { parent, channel }
}

/** Dispatch a message and wait for the channel's (async) handler to answer or drop it. */
async function deliver(data: unknown, init: { origin?: string; source?: unknown } = {}) {
  const event = new MessageEvent('message', { data, origin: init.origin ?? HOST })
  Object.defineProperty(event, 'source', { value: init.source ?? null })
  window.dispatchEvent(event)
  await Promise.resolve()
  await Promise.resolve()
}

let active: HostChannel | null = null
afterEach(() => {
  active?.dispose()
  active = null
})

describe('HostChannel', () => {
  it('posts events to the parent with the exact origin, never a wildcard', () => {
    const { parent, channel } = setup()
    active = channel
    channel.post('resize', { height: 400 })
    expect(parent.postMessage).toHaveBeenCalledWith({ protocol: EMBED_PROTOCOL, type: 'resize', payload: { height: 400 } }, HOST)
  })

  it('answers a request from the parent at the token origin', async () => {
    const { parent, channel } = setup()
    active = channel
    const handler = vi.fn(() => ({ ok: true as const }))
    channel.setHandler(handler)
    await deliver({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'n1', payload: { component: 'chat' } }, { source: parent })
    expect(handler).toHaveBeenCalledWith('navigate', { component: 'chat' })
    expect(parent.postMessage).toHaveBeenCalledWith({ protocol: EMBED_PROTOCOL, type: 'response', payload: { id: 'n1', ok: true } }, HOST)
  })

  it('answers a refusal with its code', async () => {
    const { parent, channel } = setup()
    active = channel
    channel.setHandler(() => ({ ok: false, error: 'component_not_allowed' }))
    await deliver({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'n2', payload: {} }, { source: parent })
    expect(parent.postMessage).toHaveBeenCalledWith({ protocol: EMBED_PROTOCOL, type: 'response', payload: { id: 'n2', ok: false, error: 'component_not_allowed' } }, HOST)
  })

  it('ignores a message from another origin', async () => {
    const { parent, channel } = setup()
    active = channel
    const handler = vi.fn(() => ({ ok: true as const }))
    channel.setHandler(handler)
    await deliver({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'x', payload: {} }, { source: parent, origin: 'https://evil.example' })
    expect(handler).not.toHaveBeenCalled()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })

  it('ignores a message from another window at the right origin', async () => {
    const { channel } = setup()
    active = channel
    const handler = vi.fn(() => ({ ok: true as const }))
    channel.setHandler(handler)
    await deliver({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'x', payload: {} }, { source: { postMessage: vi.fn() } })
    expect(handler).not.toHaveBeenCalled()
  })

  it('ignores a malformed envelope from the parent', async () => {
    const { parent, channel } = setup()
    active = channel
    const handler = vi.fn(() => ({ ok: true as const }))
    channel.setHandler(handler)
    await deliver({ type: 'navigate', id: 'x' }, { source: parent })
    expect(handler).not.toHaveBeenCalled()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })

  it('stops listening and posting once disposed', async () => {
    const { parent, channel } = setup()
    const handler = vi.fn(() => ({ ok: true as const }))
    channel.setHandler(handler)
    channel.dispose()
    channel.post('resize', { height: 1 })
    await deliver({ protocol: EMBED_PROTOCOL, type: 'init', id: 'i' }, { source: parent })
    expect(handler).not.toHaveBeenCalled()
    expect(parent.postMessage).not.toHaveBeenCalled()
  })

  it('is inert when the frame has no parent', () => {
    const channel = new HostChannel(HOST, { self: window, parent: null })
    active = channel
    expect(() => channel.post('resize', { height: 1 })).not.toThrow()
  })
})
