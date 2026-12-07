/**
 * The `kirocrew-embed/1` wire constants, host side. The dashboard's copy is
 * `website/src/embed/protocol.ts` + `catalog.ts`; a website test holds the two
 * equal, so change both together.
 */

export const EMBED_PROTOCOL = 'kirocrew-embed/1'

/** The components a Kiro Crew dashboard can be asked to show. */
export const EMBED_COMPONENT_IDS = ['chat', 'sessions', 'settings', 'projects', 'channels'] as const
export type EmbedComponent = (typeof EMBED_COMPONENT_IDS)[number]

/** Messages the embedded dashboard sends. */
export const CHILD_MESSAGE_TYPES = [
  'ready', 'resize', 'navigated', 'session.changed', 'turn.state', 'error', 'token.expiring', 'response',
] as const
export type ChildMessageType = (typeof CHILD_MESSAGE_TYPES)[number]

/** Messages the host may send. */
export const HOST_MESSAGE_TYPES = ['init', 'theme.set', 'navigate', 'composer.prefill'] as const
export type HostMessageType = (typeof HOST_MESSAGE_TYPES)[number]

export interface Envelope {
  protocol: typeof EMBED_PROTOCOL
  type: string
  id?: string
  payload?: Record<string, unknown>
}

export interface ChildEnvelope extends Envelope {
  type: ChildMessageType
  payload: Record<string, unknown>
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const proto = Object.getPrototypeOf(value)
  return proto === Object.prototype || proto === null
}

/** Narrow untrusted `event.data` to a dashboard envelope, or `null`. */
export function parseChildEnvelope(data: unknown): ChildEnvelope | null {
  if (!isPlainObject(data) || data.protocol !== EMBED_PROTOCOL) return null
  const type = data.type
  if (typeof type !== 'string' || !(CHILD_MESSAGE_TYPES as readonly string[]).includes(type)) return null
  const payload = data.payload === undefined ? {} : data.payload
  if (!isPlainObject(payload)) return null
  return { protocol: EMBED_PROTOCOL, type: type as ChildMessageType, payload }
}

export function isEmbedComponent(value: unknown): value is EmbedComponent {
  return typeof value === 'string' && (EMBED_COMPONENT_IDS as readonly string[]).includes(value)
}

/** The iframe path for *component*, with *slug* for chat. */
export function componentPath(component: EmbedComponent, slug?: string): string {
  if (component === 'chat' && slug) return `/embed/chat/${encodeURIComponent(slug)}`
  return `/embed/${component}`
}
