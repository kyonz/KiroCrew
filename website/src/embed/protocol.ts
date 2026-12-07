/**
 * The `kirocrew-embed/1` postMessage protocol, as the embedded dashboard (the
 * child frame) speaks it. The host half is `packages/kirocrew-embed`; the two
 * copies of the wire constants are held equal by `embedProtocolParity.test.ts`.
 *
 * Every message is one envelope:
 * `{ protocol: 'kirocrew-embed/1', type, id?, payload? }`. An envelope that does
 * not match exactly is dropped without an answer: it is either not ours or not
 * trustworthy, and answering it would tell a probing page what we accept.
 *
 * Spec: docs/system-specs/modules/embedding.md, "Frontend and SDK".
 */

export const EMBED_PROTOCOL = 'kirocrew-embed/1'

/** Messages the host may send. Anything else is ignored. */
export const HOST_MESSAGE_TYPES = ['init', 'theme.set', 'navigate', 'composer.prefill'] as const
export type HostMessageType = (typeof HOST_MESSAGE_TYPES)[number]

/** Messages this frame sends. */
export const CHILD_MESSAGE_TYPES = [
  'ready', 'resize', 'navigated', 'session.changed', 'turn.state', 'error', 'token.expiring', 'response',
] as const
export type ChildMessageType = (typeof CHILD_MESSAGE_TYPES)[number]

/** What a request id may look like: short, printable, no separators that matter. */
const REQUEST_ID_RE = /^[A-Za-z0-9_.:-]{1,64}$/

export interface EmbedEnvelope<T extends string = string> {
  protocol: typeof EMBED_PROTOCOL
  type: T
  id?: string
  payload?: Record<string, unknown>
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const proto = Object.getPrototypeOf(value)
  return proto === Object.prototype || proto === null
}

/**
 * Narrow untrusted `event.data` to a host envelope, or `null`.
 *
 * Exact on every field: the protocol string, a known type, an id that is a
 * short token when present, and a payload that is a plain object when present.
 */
export function parseHostEnvelope(data: unknown): EmbedEnvelope<HostMessageType> | null {
  if (!isPlainObject(data)) return null
  if (data.protocol !== EMBED_PROTOCOL) return null
  const type = data.type
  if (typeof type !== 'string' || !(HOST_MESSAGE_TYPES as readonly string[]).includes(type)) return null
  const id = data.id
  if (id !== undefined && (typeof id !== 'string' || !REQUEST_ID_RE.test(id))) return null
  const payload = data.payload
  if (payload !== undefined && !isPlainObject(payload)) return null
  return {
    protocol: EMBED_PROTOCOL,
    type: type as HostMessageType,
    ...(id !== undefined ? { id } : {}),
    ...(payload !== undefined ? { payload } : {}),
  }
}

/**
 * Whether *origin* is a serialized origin we may post to: `https://host[:port]`,
 * or `http://` on a loopback name, with nothing after the authority. The
 * gateway applies the same rule to `allowed_origins`; repeating it here means a
 * malformed context can never turn into a wildcard or a path-bearing target.
 */
export function isPostableOrigin(origin: unknown): origin is string {
  if (typeof origin !== 'string' || !origin || origin.includes('*') || origin === 'null') return false
  let url: URL
  try { url = new URL(origin) } catch { return false }
  if (url.origin !== origin) return false
  if (url.protocol === 'https:') return true
  return url.protocol === 'http:' && (url.hostname === 'localhost' || url.hostname === '127.0.0.1')
}

/** Error codes this frame answers a request with. Stable: hosts branch on them. */
export const EMBED_ERROR_CODES = {
  unknownComponent: 'unknown_component',
  componentNotAllowed: 'component_not_allowed',
  invalidPayload: 'invalid_payload',
  themeOverridesDisabled: 'theme_overrides_disabled',
  tokenRejected: 'token_rejected',
  noComposer: 'no_composer',
  unsupportedLocale: 'unsupported_locale',
} as const
