// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { EmbedHandle } from '../src/mount'
import { mountPrivateCrew, privateCrewSource } from '../src/privateCrew'
import { EMBED_PROTOCOL } from '../src/protocol'

const CREW = 'https://ada-7f3k.crews.example.com'
const OPEN = `${CREW}/_kiro/relay/redeem?ticket=pcs_t_abc`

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
})

async function loaded(h: EmbedHandle): Promise<HTMLIFrameElement> {
  await vi.waitFor(() => expect(h.iframe.getAttribute('src')).toBeTruthy())
  return h.iframe
}

function fromChild(h: EmbedHandle, data: unknown, origin = CREW) {
  window.dispatchEvent(new MessageEvent('message', { data, origin, source: h.iframe.contentWindow }))
}

const child = (type: string, payload: Record<string, unknown> = {}) => ({ protocol: EMBED_PROTOCOL, type, payload })

describe('privateCrewSource', () => {
  it("frames the open link as is and trusts only the Crew host's origin", () => {
    expect(privateCrewSource(OPEN)).toEqual({ src: OPEN, origin: CREW })
    expect(privateCrewSource({ url: OPEN })).toEqual({ src: OPEN, origin: CREW })
  })

  it('refuses a missing, malformed, non-http or credentialed link', () => {
    expect(() => privateCrewSource('')).toThrow(TypeError)
    expect(() => privateCrewSource({} as never)).toThrow(TypeError)
    expect(() => privateCrewSource('not a url')).toThrow(TypeError)
    expect(() => privateCrewSource('javascript:alert(1)')).toThrow(TypeError)
    expect(() => privateCrewSource('https://user:pw@crew.example.com/x')).toThrow(TypeError)
  })
})

describe('mountPrivateCrew', () => {
  it('fetches a fresh link per mount and frames it without a token', async () => {
    const openUrl = vi.fn(async () => ({ url: OPEN }))
    handle = mountPrivateCrew(target, { openUrl, title: 'Agent' })
    expect(handle.iframe.getAttribute('src')).toBeNull()
    const iframe = await loaded(handle)
    expect(openUrl).toHaveBeenCalledTimes(1)
    expect(iframe.getAttribute('src')).toBe(OPEN)
    expect(iframe.getAttribute('src')).not.toContain('token=')
    expect(iframe.title).toBe('Agent')
    expect(iframe.getAttribute('sandbox')).not.toContain('allow-top-navigation')
  })

  it('speaks the protocol with the Crew host only', async () => {
    const onEvent = vi.fn()
    handle = mountPrivateCrew(target, { openUrl: OPEN, theme: 'dark', onEvent })
    const iframe = await loaded(handle)
    const post = vi.spyOn(iframe.contentWindow!, 'postMessage')
    fromChild(handle, child('ready'), 'https://org.example.com')
    expect(onEvent).not.toHaveBeenCalled()
    fromChild(handle, child('ready', { component: 'chat', version: '1', capabilities: [] }))
    await expect(handle.ready).resolves.toMatchObject({ component: 'chat' })
    expect(post).toHaveBeenCalledWith({ protocol: EMBED_PROTOCOL, type: 'init', payload: { theme: { mode: 'dark' } } }, CREW)
    const navigated = handle.navigate('sessions')
    expect(post).toHaveBeenLastCalledWith({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'k1', payload: { component: 'sessions' } }, CREW)
    fromChild(handle, child('response', { id: 'k1', ok: true }))
    await expect(navigated).resolves.toBeUndefined()
  })

  it('ignores every message before the link resolves', async () => {
    let resolve: ((url: string) => void) | undefined
    const onEvent = vi.fn()
    handle = mountPrivateCrew(target, { openUrl: () => new Promise<string>(r => { resolve = r }), onEvent })
    await vi.waitFor(() => expect(resolve).toBeDefined())
    fromChild(handle, child('ready'))
    fromChild(handle, child('ready'), '')
    expect(onEvent).not.toHaveBeenCalled()
    resolve!(OPEN)
    await loaded(handle)
    fromChild(handle, child('ready'))
    expect(onEvent).toHaveBeenCalledTimes(1)
  })

  it('reports a failing or malformed link as an error and rejects ready', async () => {
    const onEvent = vi.fn()
    handle = mountPrivateCrew(target, { openUrl: async () => { throw new Error('origin_not_allowed') }, onEvent })
    await expect(handle.ready).rejects.toMatchObject({ code: 'token_failed' })
    expect(onEvent).toHaveBeenCalledWith({ type: 'error', payload: { code: 'token_failed', message: 'origin_not_allowed' } })
    handle.destroy()
    handle = mountPrivateCrew(target, { openUrl: async () => 'javascript:alert(1)' })
    await expect(handle.ready).rejects.toMatchObject({ code: 'token_failed' })
    expect(handle.iframe.getAttribute('src')).toBeNull()
  })
})
