/**
 * The Crews of the Private Shared Crews servers this gateway connected to
 * (Settings > Remote Crew > Private servers), in the Crew switcher's one
 * "Remote Crews" list, after the relay's rows. Each row is the list's own
 * (`RemoteCrewMenuRow`): "<type> · <state> · <server>", the state in the server
 * portal's words. Choosing one opens it in a new tab as Settings does
 * (`openInNewTab` over the gateway's `open`), which starts a stopped Crew; a
 * refusal stays under the row with the menu open.
 *
 * A server that is signed out, unreachable or failing shows no rows here:
 * Settings > Remote Crew says why and offers the way back. Owner-only reads, so
 * a teammate's switcher has no such rows (`usePrivateServers` reads hidden).
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ExternalLink } from 'lucide-react'
import { api, type PrivateServerCrew, type PrivateServerCrews } from '../api/client'
import {
  openInNewTab, privateServerRefusalText, usePrivateServerCrews, usePrivateServers,
} from '../hooks/usePrivateServers'
import { isEmbeddedPane } from '../lib/embedded'
import { privateCrewState } from './privateCrewState'
import { RemoteCrewMenuRow } from './remoteCrewMenuRow'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from './ui/dropdown-menu'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'

/** The connected servers that listed Crews, each with its Crews. */
export function usePrivateServerCrewGroups(): PrivateServerCrews[] {
  const enabled = !isEmbeddedPane()
  const { hidden, servers } = usePrivateServers(enabled)
  const crews = usePrivateServerCrews(enabled && !hidden && servers.length > 0)
  if (hidden) return []
  return servers
    .map(s => crews.byServer.get(s.id))
    .filter((s): s is PrivateServerCrews => !!s && s.status === 'OK' && s.crews.length > 0)
}

function PrivateCrewItem({ server, crew, close }: { server: PrivateServerCrews; crew: PrivateServerCrew; close: () => void }) {
  const { t } = useTranslation()
  const [refusal, setRefusal] = useState<string | null>(null)
  const [opening, setOpening] = useState(false)
  const stopping = crew.state === 'stopping'
  const status = [privateCrewState(crew).label, server.name]
  if (crew.access === 'teammate' && crew.ownerName) status.splice(1, 0, t('components.privateServers.shared_by', { name: crew.ownerName }))
  const refusalId = `private-crew-refusal-${server.id}-${crew.id}`
  return (
    <>
      <RemoteCrewMenuRow
        data-testid="private-crew-switcher-row"
        data-crew={crew.id}
        aria-label={t('components.relayCrews.open_crew', { name: crew.name })}
        offline={stopping}
        aria-disabled={stopping || opening ? true : undefined}
        onSelect={(e: Event) => {
          e.preventDefault()
          if (stopping || opening) return
          setRefusal(null)
          setOpening(true)
          // A new tab opened from inside the click, so no pop-up blocker stops it.
          void openInNewTab(async () => (await api.privateServerOpen(server.id, crew.id)).url).then(res => {
            setOpening(false)
            if (res.ok) close()
            else setRefusal(privateServerRefusalText(res.error))
          })
        }}
        name={crew.name}
        kind={crew.kind}
        status={status.join(' · ')}
        online={crew.connected}
        end={
          <span className="shrink-0 text-muted" title={t('components.relayCrews.opens_own_window')}>
            <ExternalLink className="lucide-inline" aria-hidden />
          </span>
        }
      />
      {refusal && (
        <>
          <div className="px-3 pb-1">
            <ErrorNotice id={refusalId} variant="inline" message={refusal} testId="private-crew-switcher-refusal" />
          </div>
          <ErrorNoticeMenuItem Item={DropdownMenuItem} message={refusal} describedBy={refusalId} />
        </>
      )}
    </>
  )
}

export function PrivateServerCrewsGroup({ servers, close, headed = false }: {
  servers: PrivateServerCrews[]
  close: () => void
  /** The list's "Remote Crews" heading is already drawn above. */
  headed?: boolean
}) {
  const { t } = useTranslation()
  return (
    <div role="group" aria-label={t('components.privateServers.section_title')} data-testid="private-server-crews-group">
      {!headed && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuLabel>{t('components.relayCrews.group_team_crews')}</DropdownMenuLabel>
        </>
      )}
      {servers.map(server => server.crews.map(crew => (
        <PrivateCrewItem key={`${server.id}:${crew.id}`} server={server} crew={crew} close={close} />
      )))}
    </div>
  )
}
