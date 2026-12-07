/**
 * The dashboard and the host SDK each carry the wire constants, so neither
 * imports the other's tree at runtime. This holds the two copies equal.
 */
import { describe, expect, it } from 'vitest'
import * as sdk from '../../../packages/kirocrew-embed/src/protocol'
import { CHILD_MESSAGE_TYPES, EMBED_PROTOCOL, HOST_MESSAGE_TYPES } from './protocol'
import { EMBED_CATALOG, EMBED_COMPONENT_IDS, embedPath } from './catalog'

describe('embed protocol parity', () => {
  it('speaks the same protocol and message types', () => {
    expect(sdk.EMBED_PROTOCOL).toBe(EMBED_PROTOCOL)
    expect([...sdk.HOST_MESSAGE_TYPES]).toEqual([...HOST_MESSAGE_TYPES])
    expect([...sdk.CHILD_MESSAGE_TYPES]).toEqual([...CHILD_MESSAGE_TYPES])
  })

  it('names the same components at the same paths', () => {
    expect([...sdk.EMBED_COMPONENT_IDS]).toEqual([...EMBED_COMPONENT_IDS])
    expect(EMBED_CATALOG.map(e => e.id)).toEqual([...EMBED_COMPONENT_IDS])
    for (const id of EMBED_COMPONENT_IDS) expect(sdk.componentPath(id)).toBe(embedPath(id))
    expect(sdk.componentPath('chat', 'chat-1')).toBe(embedPath('chat', 'chat-1').split('?')[0])
  })
})
