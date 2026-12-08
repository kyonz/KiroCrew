/**
 * On a Crew a Private Shared Crews server hosts: the Crews the person looking at
 * it may open on that server, and which one this is, read from the server's relay
 * (`GET /_kiro/relay/crews`) rather than from the Crew. The relay answers it for
 * the browser's viewer session; the Crew never sees the person's server sign-in.
 *
 * Read only where the gateway says it is hosted (`hosted` on
 * `GET /api/acp-backends`) and never in an embedded pane, so a Crew no server
 * hosts asks nothing. A refused or failed read is `null`: the switcher then stays
 * as it is without one.
 */
import { useQuery } from '@tanstack/react-query'
import { api, type HostedCrew, type HostedCrews } from '../api/client'
import { isEmbeddedPane } from '../lib/embedded'
import { useHostedCrew } from './useHostedSignIn'

export const HOSTED_CREWS_KEY = ['hosted-crews'] as const

/** Crews start and stop on the server, and nothing tells this page. */
export const HOSTED_CREWS_POLL_MS = 60_000

/** The relay's open: a form the browser submits at the top level. The relay
 *  answers with a sandboxed hand-off page that takes the browser to the other
 *  Crew's one-time link, so the link is never readable by this page. */
export const HOSTED_OPEN_PATH = '/_kiro/relay/open'

export function useHostedCrews(): { data: HostedCrews | null; refetch: () => void } {
  const hosted = useHostedCrew()
  const q = useQuery({
    queryKey: HOSTED_CREWS_KEY,
    queryFn: () => api.hostedCrews(),
    enabled: !!hosted && !isEmbeddedPane(),
    retry: false,
    refetchInterval: HOSTED_CREWS_POLL_MS,
  })
  return { data: q.data ?? null, refetch: () => void q.refetch() }
}

/** Leave this Crew for *crew*: a top-level form POST to the relay. */
export function openHostedCrew(crew: Pick<HostedCrew, 'id'>, doc: Document = document): void {
  const form = doc.createElement('form')
  form.method = 'POST'
  form.action = HOSTED_OPEN_PATH
  form.style.display = 'none'
  const field = doc.createElement('input')
  field.type = 'hidden'
  field.name = 'crew'
  field.value = crew.id
  form.appendChild(field)
  doc.body.appendChild(form)
  form.submit()
}
