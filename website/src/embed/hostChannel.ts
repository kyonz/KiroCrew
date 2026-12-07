/**
 * The frame's end of the `kirocrew-embed/1` channel to its host console.
 *
 * Trust is exact in both directions:
 *   - outbound messages go to `window.parent` with `targetOrigin` set to the
 *     origin the token was minted for, never `'*'`, so a host page navigated
 *     away to another site receives nothing;
 *   - inbound messages count only when `event.source` is `window.parent` AND
 *     `event.origin` is that same origin AND the envelope parses.
 *
 * The channel knows nothing about React or the dashboard: `EmbedHostBridge`
 * wires its requests to the router, the store and the theme.
 */
import { EMBED_PROTOCOL, parseHostEnvelope, type ChildMessageType, type EmbedEnvelope, type HostMessageType } from './protocol'

/** What a request handler answers: success, or a stable error code. */
export type RequestResult = { ok: true } | { ok: false; error: string }

export type HostRequestHandler = (
  type: HostMessageType,
  payload: Record<string, unknown>,
) => RequestResult | Promise<RequestResult>

/** The windows the channel talks between, injectable for tests. */
export interface ChannelWindows {
  self: Pick<Window, 'addEventListener' | 'removeEventListener'>
  parent: Pick<Window, 'postMessage'> | null
}

export class HostChannel {
  private handler: HostRequestHandler | null = null
  private disposed = false
  private readonly onMessage = (event: MessageEvent) => { void this.receive(event) }

  constructor(
    readonly origin: string,
    private readonly windows: ChannelWindows = { self: window, parent: window.parent !== window ? window.parent : null },
  ) {
    windows.self.addEventListener('message', this.onMessage as EventListener)
  }

  /** Route host requests to *handler*. One handler; a later call replaces it. */
  setHandler(handler: HostRequestHandler | null): void {
    this.handler = handler
  }

  /** Post one event to the host. A no-op once disposed or when unframed. */
  post(type: Exclude<ChildMessageType, 'response'>, payload: Record<string, unknown> = {}): void {
    this.send({ protocol: EMBED_PROTOCOL, type, payload })
  }

  dispose(): void {
    if (this.disposed) return
    this.disposed = true
    this.handler = null
    this.windows.self.removeEventListener('message', this.onMessage as EventListener)
  }

  private send(envelope: EmbedEnvelope): void {
    if (this.disposed || !this.windows.parent) return
    try {
      this.windows.parent.postMessage(envelope, this.origin)
    } catch {
      // A parent that has navigated or closed: nothing is listening.
    }
  }

  private async receive(event: MessageEvent): Promise<void> {
    if (this.disposed || !this.windows.parent) return
    if (event.source !== this.windows.parent || event.origin !== this.origin) return
    const envelope = parseHostEnvelope(event.data)
    if (!envelope) return
    let result: RequestResult
    try {
      result = this.handler
        ? await this.handler(envelope.type, envelope.payload ?? {})
        : { ok: false, error: 'not_ready' }
    } catch {
      result = { ok: false, error: 'internal' }
    }
    if (envelope.id === undefined) return
    this.send({
      protocol: EMBED_PROTOCOL,
      type: 'response',
      payload: result.ok
        ? { id: envelope.id, ok: true }
        : { id: envelope.id, ok: false, error: result.error },
    })
  }
}
