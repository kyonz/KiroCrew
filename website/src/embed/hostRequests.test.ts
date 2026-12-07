import { describe, expect, it, vi } from 'vitest'
import { handleHostRequest, PREFILL_MAX_CHARS, type HostRequestDeps } from './hostRequests'

function deps(over: Partial<HostRequestDeps> = {}): HostRequestDeps {
  return {
    allowedComponents: [],
    allowThemeOverrides: true,
    currentComponent: () => 'chat',
    navigate: vi.fn(),
    setMode: vi.fn(),
    setTokens: vi.fn(),
    prefill: vi.fn(),
    setLocale: vi.fn(() => true),
    onInit: vi.fn(),
    ...over,
  }
}

describe('handleHostRequest', () => {
  it('navigates to an allowed component', () => {
    const d = deps()
    expect(handleHostRequest('navigate', { component: 'projects' }, d)).toEqual({ ok: true })
    expect(d.navigate).toHaveBeenCalledWith('/embed/projects')
    expect(handleHostRequest('navigate', { component: 'chat', slug: 'chat-3' }, d)).toEqual({ ok: true })
    expect(d.navigate).toHaveBeenLastCalledWith('/embed/chat/chat-3?sid=chat-3')
  })

  it('refuses unknown, disallowed and malformed navigation', () => {
    const d = deps({ allowedComponents: ['chat'] })
    expect(handleHostRequest('navigate', { component: 'admin' }, d)).toEqual({ ok: false, error: 'unknown_component' })
    expect(handleHostRequest('navigate', { component: 'projects' }, d)).toEqual({ ok: false, error: 'component_not_allowed' })
    expect(handleHostRequest('navigate', { component: 'chat', slug: '../x' }, d)).toEqual({ ok: false, error: 'invalid_payload' })
    expect(handleHostRequest('navigate', { component: 'chat', slug: 3 }, d)).toEqual({ ok: false, error: 'invalid_payload' })
    expect(d.navigate).not.toHaveBeenCalled()
  })

  it('applies mode and tokens together, or neither', () => {
    const d = deps()
    expect(handleHostRequest('theme.set', { mode: 'dark', tokens: { '--bg': '#000000' } }, d)).toEqual({ ok: true })
    expect(d.setMode).toHaveBeenCalledWith('dark')
    expect(d.setTokens).toHaveBeenCalledWith({ '--bg': '#000000' })

    const refused = deps()
    expect(handleHostRequest('theme.set', { mode: 'dark', tokens: { '--bg': 'url(x)' } }, refused)).toEqual({ ok: false, error: 'token_rejected' })
    expect(refused.setMode).not.toHaveBeenCalled()
    expect(refused.setTokens).not.toHaveBeenCalled()
    expect(handleHostRequest('theme.set', { mode: 'sepia' }, refused)).toEqual({ ok: false, error: 'invalid_payload' })
  })

  it('refuses tokens when the operator disallows overrides, but still takes a mode', () => {
    const d = deps({ allowThemeOverrides: false })
    expect(handleHostRequest('theme.set', { tokens: { '--bg': '#000' } }, d)).toEqual({ ok: false, error: 'theme_overrides_disabled' })
    expect(handleHostRequest('theme.set', { mode: 'light' }, d)).toEqual({ ok: true })
    expect(d.setMode).toHaveBeenCalledWith('light')
  })

  it('prefills the composer only on the chat component', () => {
    const d = deps()
    expect(handleHostRequest('composer.prefill', { text: 'hello' }, d)).toEqual({ ok: true })
    expect(d.prefill).toHaveBeenCalledWith('hello')
    expect(handleHostRequest('composer.prefill', { text: 'x'.repeat(PREFILL_MAX_CHARS + 1) }, d)).toEqual({ ok: false, error: 'invalid_payload' })
    const elsewhere = deps({ currentComponent: () => 'projects' })
    expect(handleHostRequest('composer.prefill', { text: 'hello' }, elsewhere)).toEqual({ ok: false, error: 'no_composer' })
  })

  it('init records the handshake and applies theme and locale', () => {
    const d = deps()
    expect(handleHostRequest('init', { theme: 'dark', locale: 'de' }, d)).toEqual({ ok: true })
    expect(d.onInit).toHaveBeenCalled()
    expect(d.setMode).toHaveBeenCalledWith('dark')
    expect(d.setLocale).toHaveBeenCalledWith('de')
    const unsupported = deps({ setLocale: () => false })
    expect(handleHostRequest('init', { locale: 'tlh' }, unsupported)).toEqual({ ok: false, error: 'unsupported_locale' })
    expect(unsupported.onInit).toHaveBeenCalled()
  })
})
