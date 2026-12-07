/**
 * `<kiro-crew-embed>`: the declarative form of `mount()`.
 *
 * ```html
 * <kiro-crew-embed base-url="https://crew.example.com" component="chat"
 *   token-url="/api/kiro-crew-token" chrome="0" theme="dark" auto-resize></kiro-crew-embed>
 * ```
 *
 * `token-url` is YOUR backend's endpoint: the element POSTs `{component, slug}`
 * to it (same-origin credentials) and expects `{"token": "…"}` back, which your
 * backend mints with its host key. `token` takes a literal token instead.
 * Changing `component` or `slug` navigates the frame; changing `theme`
 * re-themes it. Every dashboard event is re-dispatched on the element as a
 * `kirocrew:<type>` CustomEvent (`kirocrew:session.changed`, …).
 */
import { mount, type EmbedHandle, type ThemeInput, type ThemeMode } from './mount'
import { isEmbedComponent } from './protocol'

export const ELEMENT_NAME = 'kiro-crew-embed'
const OBSERVED = ['base-url', 'component', 'slug', 'token', 'token-url', 'chrome', 'theme', 'brand-color', 'locale', 'auto-resize'] as const

/** Fetch a token from the host's own backend. */
export async function fetchToken(tokenUrl: string, body: { component: string; slug?: string }, fetchImpl: typeof fetch = fetch): Promise<string> {
  const url = new URL(tokenUrl, window.location.href)
  const res = await fetchImpl(url.toString(), {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error(`kirocrew-embed: token-url answered ${res.status}`)
  const data = await res.json() as { token?: unknown }
  if (typeof data?.token !== 'string' || !data.token) throw new Error('kirocrew-embed: token-url returned no token')
  return data.token
}

function themeAttr(value: string | null): ThemeMode | undefined {
  return value === 'light' || value === 'dark' || value === 'system' ? value : undefined
}

/** The `theme` and `brand-color` attributes as one theme: a bare mode without a brand colour. */
function elementTheme(el: Element): ThemeInput | undefined {
  const mode = themeAttr(el.getAttribute('theme'))
  const brand = el.getAttribute('brand-color') || ''
  if (!brand) return mode
  return mode ? { mode, brand } : { brand }
}

/** Define `<kiro-crew-embed>` once. Safe to call repeatedly and where custom elements are absent. */
export function defineKiroCrewEmbedElement(name: string = ELEMENT_NAME): void {
  if (typeof window === 'undefined' || !window.customElements || window.customElements.get(name)) return

  class KiroCrewEmbedElement extends HTMLElement {
    static get observedAttributes() { return OBSERVED }
    private handle: EmbedHandle | null = null
    private mounted = { component: '', slug: '' }

    /** The live handle, for imperative calls (`el.embed?.prefill('…')`). */
    get embed(): EmbedHandle | null { return this.handle }

    connectedCallback() { this.remount() }
    disconnectedCallback() { this.teardown() }

    attributeChangedCallback(attr: string, oldValue: string | null, value: string | null) {
      if (!this.handle || oldValue === value) return
      if (attr === 'component' || attr === 'slug') {
        const component = this.getAttribute('component')
        const slug = this.getAttribute('slug') ?? ''
        if (!isEmbedComponent(component)) return
        if (component === this.mounted.component && slug === this.mounted.slug) return
        this.mounted = { component, slug }
        this.handle.navigate(component, slug || undefined).catch(error => this.dispatchError(error))
        return
      }
      if (attr === 'theme' || attr === 'brand-color') {
        const theme = elementTheme(this)
        if (theme) this.handle.setTheme(theme).catch(error => this.dispatchError(error))
        return
      }
      // Anything else changes how the frame was built: build it again.
      this.remount()
    }

    private remount() {
      this.teardown()
      if (!this.isConnected) return
      const baseUrl = this.getAttribute('base-url')
      const component = this.getAttribute('component')
      const tokenUrl = this.getAttribute('token-url')
      const literal = this.getAttribute('token')
      if (!baseUrl || !isEmbedComponent(component) || (!tokenUrl && !literal)) return
      const slug = this.getAttribute('slug') || undefined
      this.mounted = { component, slug: slug ?? '' }
      try {
        this.handle = mount(this, {
          baseUrl,
          component,
          slug,
          token: tokenUrl ? () => fetchToken(tokenUrl, slug ? { component, slug } : { component }) : literal!,
          chrome: this.getAttribute('chrome') !== '0',
          theme: elementTheme(this),
          locale: this.getAttribute('locale') || undefined,
          autoResize: this.hasAttribute('auto-resize'),
          title: this.getAttribute('title') || undefined,
          onEvent: event => this.dispatchEvent(new CustomEvent(`kirocrew:${event.type}`, { detail: event.payload })),
        })
      } catch (error) {
        this.dispatchError(error)
      }
    }

    private teardown() {
      this.handle?.destroy()
      this.handle = null
    }

    private dispatchError(error: unknown) {
      const code = (error as { code?: unknown })?.code
      this.dispatchEvent(new CustomEvent('kirocrew:error', {
        detail: { code: typeof code === 'string' ? code : 'error', message: error instanceof Error ? error.message : String(error) },
      }))
    }
  }

  window.customElements.define(name, KiroCrewEmbedElement)
}
