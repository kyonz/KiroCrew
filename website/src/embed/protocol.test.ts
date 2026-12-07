import { describe, expect, it } from 'vitest'
import { EMBED_PROTOCOL, isPostableOrigin, parseHostEnvelope } from './protocol'
import { EMBED_COMPONENT_IDS, embedComponentAllowed, embedComponentForPath, embedPath } from './catalog'

describe('parseHostEnvelope', () => {
  it('accepts an exact envelope', () => {
    expect(parseHostEnvelope({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'r1', payload: { component: 'chat' } }))
      .toEqual({ protocol: EMBED_PROTOCOL, type: 'navigate', id: 'r1', payload: { component: 'chat' } })
    expect(parseHostEnvelope({ protocol: EMBED_PROTOCOL, type: 'init' })).toEqual({ protocol: EMBED_PROTOCOL, type: 'init' })
  })

  it.each([
    ['a string', 'kirocrew-embed/1'],
    ['null', null],
    ['an array', [EMBED_PROTOCOL]],
    ['another protocol', { protocol: 'kirocrew-embed/2', type: 'init' }],
    ['an unknown type', { protocol: EMBED_PROTOCOL, type: 'eval' }],
    ['a child type', { protocol: EMBED_PROTOCOL, type: 'ready' }],
    ['a non-string id', { protocol: EMBED_PROTOCOL, type: 'init', id: 7 }],
    ['an id with spaces', { protocol: EMBED_PROTOCOL, type: 'init', id: 'a b' }],
    ['an overlong id', { protocol: EMBED_PROTOCOL, type: 'init', id: 'x'.repeat(65) }],
    ['an array payload', { protocol: EMBED_PROTOCOL, type: 'init', payload: [] }],
    ['a class-instance payload', { protocol: EMBED_PROTOCOL, type: 'init', payload: new Date(0) }],
  ])('drops %s', (_label, data) => {
    expect(parseHostEnvelope(data)).toBeNull()
  })
})

describe('isPostableOrigin', () => {
  it.each(['https://console.example.com', 'https://console.example.com:8443', 'http://localhost:5173', 'http://127.0.0.1:8080'])('accepts %s', origin => {
    expect(isPostableOrigin(origin)).toBe(true)
  })
  it.each(['*', 'null', '', 'http://console.example.com', 'https://console.example.com/', 'https://console.example.com/path', 'javascript:alert(1)', 'https://*.example.com', 42, null])('refuses %s', origin => {
    expect(isPostableOrigin(origin)).toBe(false)
  })
})

describe('catalog', () => {
  it('maps every component to its route and back', () => {
    for (const id of EMBED_COMPONENT_IDS) {
      expect(embedComponentForPath(embedPath(id).split('?')[0])?.id).toBe(id)
    }
    expect(embedComponentForPath('/embed/chat/chat-7')).toEqual({ id: 'chat', slug: 'chat-7' })
    expect(embedPath('chat', 'chat-7')).toBe('/embed/chat/chat-7?sid=chat-7')
    expect(embedComponentForPath('/settings')).toBeNull()
  })

  it('reads an empty allowlist as every component', () => {
    expect(embedComponentAllowed('projects', [])).toBe(true)
    expect(embedComponentAllowed('projects', ['chat'])).toBe(false)
    expect(embedComponentAllowed('chat', ['chat'])).toBe(true)
  })
})
