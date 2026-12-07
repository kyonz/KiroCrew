/**
 * Settings > Embedding: the client-side checks that mirror the gateway's
 * validation of `dashboard.embedding`. The gateway re-validates everything;
 * these checks only let the panel say what is wrong before a round trip.
 */
import { isPostableOrigin } from '../../embed/protocol'
import { i18nT } from '../../i18n/t'

/** React Query keys of the panel's reads. */
export const embeddingKeys = {
  config: ['embedding', 'config'] as const,
  hosts: ['embedding', 'hosts'] as const,
}

export const MAX_ALLOWED_ORIGINS = 32
/** The example origin the editors show while empty (a reserved example domain). */
export const ORIGIN_EXAMPLE = 'https://console.example.com'
export const TTL_MIN_SECONDS = 60
export const TTL_MAX_SECONDS = 86_400

export type OriginProblem = { kind: 'invalid'; origin: string } | { kind: 'duplicate'; origin: string } | { kind: 'too_many' }

/** The origins one per line (or comma-separated), trimmed, without blanks or a trailing slash. */
export function parseOriginList(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map(line => line.trim().replace(/\/+$/, ''))
    .filter(Boolean)
}

/** The first problem with *origins*, or null when the gateway should accept them. */
export function originListProblem(origins: readonly string[]): OriginProblem | null {
  if (origins.length > MAX_ALLOWED_ORIGINS) return { kind: 'too_many' }
  const seen = new Set<string>()
  for (const origin of origins) {
    if (!isPostableOrigin(origin)) return { kind: 'invalid', origin }
    if (seen.has(origin)) return { kind: 'duplicate', origin }
    seen.add(origin)
  }
  return null
}

/** What the editors say about *problem*. */
export function originProblemText(problem: OriginProblem): string {
  switch (problem.kind) {
    case 'invalid': return i18nT('pages.settings.embedding.origin_invalid', { origin: problem.origin })
    case 'duplicate': return i18nT('pages.settings.embedding.origin_duplicate', { origin: problem.origin })
    case 'too_many': return i18nT('pages.settings.embedding.origin_too_many', { max: MAX_ALLOWED_ORIGINS })
  }
}

export function ttlInRange(seconds: number): boolean {
  return Number.isInteger(seconds) && seconds >= TTL_MIN_SECONDS && seconds <= TTL_MAX_SECONDS
}

/** Seconds or milliseconds since the epoch, or an ISO string, as a Date-able value. */
export function epochValue(value: number | string | null): number | string | null {
  if (typeof value === 'number' && value < 1e12) return value * 1000
  return value
}
