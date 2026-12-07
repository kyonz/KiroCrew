/**
 * Embedding: the frame's own context read, the catalogue, the owner's
 * `dashboard.embedding` section, host keys, and the owner's token mint.
 *
 * Spec: docs/system-specs/modules/embedding.md.
 */
import type { ClientTransport } from './transport'

/** `GET /api/embed/context`: what the current request's token says about this frame. */
export interface EmbedContext {
  embedded: boolean
  origin: string | null
  components: string[]
  expires_at: number | null
  allow_theme_overrides: boolean
  protocol: string
  /** Who the host minted the token for, carried through untouched. */
  principal?: { subject: string; display_name?: string; email?: string } | null
}

/** `GET /api/embed/catalog`. */
export interface EmbedCatalogResponse {
  enabled: boolean
  protocol: string
  components: { id: string; path: string; enabled: boolean }[]
}

/** The `dashboard.embedding` config section. */
export interface EmbeddingConfig {
  enabled: boolean
  allowed_origins: string[]
  components: string[]
  token_ttl_seconds: number
  allow_theme_overrides: boolean
}

/** One registered host (never its secret). */
export interface EmbedHost {
  id: string
  name: string
  origins: string[]
  key_prefix: string
  created_at: number | string | null
  last_used_at: number | string | null
}

/** `POST /api/embed/hosts`: the record and its key, shown this once. */
export interface CreatedEmbedHost {
  host: EmbedHost
  key: string
}

export interface MintEmbedTokenBody {
  origin: string
  components?: string[]
  ttl_seconds?: number
  session?: string
}

export interface MintedEmbedToken {
  token: string
  expires_at: number
  embed_url: string
}

/** The config object out of `{config}` (the white-label shape) or a bare section. */
function configOf(body: unknown): EmbeddingConfig {
  const raw = (body && typeof body === 'object' && 'config' in body ? (body as { config: unknown }).config : body) as Partial<EmbeddingConfig> | null
  return {
    enabled: raw?.enabled === true,
    allowed_origins: Array.isArray(raw?.allowed_origins) ? raw.allowed_origins.filter((o): o is string => typeof o === 'string') : [],
    components: Array.isArray(raw?.components) ? raw.components.filter((c): c is string => typeof c === 'string') : [],
    token_ttl_seconds: typeof raw?.token_ttl_seconds === 'number' ? raw.token_ttl_seconds : 3600,
    allow_theme_overrides: raw?.allow_theme_overrides !== false,
  }
}

function hostOf(raw: Record<string, unknown>): EmbedHost {
  return {
    id: String(raw.id ?? ''),
    name: String(raw.name ?? ''),
    origins: Array.isArray(raw.origins) ? raw.origins.filter((o): o is string => typeof o === 'string') : [],
    key_prefix: String(raw.key_prefix ?? ''),
    created_at: (raw.created_at as number | string | null | undefined) ?? null,
    last_used_at: (raw.last_used_at as number | string | null | undefined) ?? null,
  }
}

export function createEmbeddingEndpoints({ get, post, put, del, j }: ClientTransport) {
  const embedding = {
    /** A gateway that predates embedding answers 404: that frame is not embedded. */
    embedContext: async (): Promise<EmbedContext> => {
      const r = await get('/api/embed/context')
      if (r.status === 404) return { embedded: false, origin: null, components: [], expires_at: null, allow_theme_overrides: false, protocol: '' }
      return await j(r) as EmbedContext
    },
    embedCatalog: async (): Promise<EmbedCatalogResponse> => await j(await get('/api/embed/catalog')) as EmbedCatalogResponse,
    embeddingConfig: async (): Promise<EmbeddingConfig> => configOf(await j(await get('/api/embedding'))),
    updateEmbeddingConfig: async (patch: Partial<EmbeddingConfig>): Promise<EmbeddingConfig> => configOf(await j(await put('/api/embedding', patch))),
    embedHosts: async (): Promise<EmbedHost[]> => {
      const body = await j(await get('/api/embed/hosts')) as { hosts?: Record<string, unknown>[] } | Record<string, unknown>[]
      const rows = Array.isArray(body) ? body : body.hosts ?? []
      return rows.map(hostOf)
    },
    createEmbedHost: async (body: { name: string; origins: string[] }): Promise<CreatedEmbedHost> => {
      const raw = await j(await post('/api/embed/hosts', body)) as Record<string, unknown>
      const host = raw.host && typeof raw.host === 'object' ? raw.host as Record<string, unknown> : raw
      return { host: hostOf(host), key: String(raw.key ?? '') }
    },
    revokeEmbedHost: async (id: string): Promise<void> => {
      await j(await del(`/api/embed/hosts/${encodeURIComponent(id)}`))
    },
    mintEmbedToken: async (body: MintEmbedTokenBody): Promise<MintedEmbedToken> => await j(await post('/api/embed/tokens', body)) as MintedEmbedToken,
  }
  return { embedding }
}
