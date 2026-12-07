/**
 * `mountPrivateCrew()`: frame a component of a hosted Crew that a Private
 * Shared Crews server runs for your organization.
 *
 * Your backend, never the browser, asks the server for a one-time link:
 * `POST /api/v1/crews/{id}/open` with a personal access token and
 * `{"embed_origin": "<this console's origin>", "component": "chat"}`. The
 * answer's `url` is the frame's address. The link is spent on first load and
 * signs the viewer in with an embed-scoped session, so no token ever reaches
 * the page. The trusted origin is the link's own origin (the Crew's host), and
 * from there the `kirocrew-embed/1` protocol is the same as `mount()`'s.
 */
import { mountFrame, type EmbedHandle, type FrameOptions } from './mount'

/** The `open` answer, or just its `url`. */
export type OpenResult = string | { url: string }
/** A link from your backend, or a function that fetches a fresh one per mount. */
export type OpenSource = OpenResult | (() => Promise<OpenResult>)

export interface MountPrivateCrewOptions extends FrameOptions {
  /**
   * The one-time link `POST /api/v1/crews/{id}/open` answered with. A link is
   * spent on first load, so pass a function to fetch a fresh one per mount.
   */
  openUrl: OpenSource
}

/** The frame's address and trusted origin from an `open` answer, or a thrown error. */
export function privateCrewSource(result: OpenResult): { src: string; origin: string } {
  const raw = typeof result === 'string' ? result : result?.url
  if (typeof raw !== 'string' || !raw) throw new TypeError('kirocrew-embed: openUrl returned no url')
  let url: URL
  try { url = new URL(raw) } catch { throw new TypeError(`kirocrew-embed: openUrl is not a URL: ${raw}`) }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') throw new TypeError('kirocrew-embed: openUrl must be http(s)')
  if (url.username || url.password) throw new TypeError('kirocrew-embed: openUrl must not carry credentials')
  return { src: url.toString(), origin: url.origin }
}

export function mountPrivateCrew(target: HTMLElement | string, options: MountPrivateCrewOptions): EmbedHandle {
  return mountFrame(target, options, async () => {
    const source = options.openUrl
    return privateCrewSource(typeof source === 'function' ? await source() : source)
  })
}
