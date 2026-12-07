/**
 * `mount()`: frame one Kiro Crew dashboard component in a host page and talk
 * to it over the `kirocrew-embed/1` protocol.
 *
 * Trust is exact in both directions. The SDK posts only to the dashboard's own
 * origin (`new URL(baseUrl).origin`), never `'*'`, and it accepts a message only
 * when `event.source` is its own iframe's window AND `event.origin` is that
 * origin AND the envelope parses. Everything else is ignored.
 *
 * `mount()` and `mountPrivateCrew()` (./privateCrew) share `mountFrame()`; they
 * differ only in how the frame's address and trusted origin are found.
 */
import {
  EMBED_PROTOCOL, componentPath, isEmbedComponent, parseChildEnvelope,
  type ChildMessageType, type EmbedComponent, type HostMessageType,
} from './protocol'
import { brandTokens } from './brand'

export type ThemeMode = 'light' | 'dark' | 'system'
/**
 * A mode, or a mode plus CSS tokens from the dashboard's theme allowlist
 * (`{'--accent': '#0a7'}`) and/or a `brand` colour (`#rrggbb`) the accent tokens
 * are derived from. Explicit `tokens` win over the derived ones. With a `system`
 * mode the brand tokens follow the browser's scheme when the theme is sent.
 */
export type ThemeInput = ThemeMode | { mode?: ThemeMode; tokens?: Record<string, string>; brand?: string }
export type TokenSource = string | (() => Promise<string>)

export interface MountOptions {
  /** The Kiro Crew gateway, e.g. `https://crew.example.com`. */
  baseUrl: string
  component: EmbedComponent
  /** A chat session to open (`component: 'chat'` only). */
  slug?: string
  /** An embed token, or a function that fetches one from your backend. */
  token: TokenSource
  /** `false` hides the session tab strip. Default `true`. */
  chrome?: boolean
  theme?: ThemeInput
  /** A UI language tag the dashboard ships (`de`, `ja`, …). */
  locale?: string
  /** Size the iframe to the height the dashboard reports. */
  autoResize?: boolean
  /** The iframe's accessible title. */
  title?: string
  /** How long a request waits for its answer. Default 10 000 ms. */
  requestTimeoutMs?: number
  onEvent?: (event: EmbedEvent) => void
}

export interface EmbedEvent {
  type: Exclude<ChildMessageType, 'response'>
  payload: Record<string, unknown>
}

export type EmbedListener = (event: EmbedEvent) => void

export interface ReadyInfo {
  component: string | null
  version: string
  capabilities: string[]
}

export interface EmbedHandle {
  readonly iframe: HTMLIFrameElement
  /** Resolves once the dashboard has announced itself and been initialized. */
  readonly ready: Promise<ReadyInfo>
  navigate(component: EmbedComponent, slug?: string): Promise<void>
  setTheme(theme: ThemeInput): Promise<void>
  /** Put text in the chat composer. It is never sent for the person. */
  prefill(text: string): Promise<void>
  /** Listen to one event type, or `'*'` for all. Returns the unsubscribe. */
  on(type: EmbedEvent['type'] | '*', listener: EmbedListener): () => void
  destroy(): void
}

/** A request the dashboard refused, timed out, or that `destroy()` cut short. */
export class EmbedRequestError extends Error {
  constructor(readonly code: string, message?: string) {
    super(message ?? code)
    this.name = 'EmbedRequestError'
  }
}

export const DEFAULT_REQUEST_TIMEOUT_MS = 10_000
/** No legitimate dashboard reports a taller frame. */
const MAX_REPORTED_HEIGHT = 100_000
const IFRAME_SANDBOX = 'allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads'

interface Pending {
  resolve: () => void
  reject: (error: Error) => void
  timer: ReturnType<typeof setTimeout>
}

/** The gateway's origin and the base its paths hang off, or a thrown error. */
export function resolveBase(baseUrl: string): { origin: string; base: string } {
  let url: URL
  try { url = new URL(baseUrl) } catch { throw new TypeError(`kirocrew-embed: baseUrl is not a URL: ${baseUrl}`) }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') throw new TypeError('kirocrew-embed: baseUrl must be http(s)')
  return { origin: url.origin, base: url.origin + url.pathname.replace(/\/+$/, '') }
}

function resolveTarget(target: HTMLElement | string): HTMLElement {
  if (typeof target !== 'string') return target
  const el = document.querySelector<HTMLElement>(target)
  if (!el) throw new TypeError(`kirocrew-embed: no element matches ${target}`)
  return el
}

/** The `src` for the frame: the component path, the token, and the load-time options. */
export function frameUrl(base: string, opts: Pick<MountOptions, 'component' | 'slug' | 'chrome' | 'theme'>, token: string): string {
  const url = new URL(base + componentPath(opts.component, opts.slug))
  if (opts.component === 'chat' && opts.slug) url.searchParams.set('sid', opts.slug)
  url.searchParams.set('token', token)
  if (opts.chrome === false) url.searchParams.set('chrome', '0')
  const mode = typeof opts.theme === 'string' ? opts.theme : opts.theme?.mode
  if (mode === 'light' || mode === 'dark') url.searchParams.set('theme', mode)
  return url.toString()
}

export function mount(target: HTMLElement | string, options: MountOptions): EmbedHandle {
  if (!isEmbedComponent(options.component)) throw new TypeError(`kirocrew-embed: unknown component ${String(options.component)}`)
  const { origin, base } = resolveBase(options.baseUrl)
  return mountFrame(target, options, async () => {
    const token = typeof options.token === 'function' ? await options.token() : options.token
    if (typeof token !== 'string' || !token) throw new Error('kirocrew-embed: the token source returned no token')
    return { src: frameUrl(base, options, token), origin }
  })
}

/** What every mount shares: everything in `MountOptions` but how the frame is addressed. */
export type FrameOptions = Pick<MountOptions, 'title' | 'theme' | 'locale' | 'autoResize' | 'requestTimeoutMs' | 'onEvent'>

/** The frame's address and the one origin its messages may come from. */
export interface FrameSource { src: string; origin: string }

/**
 * Frame the address `load()` resolves and speak the protocol with it. Until
 * `load()` resolves there is no trusted origin, so every message is ignored; a
 * rejection is reported as `token_failed`, like a failing token source.
 */
export function mountFrame(target: HTMLElement | string, options: FrameOptions, load: () => Promise<FrameSource>): EmbedHandle {
  const host = resolveTarget(target)
  let origin = ''
  const timeoutMs = options.requestTimeoutMs ?? DEFAULT_REQUEST_TIMEOUT_MS

  const iframe = document.createElement('iframe')
  iframe.title = options.title ?? 'Kiro Crew'
  iframe.setAttribute('allow', 'clipboard-write')
  iframe.setAttribute('sandbox', IFRAME_SANDBOX)
  iframe.setAttribute('referrerpolicy', 'strict-origin-when-cross-origin')
  iframe.style.border = '0'
  iframe.style.width = '100%'
  iframe.style.display = 'block'
  if (!options.autoResize) iframe.style.height = '100%'
  host.appendChild(iframe)

  const listeners = new Map<string, Set<EmbedListener>>()
  const pending = new Map<string, Pending>()
  let queue: { type: HostMessageType; payload: Record<string, unknown>; pending: Pending; id: string }[] = []
  let isReady = false
  let destroyed = false
  let seq = 0
  let theme = options.theme

  let resolveReady!: (info: ReadyInfo) => void
  let rejectReady!: (error: Error) => void
  const ready = new Promise<ReadyInfo>((resolve, reject) => { resolveReady = resolve; rejectReady = reject })
  // A host that never awaits `ready` must not see an unhandled rejection.
  ready.catch(() => {})

  const emit = (event: EmbedEvent) => {
    options.onEvent?.(event)
    for (const key of [event.type, '*']) {
      for (const listener of listeners.get(key) ?? []) {
        try { listener(event) } catch { /* a host listener's failure is the host's */ }
      }
    }
  }

  const post = (type: HostMessageType, payload: Record<string, unknown>, id?: string) => {
    if (destroyed || !origin || !iframe.contentWindow) return
    iframe.contentWindow.postMessage({ protocol: EMBED_PROTOCOL, type, ...(id ? { id } : {}), payload }, origin)
  }

  const request = (type: HostMessageType, payload: Record<string, unknown>): Promise<void> => {
    if (destroyed) return Promise.reject(new EmbedRequestError('destroyed'))
    const id = `k${++seq}`
    return new Promise<void>((resolve, reject) => {
      const entry: Pending = {
        resolve,
        reject,
        timer: setTimeout(() => {
          pending.delete(id)
          queue = queue.filter(q => q.id !== id)
          reject(new EmbedRequestError('timeout'))
        }, timeoutMs),
      }
      pending.set(id, entry)
      if (isReady) post(type, payload, id)
      else queue.push({ type, payload, pending: entry, id })
    })
  }

  const themePayload = (input: ThemeInput): Record<string, unknown> => {
    if (typeof input === 'string') return { mode: input }
    const { brand, tokens, ...rest } = input
    const derived = brand ? brandTokens(brand, input.mode) : null
    const merged = derived || tokens ? { ...(derived ?? {}), ...(tokens ?? {}) } : undefined
    return merged ? { ...rest, tokens: merged } : { ...rest }
  }

  const onMessage = (event: MessageEvent) => {
    if (destroyed) return
    if (!origin || event.source !== iframe.contentWindow || event.origin !== origin) return
    const envelope = parseChildEnvelope(event.data)
    if (!envelope) return
    const { type, payload } = envelope
    if (type === 'response') {
      const id = typeof payload.id === 'string' ? payload.id : ''
      const entry = pending.get(id)
      if (!entry) return
      pending.delete(id)
      clearTimeout(entry.timer)
      if (payload.ok === true) entry.resolve()
      else entry.reject(new EmbedRequestError(typeof payload.error === 'string' ? payload.error : 'refused'))
      return
    }
    if (type === 'ready') {
      // Also after an in-frame reload: the frame starts over, so it is initialized again.
      isReady = true
      post('init', {
        ...(theme !== undefined ? { theme: themePayload(theme) } : {}),
        ...(options.locale ? { locale: options.locale } : {}),
      })
      const flush = queue
      queue = []
      for (const q of flush) post(q.type, q.payload, q.id)
      resolveReady({
        component: typeof payload.component === 'string' ? payload.component : null,
        version: typeof payload.version === 'string' ? payload.version : '',
        capabilities: Array.isArray(payload.capabilities) ? payload.capabilities.filter((c): c is string => typeof c === 'string') : [],
      })
    }
    if (type === 'resize' && options.autoResize) {
      const height = payload.height
      if (typeof height === 'number' && Number.isFinite(height) && height >= 0 && height <= MAX_REPORTED_HEIGHT) {
        iframe.style.height = `${Math.ceil(height)}px`
      }
    }
    emit({ type, payload })
  }
  window.addEventListener('message', onMessage)

  const fail = (code: string, message: string) => {
    if (destroyed) return
    rejectReady(new EmbedRequestError(code, message))
    emit({ type: 'error', payload: { code, message } })
  }

  void Promise.resolve()
    .then(load)
    .then(source => {
      if (destroyed) return
      origin = source.origin
      iframe.src = source.src
    }, (error: unknown) => fail('token_failed', error instanceof Error ? error.message : String(error)))

  return {
    iframe,
    ready,
    navigate: (component, slug) => {
      if (!isEmbedComponent(component)) return Promise.reject(new EmbedRequestError('unknown_component'))
      return request('navigate', slug ? { component, slug } : { component })
    },
    setTheme: input => {
      theme = input
      return request('theme.set', themePayload(input))
    },
    prefill: text => request('composer.prefill', { text }),
    on: (type, listener) => {
      let set = listeners.get(type)
      if (!set) listeners.set(type, (set = new Set()))
      set.add(listener)
      return () => { set!.delete(listener) }
    },
    destroy: () => {
      if (destroyed) return
      destroyed = true
      window.removeEventListener('message', onMessage)
      for (const entry of pending.values()) {
        clearTimeout(entry.timer)
        entry.reject(new EmbedRequestError('destroyed'))
      }
      pending.clear()
      queue = []
      listeners.clear()
      rejectReady(new EmbedRequestError('destroyed'))
      iframe.remove()
    },
  }
}
