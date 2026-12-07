/**
 * Whether the person looking at a hosted Crew's sign-in may start it.
 *
 * A Crew a Private Shared Crews server hosts answers `hosted` on
 * `GET /api/acp-backends` (`hosted_sign_in.hosted_payload`): `may_sign_in` is
 * false for a teammate, who works on the owner's sign-in, and `service_account`
 * says the server owns the Crew's Kiro identity, so nobody signs in to Kiro in
 * it. The sign-in choices read this BEFORE anyone clicks, rather than offering
 * buttons the gateway then refuses (403 `sign_in_owner_only`, 409
 * `sign_in_managed_by_server`). Any other answer, a Crew no server hosts, or a
 * read that failed is `null`: the choices show, and the gateway still decides.
 */
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'

export type HostedSignInBlock = 'owner_only' | 'server_managed' | null

type Hosted = NonNullable<Awaited<ReturnType<typeof api.acpBackends>>['hosted']>

/** The `hosted` answer on a Crew a server hosts; `undefined` anywhere else or while unread. */
export function useHostedCrew(): Hosted | undefined {
  // The same query key every harness surface reads, so this is usually a cache hit.
  const q = useQuery({ queryKey: ['acpBackends'], queryFn: () => api.acpBackends(), retry: false })
  return q.data?.hosted
}

export function useHostedSignInBlock(): HostedSignInBlock {
  const hosted = useHostedCrew()
  if (!hosted) return null
  if (hosted.service_account) return 'server_managed'
  if (hosted.may_sign_in === false) return 'owner_only'
  return null
}
