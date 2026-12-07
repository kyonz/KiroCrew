// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ELEMENT_NAME, defineKiroCrewEmbedElement, fetchToken } from '../src/element'
import { EMBED_PROTOCOL, parseChildEnvelope } from '../src/protocol'

const BASE = 'https://crew.example.com'

defineKiroCrewEmbedElement()

afterEach(() => {
  document.body.innerHTML = ''
})

function iframeOf(el: Element): HTMLIFrameElement {
  return el.querySelector('iframe')!
}

describe('<kiro-crew-embed>', () => {
  it('is defined once, idempotently', () => {
    expect(customElements.get(ELEMENT_NAME)).toBeTruthy()
    expect(() => defineKiroCrewEmbedElement()).not.toThrow()
  })

  it('mounts a frame from its attributes and re-dispatches events', async () => {
    const el = document.createElement(ELEMENT_NAME)
    el.setAttribute('base-url', BASE)
    el.setAttribute('component', 'chat')
    el.setAttribute('slug', 'chat-1')
    el.setAttribute('token', 'tok')
    el.setAttribute('chrome', '0')
    document.body.appendChild(el)
    await vi.waitFor(() => expect(iframeOf(el).getAttribute('src')).toBe(`${BASE}/embed/chat/chat-1?sid=chat-1&token=tok&chrome=0`))
    const seen = vi.fn()
    el.addEventListener('kirocrew:turn.state', e => seen((e as CustomEvent).detail))
    window.dispatchEvent(new MessageEvent('message', {
      data: { protocol: EMBED_PROTOCOL, type: 'turn.state', payload: { slug: 'chat-1', running: true } },
      origin: BASE,
      source: iframeOf(el).contentWindow,
    }))
    expect(seen).toHaveBeenCalledWith({ slug: 'chat-1', running: true })
  })

  it('navigates instead of remounting when component changes', async () => {
    const el = document.createElement(ELEMENT_NAME)
    el.setAttribute('base-url', BASE)
    el.setAttribute('component', 'chat')
    el.setAttribute('token', 'tok')
    document.body.appendChild(el)
    const iframe = iframeOf(el)
    await vi.waitFor(() => expect(iframe.getAttribute('src')).toBeTruthy())
    const post = vi.spyOn(iframe.contentWindow!, 'postMessage')
    window.dispatchEvent(new MessageEvent('message', { data: { protocol: EMBED_PROTOCOL, type: 'ready', payload: {} }, origin: BASE, source: iframe.contentWindow }))
    el.setAttribute('component', 'projects')
    expect(iframeOf(el)).toBe(iframe)
    const nav = post.mock.calls.map(c => c[0] as { type: string; payload: unknown }).find(m => m.type === 'navigate')
    expect(nav?.payload).toEqual({ component: 'projects' })
  })

  it('tears the frame down when removed', async () => {
    const el = document.createElement(ELEMENT_NAME)
    el.setAttribute('base-url', BASE)
    el.setAttribute('component', 'sessions')
    el.setAttribute('token', 'tok')
    document.body.appendChild(el)
    expect(iframeOf(el)).toBeTruthy()
    el.remove()
    expect(el.querySelector('iframe')).toBeNull()
  })

  it('stays empty without a base-url or token source', () => {
    const el = document.createElement(ELEMENT_NAME)
    el.setAttribute('component', 'chat')
    document.body.appendChild(el)
    expect(el.querySelector('iframe')).toBeNull()
  })
})

describe('fetchToken', () => {
  it('POSTs the component to the host backend and reads {token}', async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ token: 'minted' }), { status: 200 }))
    await expect(fetchToken('/api/crew-token', { component: 'chat' }, fetchImpl as unknown as typeof fetch)).resolves.toBe('minted')
    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit]
    expect(new URL(url).pathname).toBe('/api/crew-token')
    expect(init).toMatchObject({ method: 'POST', credentials: 'same-origin', body: JSON.stringify({ component: 'chat' }) })
  })

  it('rejects a failed or empty answer', async () => {
    const failing = vi.fn(async () => new Response('', { status: 403 }))
    await expect(fetchToken('/t', { component: 'chat' }, failing as unknown as typeof fetch)).rejects.toThrow('403')
    const empty = vi.fn(async () => new Response('{}', { status: 200 }))
    await expect(fetchToken('/t', { component: 'chat' }, empty as unknown as typeof fetch)).rejects.toThrow('no token')
  })
})

describe('parseChildEnvelope', () => {
  it('accepts only exact envelopes', () => {
    expect(parseChildEnvelope({ protocol: EMBED_PROTOCOL, type: 'ready' })).toEqual({ protocol: EMBED_PROTOCOL, type: 'ready', payload: {} })
    expect(parseChildEnvelope({ protocol: 'other', type: 'ready' })).toBeNull()
    expect(parseChildEnvelope({ protocol: EMBED_PROTOCOL, type: 'navigate' })).toBeNull()
    expect(parseChildEnvelope({ protocol: EMBED_PROTOCOL, type: 'ready', payload: [] })).toBeNull()
    expect(parseChildEnvelope('ready')).toBeNull()
  })
})
