// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EmbedRequestError, frameUrl, mount, resolveBase, type EmbedHandle } from '../src/mount'
import { EMBED_PROTOCOL } from '../src/protocol'

const BASE = 'https://crew.example.com'

let handle: EmbedHandle | null = null
let target: HTMLDivElement

beforeEach(() => {
  target = document.createElement('div')
  document.body.appendChild(target)
})
afterEach(() => {
  handle?.destroy()
  handle = null
  target.remove()
  vi.useRealTimers()
})

/** Wait for the token to resolve and the iframe to get its src. */
async function loaded(h: EmbedHandle): Promise<HTMLIFrameElement> {
  await vi.waitFor(() => expect(h.iframe.getAttribute('src')).toBeTruthy())
  return h.iframe
}

function fromChild(h: EmbedHandle, data: unknown, init: { origin?: string; source?: Window | null } = {}) {
  window.dispatchEvent(new MessageEvent('message', {
    data,
    origin: init.origin ?? BASE,
    source: init.source === undefined ? h.iframe.contentWindow : init.source,
  }))
}

const child = (type: string, payload: Record<string, unknown> = {}) => ({ protocol: EMBED_PROTOCOL, type, payload })

describe('mount', () => {
  it('builds the frame URL from the component, slug, token and options', () => {
    expect(frameUrl(`${BASE}/crew`, { component: 'chat', slug: 'chat-1', chrome: false, theme: 'dark' }, 't.k'))
      .toBe(`${BASE}/crew/embed/chat/chat-1?sid=chat-1&token=t.k&chrome=0&theme=dark`)
    expect(frameUrl(BASE, { component: 'projects' }, 't')).toBe(`${BASE}/embed/projects?token=t`)
  })

  it('refuses a non-http baseUrl and an unknown component', () => {
    expect(() => resolveBase('javascript:alert(1)')).toThrow(TypeError)
    expect(() => mount(target, { baseUrl: BASE, component: 'admin' as never, token: 't' })).toThrow(TypeError)
  })

  it('creates a titled iframe without top navigation, and resolves an async token first', async () => {
    const token = vi.fn(async () => 'minted')
    handle = mount(target, { baseUrl: BASE, component: 'sessions', token, title: 'Agent' })
    expect(handle.iframe.getAttribute('src')).toBeNull()
    const iframe = await loaded(handle)
    expect(token).toHaveBeenCalledTimes(1)
    expect(iframe.getAttribute('src')).toBe(`${BASE}/embed/sessions?token=minted`)
    expect(iframe.title).toBe('Agent')
    expect(iframe.getAttribute('allow')).toBe('clipboard-write')
    expect(iframe.getAttribute('sandbox')).not.toContain('allow-top-navigation')
    expect(target.contains(iframe)).toBe(true)
  })

  it('reports a failing token source as an error and rejects ready', async () => {
    const onEvent = vi.fn()
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: async () => { throw new Error('nope') }, onEvent })
    await expect(handle.ready).rejects.toMatchObject({ code: 'token_failed' })
    expect(onEvent).toHaveBeenCalledWith({ type: 'error', payload: { code: 'token_failed', message: 'nope' } })
  })

  it('handshakes: answers ready with init, then flushes queued requests to the exact origin', async () => {
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't', theme: { mode: 'dark', tokens: { '--accent': '#0a7' } }, locale: 'de' })
    const iframe = await loaded(handle)
    const post = vi.spyOn(iframe.contentWindow!, 'postMessage')
    const navigated = handle.navigate('projects')
    expect(post).not.toHaveBeenCalled()
    fromChild(handle, child('ready', { component: 'chat', version: '1.2.3', capabilities: ['navigate'] }))
    await expect(handle.ready).resolves.toEqual({ component: 'chat', version: '1.2.3', capabilities: ['navigate'] })
    expect(post.mock.calls[0]).toEqual([
      { protocol: EMBED_PROTOCOL, type: 'init', payload: { theme: { mode: 'dark', tokens: { '--accent': '#0a7' } }, locale: 'de' } },
      BASE,
    ])
    expect(post.mock.calls[1]).toEqual([{ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'k1', payload: { component: 'projects' } }, BASE])
    fromChild(handle, child('response', { id: 'k1', ok: true }))
    await expect(navigated).resolves.toBeUndefined()
    for (const call of post.mock.calls) expect(call[1]).toBe(BASE)
  })

  it('round-trips setTheme and surfaces a refusal code', async () => {
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't' })
    const iframe = await loaded(handle)
    const post = vi.spyOn(iframe.contentWindow!, 'postMessage')
    fromChild(handle, child('ready'))
    const themed = handle.setTheme({ tokens: { '--bg': 'url(x)' } })
    const sent = post.mock.calls.find(c => (c[0] as { type: string }).type === 'theme.set')![0] as { id: string }
    fromChild(handle, child('response', { id: sent.id, ok: false, error: 'token_rejected' }))
    await expect(themed).rejects.toEqual(new EmbedRequestError('token_rejected'))
  })

  it('ignores messages from another origin or another window', async () => {
    const onEvent = vi.fn()
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't', onEvent })
    await loaded(handle)
    fromChild(handle, child('ready'), { origin: 'https://evil.example' })
    fromChild(handle, child('ready'), { source: window })
    fromChild(handle, { type: 'ready' })
    fromChild(handle, child('bogus'))
    expect(onEvent).not.toHaveBeenCalled()
    fromChild(handle, child('ready'))
    expect(onEvent).toHaveBeenCalledTimes(1)
  })

  it('sizes the iframe from resize events when autoResize is on', async () => {
    handle = mount(target, { baseUrl: BASE, component: 'projects', token: 't', autoResize: true })
    await loaded(handle)
    fromChild(handle, child('resize', { height: 512.2 }))
    expect(handle.iframe.style.height).toBe('513px')
    fromChild(handle, child('resize', { height: Number.POSITIVE_INFINITY }))
    fromChild(handle, child('resize', { height: '9999' }))
    expect(handle.iframe.style.height).toBe('513px')
  })

  it('delivers events to typed and wildcard listeners until unsubscribed', async () => {
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't' })
    await loaded(handle)
    const typed = vi.fn()
    const all = vi.fn()
    const off = handle.on('session.changed', typed)
    handle.on('*', all)
    fromChild(handle, child('session.changed', { slug: 'chat-2', title: 'Plan' }))
    expect(typed).toHaveBeenCalledWith({ type: 'session.changed', payload: { slug: 'chat-2', title: 'Plan' } })
    off()
    fromChild(handle, child('session.changed', { slug: 'chat-3', title: '' }))
    expect(typed).toHaveBeenCalledTimes(1)
    expect(all).toHaveBeenCalledTimes(2)
  })

  it('times a request out', async () => {
    vi.useFakeTimers()
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't', requestTimeoutMs: 50 })
    const pending = handle.prefill('hi')
    const assertion = expect(pending).rejects.toMatchObject({ code: 'timeout' })
    await vi.advanceTimersByTimeAsync(60)
    await assertion
  })

  it('destroy removes the frame, the listener and every pending request', async () => {
    handle = mount(target, { baseUrl: BASE, component: 'chat', token: 't' })
    const iframe = await loaded(handle)
    const onEvent = vi.fn()
    handle.on('*', onEvent)
    const pending = handle.prefill('hi')
    const removed = vi.spyOn(window, 'removeEventListener')
    handle.destroy()
    await expect(pending).rejects.toMatchObject({ code: 'destroyed' })
    await expect(handle.ready).rejects.toMatchObject({ code: 'destroyed' })
    expect(removed).toHaveBeenCalledWith('message', expect.any(Function))
    expect(target.contains(iframe)).toBe(false)
    await expect(handle.navigate('chat')).rejects.toMatchObject({ code: 'destroyed' })
    handle = null
  })
})
