/**
 * Host theme overrides for an embedded frame: a dark/light/system mode and a
 * set of CSS custom properties, both painted over the person's own theme for as
 * long as the frame lives and never saved.
 *
 * Tokens are limited to the theme-pack allowlist (`ALLOWED_CSS_VARS`, the 61
 * variables of website/docs/theming-contract.md) and to values that pass both
 * the protocol's own refusal list and the shared CSS value sanitizer. A request
 * with any refused token is refused whole, so a host never ends up with half a
 * palette it did not ask for.
 *
 * They are written as inline properties on `<html>`, which outrank every theme
 * stylesheet without touching one, and removed one by one on clear.
 */
import { ALLOWED_CSS_VARS } from '../hooks/themeCss'
import { sanitizeCssValue } from '../lib/cssSanitize'
import { setThemeModeOverride, type ThemeModeOverride } from '../hooks/themeModeOverride'

export type EmbedThemeMode = 'light' | 'dark' | 'system'

/** The longest token value the protocol accepts. */
export const THEME_TOKEN_MAX_LEN = 64
/** At most this many tokens in one request: the allowlist's own size bounds it. */
const MAX_TOKENS = ALLOWED_CSS_VARS.size
/** Fragments the protocol refuses outright, before the general sanitizer runs. */
const REFUSED_FRAGMENTS = ['url(', ';', '{', '}', '<', '\\']

export interface TokenCheck {
  /** The accepted tokens, name to trimmed value. Empty when any was refused. */
  accepted: Record<string, string>
  /** The names refused, in the order given. */
  rejected: string[]
}

/** Whether *value* may be written as a theme token. */
export function isAllowedTokenValue(value: unknown): value is string {
  if (typeof value !== 'string') return false
  const trimmed = value.trim()
  if (!trimmed || trimmed.length > THEME_TOKEN_MAX_LEN) return false
  const lower = trimmed.toLowerCase()
  if (REFUSED_FRAGMENTS.some(f => lower.includes(f))) return false
  return sanitizeCssValue(trimmed) === trimmed
}

/** Check a host's `tokens` object against the allowlist and the value rules. */
export function checkThemeTokens(tokens: unknown): TokenCheck {
  if (!tokens || typeof tokens !== 'object' || Array.isArray(tokens)) return { accepted: {}, rejected: ['*'] }
  const entries = Object.entries(tokens as Record<string, unknown>)
  if (entries.length > MAX_TOKENS) return { accepted: {}, rejected: ['*'] }
  const accepted: Record<string, string> = {}
  const rejected: string[] = []
  for (const [name, value] of entries) {
    if (ALLOWED_CSS_VARS.has(name) && isAllowedTokenValue(value)) accepted[name] = value.trim()
    else rejected.push(name)
  }
  return rejected.length ? { accepted: {}, rejected } : { accepted, rejected }
}

export function isEmbedThemeMode(value: unknown): value is EmbedThemeMode {
  return value === 'light' || value === 'dark' || value === 'system'
}

/**
 * The painted overrides of one embedded frame. One instance per frame; `clear`
 * returns the document to the person's own theme.
 */
export class EmbedThemeOverrides {
  private applied = new Set<string>()
  private systemQuery: MediaQueryList | null = null
  private readonly onSystemChange = () => this.paintSystemMode()

  constructor(private readonly root: HTMLElement = document.documentElement) {}

  /** Replace the painted tokens with *tokens* (already checked). */
  setTokens(tokens: Record<string, string>): void {
    for (const name of this.applied) {
      if (!(name in tokens)) this.root.style.removeProperty(name)
    }
    this.applied = new Set(Object.keys(tokens))
    for (const [name, value] of Object.entries(tokens)) this.root.style.setProperty(name, value)
  }

  /** Paint *mode* over the stored one; `system` follows the OS while it holds. */
  setMode(mode: EmbedThemeMode): void {
    this.stopFollowingSystem()
    if (mode !== 'system') {
      setThemeModeOverride(mode)
      return
    }
    if (typeof window.matchMedia !== 'function') {
      setThemeModeOverride(null)
      return
    }
    this.systemQuery = window.matchMedia('(prefers-color-scheme: dark)')
    this.systemQuery.addEventListener?.('change', this.onSystemChange)
    this.paintSystemMode()
  }

  clear(): void {
    this.setTokens({})
    this.stopFollowingSystem()
    setThemeModeOverride(null)
  }

  /** The token names currently painted. */
  appliedTokens(): string[] {
    return [...this.applied]
  }

  private paintSystemMode(): void {
    const mode: ThemeModeOverride = this.systemQuery?.matches ? 'dark' : 'light'
    setThemeModeOverride(mode)
  }

  private stopFollowingSystem(): void {
    this.systemQuery?.removeEventListener?.('change', this.onSystemChange)
    this.systemQuery = null
  }
}
