// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { brandTokens } from '../src/brand'
import { mount, type EmbedHandle } from '../src/mount'
import { EMBED_PROTOCOL } from '../src/protocol'
import { deriveBrandAccent } from '../../../website/src/whiteLabel/brandAccentCore.js'

const BASE = 'https://crew.example.com'
let handle: EmbedHandle | null = null
afterEach(() => {
  handle?.destroy()
  handle = null
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

function stubScheme(dark: boolean) {
  vi.stubGlobal('matchMedia', (q: string) => ({ matches: dark && q.includes('dark'), media: q }))
}

describe('brandTokens', () => {
  it('derives the accent family with the dashboard formula for an explicit mode', () => {
    expect(brandTokens('#0e7490', 'dark')).toEqual(deriveBrandAccent('#0e7490', 'dark'))
    expect(brandTokens('#0e7490', 'light')).toEqual(deriveBrandAccent('#0e7490', 'light'))
  })

  it('resolves a system mode from the browser scheme', () => {
    stubScheme(true)
    expect(brandTokens('#0e7490')).toEqual(deriveBrandAccent('#0e7490', 'dark'))
    stubScheme(false)
    expect(brandTokens('#0e7490', 'system')).toEqual(deriveBrandAccent('#0e7490', 'light'))
  })

  it('answers null for anything but #rrggbb', () => {
    expect(brandTokens('teal', 'dark')).toBeNull()
    expect(brandTokens('#0e749', 'dark')).toBeNull()
  })
})

describe('mount with a brand colour', () => {
  it('sends the derived accent tokens at init, with explicit tokens winning', async () => {
    const target = document.createElement('div')
    document.body.appendChild(target)
    handle = mount(target, {
      baseUrl: BASE, component: 'chat', token: 't',
      theme: { mode: 'dark', brand: '#0e7490', tokens: { '--ring': '#ffffff' } },
    })
    await vi.waitFor(() => expect(handle!.iframe.getAttribute('src')).toBeTruthy())
    const post = vi.spyOn(handle.iframe.contentWindow!, 'postMessage')
    window.dispatchEvent(new MessageEvent('message', {
      data: { protocol: EMBED_PROTOCOL, type: 'ready', payload: {} }, origin: BASE, source: handle.iframe.contentWindow,
    }))
    await handle.ready
    const init = post.mock.calls[0][0] as { type: string; payload: { theme: { mode: string; tokens: Record<string, string>; brand?: string } } }
    expect(init.type).toBe('init')
    expect(init.payload.theme).toEqual({ mode: 'dark', tokens: { ...deriveBrandAccent('#0e7490', 'dark'), '--ring': '#ffffff' } })
    expect(init.payload.theme.brand).toBeUndefined()
  })
})
