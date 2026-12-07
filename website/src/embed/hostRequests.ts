/**
 * What each host request does, as a pure function over the frame's seams, so
 * every refusal is testable without a router, a store or a DOM theme.
 */
import { EMBED_ERROR_CODES as E, type HostMessageType } from './protocol'
import { EMBED_SLUG_RE, embedComponentAllowed, embedPath, isEmbedComponentId, type EmbedComponentId } from './catalog'
import { checkThemeTokens, isEmbedThemeMode, type EmbedThemeMode } from './themeOverrides'
import type { RequestResult } from './hostChannel'

/** The longest text `composer.prefill` accepts. */
export const PREFILL_MAX_CHARS = 20_000
/** The longest locale tag `init` accepts. */
const LOCALE_MAX_CHARS = 35

export interface HostRequestDeps {
  /** The token's components; empty means all. */
  allowedComponents: readonly string[]
  allowThemeOverrides: boolean
  /** The component on screen now, if it is a catalogue one. */
  currentComponent: () => EmbedComponentId | null
  navigate: (path: string) => void
  setMode: (mode: EmbedThemeMode) => void
  setTokens: (tokens: Record<string, string>) => void
  prefill: (text: string) => void
  /** Switch the UI language without saving it; false when the tag names no shipped language. */
  setLocale: (tag: string) => boolean
  /** Called once the host's `init` arrives, whatever it carried. */
  onInit: () => void
}

const ok: RequestResult = { ok: true }
const fail = (error: string): RequestResult => ({ ok: false, error })

/** Apply a `{mode?, tokens?}` theme request. Refused whole on any bad part. */
function applyTheme(theme: unknown, deps: HostRequestDeps): RequestResult {
  if (typeof theme === 'string') theme = { mode: theme }
  if (!theme || typeof theme !== 'object' || Array.isArray(theme)) return fail(E.invalidPayload)
  const { mode, tokens } = theme as { mode?: unknown; tokens?: unknown }
  if (mode !== undefined && !isEmbedThemeMode(mode)) return fail(E.invalidPayload)
  let accepted: Record<string, string> | null = null
  if (tokens !== undefined) {
    if (!deps.allowThemeOverrides) return fail(E.themeOverridesDisabled)
    const check = checkThemeTokens(tokens)
    if (check.rejected.length) return fail(E.tokenRejected)
    accepted = check.accepted
  }
  if (mode !== undefined) deps.setMode(mode)
  if (accepted) deps.setTokens(accepted)
  return ok
}

export function handleHostRequest(type: HostMessageType, payload: Record<string, unknown>, deps: HostRequestDeps): RequestResult {
  switch (type) {
    case 'init': {
      deps.onInit()
      if (payload.theme !== undefined) {
        const themed = applyTheme(payload.theme, deps)
        if (!themed.ok) return themed
      }
      if (payload.locale !== undefined) {
        if (typeof payload.locale !== 'string' || payload.locale.length > LOCALE_MAX_CHARS) return fail(E.invalidPayload)
        if (!deps.setLocale(payload.locale)) return fail(E.unsupportedLocale)
      }
      return ok
    }
    case 'theme.set':
      return applyTheme(payload, deps)
    case 'navigate': {
      const { component, slug } = payload
      if (!isEmbedComponentId(component)) return fail(E.unknownComponent)
      if (!embedComponentAllowed(component, deps.allowedComponents)) return fail(E.componentNotAllowed)
      if (slug !== undefined && (component !== 'chat' || typeof slug !== 'string' || !EMBED_SLUG_RE.test(slug))) return fail(E.invalidPayload)
      deps.navigate(embedPath(component, slug as string | undefined))
      return ok
    }
    case 'composer.prefill': {
      const { text } = payload
      if (typeof text !== 'string' || text.length > PREFILL_MAX_CHARS) return fail(E.invalidPayload)
      if (deps.currentComponent() !== 'chat') return fail(E.noComposer)
      deps.prefill(text)
      return ok
    }
  }
}
