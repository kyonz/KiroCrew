/**
 * PrivateServersSection: Settings → Remote Crew's "Private servers", the Private
 * Shared Crews servers this gateway connected to, each with the Crews it lists
 * for the person (theirs and the team Crews shared with them), labelled with the
 * server's name.
 *
 * Rows are the Shared with me card's own (`CrewOpenRow`), so a private Crew reads
 * as a Kiro relay Crew does. An open asks the gateway for a URL and sends a new
 * tab there (`openInNewTab`): the relay viewer's origin on this computer, the
 * server's one-time link anywhere else.
 *
 * Per server, a sign-in the server no longer accepts says so with *Connect
 * again*; an unreachable server keeps its row and says so; *Disconnect* revokes
 * the token on the server when it can and forgets the server here.
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Plus, RefreshCw, Unplug } from 'lucide-react'
import { api, type PrivateServer, type PrivateServerCrew, type PrivateServerCrews } from '../api/client'
import {
  PRIVATE_SERVERS_KEY, PRIVATE_SERVER_CREWS_KEY, openInNewTab, privateServerErrorCode, privateServerRefusalText,
  usePrivateServerCrews, usePrivateServers,
} from '../hooks/usePrivateServers'
import { isEmbeddedPane } from '../lib/embedded'
import { useConfirm } from './ConfirmDialog'
import ConnectPrivateServerDialog, { ServerMark } from './ConnectPrivateServerDialog'
import { CrewOpenRow } from './SharedCrewsCards'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { Btn, Card, PanelSectionHeader } from './ui'
import { i18nT } from '../i18n/t'

/** A private Crew's status words, from the server's state and its relay connection. */
export function privateCrewStatusText(crew: PrivateServerCrew): string {
  if (crew.connected) return i18nT('components.relayCrews.online')
  switch (crew.state) {
    case 'running':
    case 'provisioning':
    case 'starting': return i18nT('components.privateServers.state_starting')
    case 'stopping': return i18nT('components.privateServers.state_stopping')
    case 'failed': return i18nT('components.privateServers.state_failed')
    default: return i18nT('components.privateServers.state_stopped')
  }
}

function PrivateCrewRow({ server, crew }: { server: PrivateServerCrews; crew: PrivateServerCrew }) {
  const { t } = useTranslation()
  const [refusal, setRefusal] = useState<string | null>(null)
  const [opening, setOpening] = useState(false)
  const open = () => {
    setRefusal(null)
    setOpening(true)
    void openInNewTab(async () => (await api.privateServerOpen(server.id, crew.id)).url).then(res => {
      setOpening(false)
      if (!res.ok) setRefusal(privateServerRefusalText(res.error))
    })
  }
  const shared = crew.access === 'teammate' && crew.ownerName
  return (
    <CrewOpenRow
      testId="private-crew-row"
      name={crew.name}
      // The server starts a stopped Crew when it is opened; only a stopping one waits.
      online={crew.state !== 'stopping'}
      live={crew.connected}
      busy={opening}
      statusText={privateCrewStatusText(crew)}
      typeLabel={crew.kind === 'team' ? t('components.relayCrews.type_team') : t('components.relayCrews.type_personal')}
      detail={shared ? t('components.privateServers.shared_by', { name: crew.ownerName }) : undefined}
      ownWindowMark
      onOpen={open}
    >
      {/* askAgent on: this section holds no draft; the connect dialog keeps its own. */}
      {refusal && <ErrorNotice variant="inline" message={refusal} className="px-2 pb-1" testId="private-crew-refusal" askAgent />}
    </CrewOpenRow>
  )
}

function ServerCard({ server, crews, crewsLoading, onReconnect }: {
  server: PrivateServer
  crews: PrivateServerCrews | undefined
  crewsLoading: boolean
  onReconnect: (url: string) => void
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const disconnect = useMutation({
    mutationFn: () => api.privateServerDisconnect(server.id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: PRIVATE_SERVERS_KEY })
      void queryClient.invalidateQueries({ queryKey: PRIVATE_SERVER_CREWS_KEY })
    },
  })
  const askDisconnect = async () => {
    const ok = await confirm({
      title: t('components.privateServers.disconnect_title', { name: server.name }),
      body: t('components.privateServers.disconnect_body'),
      confirmLabel: t('components.privateServers.disconnect'),
      danger: true,
    })
    if (ok) disconnect.mutate()
  }
  const status = !server.signedIn ? 'SIGNED_OUT' : crews?.status
  const list = crews?.status === 'OK' ? crews.crews : []
  const host = (() => {
    try { return new URL(server.url).host } catch { return server.url }
  })()
  return (
    <Card data-testid="private-server-card" data-server={server.id}>
      <div className="flex flex-wrap items-center gap-3">
        <ServerMark name={server.name} />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-text-strong truncate">{server.name}</div>
          <div className="text-[12px] text-muted truncate">
            {server.member ? t('components.privateServers.signed_in_as', { who: server.member.name || server.member.email, host }) : host}
          </div>
        </div>
        <div className="flex items-center gap-2 ml-auto">
          {status === 'SIGNED_OUT' && (
            <Btn primary onClick={() => onReconnect(server.url)} data-testid="private-server-reconnect">
              <RefreshCw className="lucide-inline" /> {t('components.privateServers.connect_again')}
            </Btn>
          )}
          <Btn onClick={() => void askDisconnect()} busy={disconnect.isPending} disabled={disconnect.isPending} data-testid="private-server-disconnect">
            <Unplug className="lucide-inline" /> {t('components.privateServers.disconnect')}
          </Btn>
        </div>
      </div>
      <div className="mt-2">
        {status === 'SIGNED_OUT' && (
          <StatusNotice tone="info" testId="private-server-signed-out" message={t('components.privateServers.signed_out', { name: server.name })} />
        )}
        {/* askAgent on: nothing here is a draft. */}
        {status === 'UNREACHABLE' && (
          <ErrorNotice variant="inline" impact="partial" testId="private-server-unreachable" message={t('components.privateServers.unreachable', { name: server.name })} askAgent />
        )}
        {status === 'SERVER_ERROR' && (
          <ErrorNotice variant="inline" impact="partial" testId="private-server-error" message={t('components.privateServers.server_error', { name: server.name })} askAgent />
        )}
        {disconnect.isError && (
          <ErrorNotice variant="inline" testId="private-server-disconnect-error" message={privateServerRefusalText(privateServerErrorCode(disconnect.error))} askAgent />
        )}
        {status === 'OK' && list.length === 0 && (
          <div className="text-[13px] text-muted py-1" data-testid="private-server-empty">{t('components.privateServers.no_crews')}</div>
        )}
        {crewsLoading && !crews && server.signedIn && (
          <div className="text-[13px] text-muted py-1">{t('components.privateServers.loading_crews')}</div>
        )}
        {list.length > 0 && (
          <ul aria-label={t('components.privateServers.crews_on', { name: server.name })} className="divide-y divide-border">
            {list.map(c => <PrivateCrewRow key={c.id} server={crews!} crew={c} />)}
          </ul>
        )}
      </div>
      {confirmDialog}
    </Card>
  )
}

export default function PrivateServersSection() {
  const { t } = useTranslation()
  // An embedded pane shows no list, as the Shared with me card's other mounts.
  const { hidden, loading, servers, error } = usePrivateServers(!isEmbeddedPane())
  const crews = usePrivateServerCrews(!hidden && servers.length > 0)
  const [connecting, setConnecting] = useState<{ url: string } | null>(null)
  if (hidden || loading) return null
  const connectButton = (
    <Btn onClick={() => setConnecting({ url: '' })} data-testid="private-server-add">
      <Plus className="lucide-inline" /> {t('components.privateServers.connect_button')}
    </Btn>
  )
  return (
    <section aria-label={t('components.privateServers.section_title')} className="space-y-2" data-testid="private-servers-section">
      <PanelSectionHeader label={t('components.privateServers.section_title')} count={servers.length} trailing={servers.length > 0 ? connectButton : undefined} />
      {/* askAgent on: this section holds no draft. */}
      {error || crews.failed ? <ErrorNotice variant="inline" message={t('components.privateServers.list_failed')} testId="private-servers-failed" askAgent /> : null}
      {servers.length === 0 ? (
        <Card data-testid="private-servers-empty">
          <p className="text-[13px] text-muted mb-3">{t('components.privateServers.empty')}</p>
          {connectButton}
        </Card>
      ) : servers.map(s => (
        <ServerCard
          key={s.id}
          server={s}
          crews={crews.byServer.get(s.id)}
          crewsLoading={crews.loading}
          onReconnect={url => setConnecting({ url })}
        />
      ))}
      {connecting && <ConnectPrivateServerDialog initialUrl={connecting.url} onClose={() => setConnecting(null)} />}
    </section>
  )
}
