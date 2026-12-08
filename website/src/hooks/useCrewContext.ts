/**
 * Where this dashboard is among the Crews of Private Shared Crews servers, and
 * whether there is anywhere else to go: what the top bar's Crew pill
 * (`components/CrewContextPill.tsx`) draws, or null when it draws nothing.
 *
 * Inside a hosted Crew it is that Crew and the person's other Crews on its
 * server (`useHostedCrews`, read from the server's relay). On this computer's own
 * Crew it is the connected servers that answered their Crews
 * (`usePrivateServerCrewGroups`). An embedded pane is neither.
 */
import type { HostedCrews, PrivateServer, PrivateServerCrews } from '../api/client'
import { isEmbeddedPane } from '../lib/embedded'
import { useHostedCrews } from './useHostedCrews'
import { usePrivateServerCrews, usePrivateServers } from './usePrivateServers'

/** One connected server that answered its Crews, with them (possibly none). */
export type PrivateServerGroup = { server: PrivateServer; list: PrivateServerCrews }

export type CrewContext =
  | { kind: 'hosted'; list: HostedCrews; refetch: () => void }
  | { kind: 'local'; groups: PrivateServerGroup[] }

/** The connected servers that answered their Crews, in Settings' order. A server
 *  signed out, unreachable or failing is left out: Settings says why. */
export function usePrivateServerCrewGroups(enabled = true): PrivateServerGroup[] {
  const on = enabled && !isEmbeddedPane()
  const { hidden, servers } = usePrivateServers(on)
  const crews = usePrivateServerCrews(on && !hidden && servers.length > 0)
  if (hidden) return []
  return servers.flatMap(server => {
    const list = crews.byServer.get(server.id)
    return list && list.status === 'OK' ? [{ server, list }] : []
  })
}

export function useCrewContext(): CrewContext | null {
  const hosted = useHostedCrews()
  const groups = usePrivateServerCrewGroups()
  if (isEmbeddedPane()) return null
  if (hosted.data) return { kind: 'hosted', list: hosted.data, refetch: hosted.refetch }
  if (groups.length > 0) return { kind: 'local', groups }
  return null
}
