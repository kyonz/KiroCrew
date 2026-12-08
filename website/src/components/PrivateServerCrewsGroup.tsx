/**
 * The Crew pill's menu on this computer's own Crew (`CrewContextPill`): one group
 * per Private Shared Crews server this gateway connected to (Settings > Remote
 * Crew > Private servers), headed by the server's name, with the Crews it lists
 * for the person (theirs and the ones shared with them) and "All Crews on
 * <server>", the server portal's Crews page. Each row is the Remote Crews row
 * (`RemoteCrewMenuRow`): "<type> · <state>", then "Shared by <owner>" on a
 * Crew a teammate shared or "Owner" on the person's own team Crew, and "Starts
 * when you open it" on a stopped one, the
 * state in the server portal's words. Choosing one opens it as Settings does
 * (`openPrivateCrew` over the gateway's `open`): a new tab in a browser, a
 * window of the app in the desktop app. A refusal stays under the row with the
 * menu open.
 *
 * A server that is signed out, unreachable or failing has no group here:
 * Settings > Remote Crew says why and offers the way back. Owner-only reads, so
 * a teammate's dashboard has no such groups (`usePrivateServers` reads hidden).
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { AppWindow, ExternalLink } from 'lucide-react'
import { api, type PrivateServer, type PrivateServerCrew } from '../api/client'
import { openPrivateCrew, privateServerRefusalText } from '../hooks/usePrivateServers'
import type { PrivateServerGroup } from '../hooks/useCrewContext'
import { isElectron } from '../lib/electron'
import { safeHttpUrl } from '../lib/safeUrl'
import { privateCrewState } from './privateCrewState'
import { RemoteCrewMenuRow } from './remoteCrewMenuRow'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from './ui/dropdown-menu'
import ErrorNotice, { ErrorNoticeMenuItem } from './ErrorNotice'

/** The server portal's Crews page, or null for an address that is not http(s). */
export function serverCrewsPage(server: Pick<PrivateServer, 'url'>): string | null {
  const base = safeHttpUrl(server.url)
  return base ? base.replace(/\/+$/, '') + '/crews' : null
}

function PrivateCrewItem({ server, crew, close }: { server: PrivateServer; crew: PrivateServerCrew; close: () => void }) {
  const { t } = useTranslation()
  const [refusal, setRefusal] = useState<string | null>(null)
  const [opening, setOpening] = useState(false)
  const stopping = crew.state === 'stopping'
  const status = [privateCrewState(crew).label]
  if (crew.access === 'teammate' && crew.ownerName) status.push(t('components.privateServers.shared_by', { name: crew.ownerName }))
  // A personal Crew is only ever its owner's, so only a team Crew says whose it is.
  else if (crew.access === 'owner' && crew.kind === 'team') status.push(t('components.hostedCrews.role_owner'))
  if (crew.state === 'stopped' || !crew.state) status.push(t('components.privateServers.starts_when_opened'))
  const refusalId = `private-crew-refusal-${server.id}-${crew.id}`
  // Where it opens: a window of the app in the desktop app, a new tab in a browser.
  const where = isElectron ? t('components.relayCrews.opens_own_window') : t('components.crewPill.opens_new_tab')
  const WhereIcon = isElectron ? AppWindow : ExternalLink
  return (
    <>
      <RemoteCrewMenuRow
        data-testid="private-crew-pill-row"
        data-crew={crew.id}
        aria-label={t('components.relayCrews.open_crew', { name: crew.name })}
        offline={stopping}
        aria-disabled={stopping || opening ? true : undefined}
        onSelect={(e: Event) => {
          e.preventDefault()
          if (stopping || opening) return
          setRefusal(null)
          setOpening(true)
          void openPrivateCrew(async () => (await api.privateServerOpen(server.id, crew.id)).url).then(res => {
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
          <span className="shrink-0 text-muted" title={where}>
            <WhereIcon className="lucide-inline" aria-hidden data-testid="private-crew-pill-where" />
          </span>
        }
      />
      {refusal && (
        <>
          <div className="px-3 pb-1">
            <ErrorNotice id={refusalId} variant="inline" message={refusal} testId="private-crew-pill-refusal" />
          </div>
          <ErrorNoticeMenuItem Item={DropdownMenuItem} message={refusal} describedBy={refusalId} />
        </>
      )}
    </>
  )
}

/** One server's group: its name, its Crews, and its portal's Crews page. */
export function PrivateServerCrewsGroup({ group, close }: { group: PrivateServerGroup; close: () => void }) {
  const { t } = useTranslation()
  const { server, list } = group
  const page = serverCrewsPage(server)
  return (
    <div role="group" aria-label={server.name} data-testid="private-server-pill-group" data-server={server.id}>
      <DropdownMenuSeparator />
      <DropdownMenuLabel>{server.name}</DropdownMenuLabel>
      {list.crews.length === 0 && (
        <div className="px-3 py-1.5 text-[12px] text-muted" data-testid="private-server-pill-empty">
          {t('components.privateServers.no_crews', { name: server.name })}
        </div>
      )}
      {list.crews.map(crew => (
        <PrivateCrewItem key={crew.id} server={server} crew={crew} close={close} />
      ))}
      {page && (
        <DropdownMenuItem
          data-testid="private-server-pill-all"
          className="gap-2 text-[13px]"
          onSelect={() => {
            window.open(page, '_blank', 'noopener')
            close()
          }}
        >
          <span className="flex-1 min-w-0 truncate">{t('components.hostedCrews.all_crews', { server: server.name })}</span>
          <ExternalLink className="lucide-inline shrink-0 text-muted" aria-hidden />
        </DropdownMenuItem>
      )}
    </div>
  )
}
