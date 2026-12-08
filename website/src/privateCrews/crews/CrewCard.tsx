/**
 * One Crew on the Crews page: the roster card of the dashboard's own Crews page
 * (`KiroCrewAgentsPageRoster`'s card: `Clickable` frame, `CrewAvatar`, the
 * binding grid), with the Crew's life on a private server: its state, who owns
 * it, who it is shared with, and the actions its viewer may take.
 */
import { motion } from 'framer-motion'
import { Activity, ExternalLink, KeyRound, Link2, MoreHorizontal, Pencil, Play, Server, Share2, Square, Trash2, User, Users } from 'lucide-react'
import CrewAvatar from '../../components/CrewAvatar'
import { Badge, Btn, IconButton } from '../../components/ui'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { useWhiteLabel } from '../../whiteLabel/useWhiteLabel'
import { emailInitials } from '../../lib/emailInitials'
import { i18nT } from '../../i18n/t'
import { ago, when } from '../time'
import type { Crew, CrewState } from '../types'
import { TRANSITIONAL, avatarState, crewAvatar, crewPermissions, isUp, sharedWithViewer } from './crewModel'

export type CrewAction = 'open' | 'start' | 'stop' | 'restart' | 'share' | 'rename' | 'run-as' | 'copy-link' | 'delete'

/** The Crew's mark: its ghost, or (mascot off) its initials on the accent. */
export function CrewMark({ crew, size = 40 }: { crew: Pick<Crew, 'name' | 'look' | 'state'>; size?: number }) {
  const { mascot } = useWhiteLabel()
  if (!mascot) {
    return (
      <span
        aria-hidden="true"
        data-testid="crew-mark-plain"
        className="inline-flex shrink-0 items-center justify-center rounded-lg bg-accent font-semibold text-accent-fg"
        style={{ width: size, height: size, fontSize: Math.round(size * 0.36) }}
      >
        {emailInitials(crew.name)}
      </span>
    )
  }
  return (
    <span className={`shrink-0 transition-[filter,opacity] duration-300 ${crew.state === 'stopped' ? 'opacity-60 grayscale' : ''}`}>
      <CrewAvatar seed={crew.name} avatar={crewAvatar(crew)} size={size} state={avatarState(crew.state)} working="subtle" />
    </span>
  )
}

const STATE_LABEL: Record<CrewState, string> = {
  stopped: 'privateCrews.crew.state_stopped',
  provisioning: 'privateCrews.crew.state_provisioning',
  starting: 'privateCrews.crew.state_starting',
  running: 'privateCrews.crew.state_running',
  draining: 'privateCrews.crew.state_draining',
  stopping: 'privateCrews.crew.state_stopping',
  failed: 'privateCrews.crew.state_failed',
}

export function CrewStateBadge({ crew }: { crew: Pick<Crew, 'state' | 'connected' | 'restarting'> }) {
  const { state } = crew
  // A restart reads as one step: "Finishing current work" while it drains, then
  // "Restarting" through the stop and the start, until the new Crew answers.
  if (crew.restarting && state !== 'draining' && state !== 'failed' && !isUp(crew)) {
    return <Badge variant="aim" data-testid="crew-state">{i18nT('privateCrews.crew.state_restarting')}</Badge>
  }
  if (state === 'running' && !crew.connected) {
    return <Badge variant="warn" data-testid="crew-state">{i18nT('privateCrews.crew.state_connecting')}</Badge>
  }
  const variant = state === 'running' ? 'ok' : state === 'failed' ? 'err' : TRANSITIONAL.has(state) ? 'aim' : 'muted'
  return (
    <Badge variant={variant} data-testid="crew-state">
      {variant === 'ok' && (
        <motion.span
          aria-hidden="true"
          className="mr-1 inline-block h-1.5 w-1.5 rounded-full bg-ok"
          animate={{ opacity: [1, 0.35, 1] }}
          transition={{ duration: 2.4, repeat: Infinity, ease: 'easeInOut' }}
        />
      )}
      {i18nT(STATE_LABEL[state] ?? STATE_LABEL.stopped)}
    </Badge>
  )
}

/** A phone finger's 44px target for the card's buttons; a pointer keeps the compact size. */
const TAP = 'min-h-11 sm:min-h-0'
const TAP_ICON = 'p-[14px] sm:p-[4px]'

function Fact({ icon, label, value, title }: { icon: React.ReactNode; label: string; value: string; title?: string }) {
  return (
    <div className="min-w-0">
      <div className="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wide text-muted">{icon}{label}</div>
      {/* Two lines before it is cut: a profile or account name is what the fact is for. */}
      <div className="mt-0.5 line-clamp-2 break-words text-[13px] text-text" title={title ?? value}>{value}</div>
    </div>
  )
}

export function CrewCard({ crew, busy, onAction, profileName }: {
  crew: Crew
  busy: CrewAction | null
  onAction: (action: CrewAction) => void
  profileName?: string
}) {
  const can = crewPermissions(crew)
  const team = crew.kind === 'team'
  const ownerName = crew.owner ? crew.owner.name || crew.owner.email : ''
  const owner = crew.access === 'owner'
    ? i18nT('privateCrews.crew.owned_by_you')
    : ownerName ? i18nT('privateCrews.crew.owned_by', { name: ownerName }) : ''
  const stopped = crew.state === 'stopped' || crew.state === 'failed'
  const detail = crew.state_detail && (crew.state === 'failed' || TRANSITIONAL.has(crew.state)) ? crew.state_detail : ''
  const shares = crew.share_count ?? 0
  const up = isUp(crew)
  const shared = sharedWithViewer(crew)

  return (
    <motion.article
      layout="position"
      aria-label={crew.name}
      data-testid="crew-card"
      data-state={crew.state}
      className={`group flex flex-col gap-3 rounded-lg border bg-card p-3.5 transition-all hover:border-border-strong hover:shadow-md ${up ? 'border-accent-subtle' : 'border-border'}`}
    >
      <div className="flex items-center gap-3">
        <CrewMark crew={crew} size={40} />
        <div className="flex min-w-0 flex-1 flex-col justify-center">
          {/* Wraps, so a long state ("Finishing current work") moves under the
              name instead of cutting it short; the name's basis is its full width. */}
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1" data-testid="crew-title-row">
            <h3 className="min-w-0 flex-auto truncate text-[14px] font-semibold text-text-strong" title={crew.name}>{crew.name}</h3>
            <CrewStateBadge crew={crew} />
          </div>
          <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-[12px] text-muted">
            {team ? <Users className="lucide-inline shrink-0" aria-hidden="true" /> : <User className="lucide-inline shrink-0" aria-hidden="true" />}
            <span className="shrink-0">{team ? i18nT('privateCrews.crew.kind_team') : i18nT('privateCrews.crew.kind_personal')}</span>
            {owner && <span aria-hidden="true">·</span>}
            {owner && <span className="truncate">{owner}</span>}
            {crew.access === 'admin' && !shared && <Badge variant="muted" className="shrink-0">{i18nT('privateCrews.crew.access_admin')}</Badge>}
          </div>
        </div>
      </div>
      {detail && (
        <p className={`-mt-1 line-clamp-2 text-[12px] ${crew.state === 'failed' ? 'text-danger-ink' : 'text-muted'}`} data-testid="crew-state-detail">{detail}</p>
      )}
      <div className="grid grid-cols-2 gap-x-3 gap-y-2 border-t border-border pt-3">
        <Fact
          icon={<Activity className="lucide-inline" aria-hidden="true" />}
          label={i18nT('privateCrews.crew.activity')}
          value={up ? i18nT('privateCrews.crew.running_now') : crew.last_activity_at ? ago(crew.last_activity_at) : i18nT('privateCrews.crew.never_active')}
          title={when(crew.last_activity_at)}
        />
        <Fact
          icon={<KeyRound className="lucide-inline" aria-hidden="true" />}
          label={i18nT('privateCrews.crew.runs_as')}
          value={crew.run_as_label || i18nT('privateCrews.crew.runs_as_owner')}
        />
        {team && (
          <Fact
            icon={<Share2 className="lucide-inline" aria-hidden="true" />}
            label={i18nT('privateCrews.crew.sharing')}
            value={shared
              ? (ownerName ? i18nT('privateCrews.crew.shared_with_you_by', { name: ownerName }) : i18nT('privateCrews.crew.shared_with_you'))
              : shares ? i18nT('privateCrews.crew.shared_with', { n: shares }) : i18nT('privateCrews.crew.not_shared')}
          />
        )}
        {crew.profile_id && (
          <Fact icon={<Server className="lucide-inline" aria-hidden="true" />} label={i18nT('privateCrews.crew.sandbox')} value={profileName || crew.profile_id} />
        )}
      </div>
      {/* Labels never break inside a button; on a phone the icon actions wrap
          onto their own line, still at the end, instead of squeezing them. */}
      <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-border pt-3 [&_button]:whitespace-nowrap" data-testid="crew-actions">
        <Btn primary disabled={!can.open || busy !== null} busy={busy === 'open'} onClick={() => onAction('open')} data-testid="crew-open" className={TAP}>
          <ExternalLink className="lucide-inline" aria-hidden="true" />
          {stopped ? i18nT('privateCrews.crew.start_and_open') : i18nT('privateCrews.crew.open')}
        </Btn>
        {stopped ? (
          can.start && (
            <Btn className={TAP} disabled={busy !== null} busy={busy === 'start'} onClick={() => onAction('start')} data-testid="crew-start">
              <Play className="lucide-inline" aria-hidden="true" />
              {i18nT('privateCrews.crew.start')}
            </Btn>
          )
        ) : (
          can.stop && (
            <Btn className={TAP} disabled={busy !== null || crew.state === 'stopping'} busy={busy === 'stop'} onClick={() => onAction('stop')} data-testid="crew-stop">
              <Square className="lucide-inline" aria-hidden="true" />
              {i18nT('privateCrews.crew.stop')}
            </Btn>
          )
        )}
        <span className="ml-auto flex items-center gap-2">
          {can.share && (
            <IconButton aria-label={i18nT('privateCrews.crew.share')} title={i18nT('privateCrews.crew.share')} onClick={() => onAction('share')} data-testid="crew-share" className={TAP_ICON}>
              <Share2 size={15} />
            </IconButton>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <IconButton aria-label={i18nT('privateCrews.crew.actions', { name: crew.name })} data-testid="crew-menu" className={TAP_ICON}>
                <MoreHorizontal size={15} />
              </IconButton>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-[200px]">
              {can.rename && (
                <DropdownMenuItem onSelect={() => onAction('rename')}>
                  <Pencil size={13} className="shrink-0 text-muted" /><span>{i18nT('privateCrews.crew.rename')}</span>
                </DropdownMenuItem>
              )}
              {can.runAs && (
                <DropdownMenuItem onSelect={() => onAction('run-as')}>
                  <KeyRound size={13} className="shrink-0 text-muted" /><span>{i18nT('privateCrews.crew.change_run_as')}</span>
                </DropdownMenuItem>
              )}
              {!stopped && can.stop && (
                <DropdownMenuItem onSelect={() => onAction('restart')}>
                  <Play size={13} className="shrink-0 text-muted" /><span>{i18nT('privateCrews.crew.restart')}</span>
                </DropdownMenuItem>
              )}
              <DropdownMenuItem onSelect={() => onAction('copy-link')}>
                <Link2 size={13} className="shrink-0 text-muted" /><span>{i18nT('privateCrews.crew.copy_link')}</span>
              </DropdownMenuItem>
              {can.delete && <DropdownMenuSeparator />}
              {can.delete && (
                <DropdownMenuItem onSelect={() => onAction('delete')} className="text-danger">
                  <Trash2 size={13} className="shrink-0" /><span>{i18nT('privateCrews.crew.delete')}</span>
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </span>
      </div>
    </motion.article>
  )
}
