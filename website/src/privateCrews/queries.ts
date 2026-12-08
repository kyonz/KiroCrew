/**
 * The portal's React Query reads, keyed under `pcs` so nothing collides with
 * the dashboard's own keys the shared providers seed.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { PortalApiError, portalApi } from './api'
import type { Me } from './types'

export const QK = {
  info: ['pcs', 'info'] as const,
  me: ['pcs', 'me'] as const,
  crews: ['pcs', 'crews'] as const,
  shares: (crewId: string) => ['pcs', 'shares', crewId] as const,
  credentials: (crewId: string) => ['pcs', 'credentials', crewId] as const,
  profiles: ['pcs', 'profiles'] as const,
  runAs: ['pcs', 'run-as'] as const,
  kiroKey: ['pcs', 'kiro-key'] as const,
  tokens: ['pcs', 'tokens'] as const,
  members: ['pcs', 'members'] as const,
  runners: ['pcs', 'runners'] as const,
  audit: (actor = '', action = '') => ['pcs', 'audit', actor, action] as const,
  settings: ['pcs', 'settings'] as const,
  section: (id: string) => ['pcs', 'settings', id] as const,
  accounts: ['pcs', 'accounts'] as const,
  setup: ['pcs', 'setup'] as const,
}

export function useServerInfo() {
  return useQuery({ queryKey: QK.info, queryFn: portalApi.info, staleTime: 60_000 })
}

/** Who is signed in: the member, or null when nobody is (a 401). */
export function useMe(enabled = true) {
  return useQuery<Me | null>({
    queryKey: QK.me,
    enabled,
    queryFn: async () => {
      try {
        return await portalApi.me()
      } catch (err) {
        if (err instanceof PortalApiError && err.status === 401) return null
        throw err
      }
    },
    staleTime: 60_000,
  })
}

/** A 401 from any call ends the session on screen too: back to sign-in. */
export function useSignOutOnUnauthorized(): void {
  const client = useQueryClient()
  useEffect(() => portalApi.onUnauthorized(() => client.setQueryData(QK.me, null)), [client])
}

/** The message a caught error carries for an `ErrorNotice`. */
export function errorText(err: unknown, fallback: string): string {
  if (err instanceof PortalApiError) return err.message && err.message !== err.code ? err.message : fallback
  return fallback
}
