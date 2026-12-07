/**
 * The embed context of this frame: whether the request's token was minted for
 * an embedding host, for which origin, and which components it may show.
 *
 * Read once per frame from `GET /api/embed/context`. The token's claims cannot
 * change under a running page, so the answer never goes stale; a failed read
 * leaves the frame un-embedded (no host channel opens), which is the closed
 * direction for a channel that would otherwise post to a host.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import type { EmbedContext } from '../api/client/embedding'
import { EMBED_PROTOCOL, isPostableOrigin } from './protocol'

export const embedContextKey = ['embed', 'context'] as const

/** The context with a protocol this frame speaks and an origin it may post to, or `null`. */
export function activeEmbedContext(ctx: EmbedContext | undefined): (EmbedContext & { origin: string }) | null {
  if (!ctx?.embedded) return null
  if (ctx.protocol !== EMBED_PROTOCOL) return null
  if (!isPostableOrigin(ctx.origin)) return null
  return ctx as EmbedContext & { origin: string }
}

export function useEmbedContext(enabled = true) {
  return useQuery({
    queryKey: embedContextKey,
    queryFn: () => api.embedContext(),
    staleTime: Infinity,
    retry: false,
    enabled,
  })
}
