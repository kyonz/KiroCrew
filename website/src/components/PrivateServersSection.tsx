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
import { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, Plus, RefreshCw, Unplug } from 'lucide-react'
import { api, type PrivateServer, type PrivateServerCrew, type PrivateServerCrews } from '../api/client'
import {
  PRIVATE_SERVERS_KEY, PRIVATE_SERVER_CREWS_KEY, openInNewTab, privateServerErrorCode, privateServerRefusalText,
  usePrivateServerCrews, usePrivateServers,
} from '../hooks/usePrivateServers'
import { isEmbeddedPane } from '../lib/embedded'
import { safeHttpUrl } from '../lib/safeUrl'
import { useConfirm } from './ConfirmDialog'
import ConnectPrivateServerDialog, { ServerMark } from './ConnectPrivateServerDialog'
import { CrewOpenRow } from './SharedCrewsCards'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import { Badge, Btn, Card, PanelSectionHeader } from './ui'
import CrewAvatar from './CrewAvatar'
import { defaultLookFor } from '../lib/avatarPoses'
import { emailInitials } from '../lib/emailInitials'
import type { AvatarFaceState } from '../lib/crewAvatarState'
import { useWhiteLabel } from '../whiteLabel/useWhiteLabel'
import { i18nT } from '../i18n/t'

type CrewStateView = { label: string; variant: 'ok' | 'err' | 'warn' | 'aim' | 'muted'; face: AvatarFaceState }

/**
 * A private Crew's state in the server portal's own words and badge colours
 * (`privateCrews/crews/CrewCard`'s `CrewStateBadge`), so the same Crew reads the
 * same here and there: Running only once it answers through the relay.
 */
export function privateCrewState(crew: Pick<PrivateServerCrew, 'state' | 'connected'>): CrewStateView {
  switch (crew.state) {
    case 'running':
      return crew.connected
        ? { label: i18nT('privateCrews.crew.state_running'), variant: 'ok', face: 'idle' }
        : { label: i18nT('privateCrews.crew.state_connecting'), variant: 'warn', face: 'working' }
    case 'provisioning': return { label: i18nT('privateCrews.crew.state_provisioning'), variant: 'aim', face: 'working' }
    case 'starting': return { label: i18nT('privateCrews.crew.state_starting'), variant: 'aim', face: 'working' }
    case 'draining': return { label: i18nT('privateCrews.crew.state_draining'), variant: 'aim', face: 'working' }
    case 'stopping': return { label: i18nT('privateCrews.crew.state_stopping'), variant: 'aim', face: 'working' }
    case 'failed': return { label: i18nT('privateCrews.crew.state_failed'), variant: 'err', face: 'error' }
    default: return { label: i18nT('privateCrews.crew.state_stopped'), variant: 'muted', face: 'idle' }
  }
}

/** The Crew's ghost, seeded from its name as the server seeds it (`crew_look`), or its initials with the mascot off. */
function PrivateCrewMark({ crew, face }: { crew: PrivateServerCrew; face: AvatarFaceState }) {
  const { mascot } = useWhiteLabel()
  const look = useMemo(() => defaultLookFor(crew.name), [crew.name])
  if (!mascot) {
    return (
      <span aria-hidden className="w-8 h-8 shrink-0 grid place-items-center rounded-md bg-accent text-accent-fg text-[12px] font-semibold">
        {emailInitials(crew.name)}
      </span>
    )
  }
  return (
    <span aria-hidden className={`shrink-0 ${crew.state === 'stopped' || !crew.state ? 'opacity-60 grayscale' : ''}`}>
      <CrewAvatar seed={crew.name} avatar={look} size={32} state={face} working="subtle" />
    </span>
  )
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
  const state = privateCrewState(crew)
  const details = [
    crew.access === 'teammate' && crew.ownerName ? t('components.privateServers.shared_by', { name: crew.ownerName }) : '',
    // The server starts a stopped Crew when it is opened, so the row says so.
    crew.state === 'stopped' || !crew.state ? t('components.privateServers.starts_when_opened') : '',
  ].filter(Boolean)
  return (
    <CrewOpenRow
      testId="private-crew-row"
      name={crew.name}
      // The server starts a stopped Crew when it is opened; only a stopping one waits.
      online={crew.state !== 'stopping'}
      live={crew.connected}
      busy={opening}
      statusText={state.label}
      status={<Badge variant={state.variant} className="text-[12px] px-1.5 py-0" data-testid="private-crew-state">{state.label}</Badge>}
      mark={<PrivateCrewMark crew={crew} face={state.face} />}
      typeLabel={crew.kind === 'team' ? t('components.relayCrews.type_team') : t('components.relayCrews.type_personal')}
      detail={details.length ? details.join(' \u00b7 ') : undefined}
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
  const account = server.member ? t('components.privateServers.signed_in_as', { who: server.member.name || server.member.email, host }) : host
  // The server's own portal, where a Crew is created; only an http(s) address is linked.
  const portal = safeHttpUrl(server.url)
  return (
    <Card data-testid="private-server-card" data-server={server.id}>
      <div className="flex flex-wrap items-center gap-3">
        <ServerMark name={server.name} />
        {/* A floor under the name block, so on a phone the buttons wrap below
            it rather than squeezing it to a letter. */}
        <div className="min-w-0 flex-1 basis-[12rem]" data-testid="private-server-who">
          <div className="text-sm font-medium text-text-strong break-words">{server.name}</div>
          <div className="text-[12px] text-muted truncate" title={account}>{account}</div>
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
          <div className="text-[13px] text-muted py-1" data-testid="private-server-empty">
            {t('components.privateServers.no_crews', { name: server.name })}{' '}
            {portal && (
              <a className="text-accent font-medium hover:underline inline-flex items-center gap-1 focus-ring" href={portal} target="_blank" rel="noreferrer" data-testid="private-server-create">
                {t('components.privateServers.create_on', { name: server.name })} <ExternalLink className="lucide-inline" aria-hidden />
              </a>
            )}
          </div>
        )}
        {crewsLoading && !crews && server.signedIn && (
          <div className="text-[13px] text-muted py-1">{t('components.privateServers.loading_crews')}</div>
        )}
        {list.length > 0 && (
          // -mx-2 cancels the rows' own px-2 (CrewOpenRow): their ghosts and Open
          // labels line up with the server mark and Disconnect above, while the
          // hover fill keeps its 8px inside the card.
          <ul aria-label={t('components.privateServers.crews_on', { name: server.name })} className="-mx-2 divide-y divide-border">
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
