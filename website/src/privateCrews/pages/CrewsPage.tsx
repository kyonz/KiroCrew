/**
 * Crews: the person's own Crews, the team Crews shared with them, and (for an
 * administrator) everyone else's, as the dashboard's Crews roster draws them.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import { useNavigate } from 'react-router-dom'
import { Ghost, Plus, X } from 'lucide-react'
import { FirstRunConfetti } from '../../components/FirstRunConfetti'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn, ContentSkeleton, EmptyState, FilteredEmpty, IconButton, PageHeader, PanelSectionHeader, SearchInput, SendBtn } from '../../components/ui'
import { copyToClipboard } from '../../utils/clipboard'
import { safeGetItem, safeRemoveItem } from '../../utils/safeStorage'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { settingsPath } from '../routes'
import type { Crew, Member } from '../types'
import { CrewCard, type CrewAction } from '../crews/CrewCard'
import { CreateCrewDialog, RenameCrewDialog, RunAsDialog } from '../crews/CrewDialogs'
import { ShareDialog } from '../crews/ShareDialog'
import { PopupBlocked, TRANSITIONAL, claimFirstRunning, crewLink, isUp, openCrewInBrowser } from '../crews/crewModel'
import { FIRST_RUN_KEY } from './SetupPage'

const GRID = 'grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(300px,1fr))]'

interface CelebrationProps {
  title: string
  body: string
  onDismiss: () => void
  action?: { label: string; onClick: () => void }
}

function Celebration({ title, body, onDismiss, action }: CelebrationProps) {
  return (
    <motion.div
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -8 }}
      className="relative mb-4 flex items-center gap-4 rounded-xl border border-accent-subtle bg-card p-4"
      role="status"
      data-testid="crews-celebration"
    >
      <FirstRunConfetti />
      <div className="min-w-0 flex-1">
        <div className="text-base font-semibold text-text-strong">{title}</div>
        <div className="mt-0.5 text-[13px] text-muted">{body}</div>
      </div>
      {action && <Btn primary onClick={action.onClick}>{action.label}</Btn>}
      <IconButton aria-label={i18nT('privateCrews.common.dismiss')} onClick={onDismiss}><X size={14} /></IconButton>
    </motion.div>
  )
}

export function CrewsPage({ member }: { member: Member }) {
  const client = useQueryClient()
  const crews = useQuery({
    queryKey: QK.crews,
    queryFn: portalApi.listCrews,
    refetchInterval: q => ((q.state.data ?? []).some(c => TRANSITIONAL.has(c.state) || (c.state === 'running' && !c.connected)) ? 3_000 : 15_000),
  })
  const profiles = useQuery({ queryKey: QK.profiles, queryFn: portalApi.profiles, staleTime: 60_000 })
  const { confirm, confirmDialog } = useConfirm()
  const [filter, setFilter] = useState('')
  const [creating, setCreating] = useState(false)
  const [sharing, setSharing] = useState<Crew | null>(null)
  const [renaming, setRenaming] = useState<Crew | null>(null)
  const [runAs, setRunAs] = useState<Crew | null>(null)
  const [busy, setBusy] = useState<{ id: string; action: CrewAction } | null>(null)
  const [actionError, setActionError] = useState('')
  const [welcome, setWelcome] = useState(() => safeGetItem(FIRST_RUN_KEY) === '1')
  const [celebrate, setCelebrate] = useState<Crew | null>(null)
  const navigate = useNavigate()
  const dismissWelcome = () => { safeRemoveItem(FIRST_RUN_KEY); setWelcome(false) }
  const wasUp = useRef(new Map<string, boolean>())

  // A Crew of the person's own coming up while the page watches: the first
  // one ever, per person and browser, gets the ghost's confetti.
  useEffect(() => {
    for (const crew of crews.data ?? []) {
      const up = isUp(crew)
      const before = wasUp.current.get(crew.id)
      wasUp.current.set(crew.id, up)
      if (before === false && up && crew.access === 'owner' && claimFirstRunning(member.id)) setCelebrate(crew)
    }
  }, [crews.data, member.id])

  const profileNames = useMemo(() => new Map((profiles.data?.profiles ?? []).map(p => [p.id, p.name || p.id])), [profiles.data])
  const all = crews.data ?? []
  const needle = filter.trim().toLowerCase()
  const shown = needle ? all.filter(c => c.name.toLowerCase().includes(needle) || (c.owner?.name ?? '').toLowerCase().includes(needle)) : all
  const groups = [
    { key: 'mine', label: i18nT('privateCrews.crews.group_mine'), crews: shown.filter(c => c.access === 'owner') },
    { key: 'shared', label: i18nT('privateCrews.crews.group_shared'), crews: shown.filter(c => c.access === 'teammate') },
    { key: 'admin', label: i18nT('privateCrews.crews.group_admin'), crews: shown.filter(c => c.access === 'admin') },
  ].filter(g => g.crews.length > 0)

  const replace = (crew: Crew) => client.setQueryData<Crew[]>(QK.crews, list => (list ?? []).map(c => (c.id === crew.id ? { ...c, ...crew } : c)))
  const refresh = () => client.invalidateQueries({ queryKey: QK.crews })

  const run = async (crew: Crew, action: CrewAction) => {
    setActionError('')
    if (action === 'share') return setSharing(crew)
    if (action === 'rename') return setRenaming(crew)
    if (action === 'run-as') return setRunAs(crew)
    if (action === 'copy-link') {
      notify(await copyToClipboard(crewLink(crew)) ? i18nT('privateCrews.share.link_copied') : i18nT('privateCrews.share.link_copy_failed'))
      return
    }
    if (action === 'delete') {
      const ok = await confirm({
        title: i18nT('privateCrews.crew.delete_title', { name: crew.name }),
        body: i18nT('privateCrews.crew.delete_body'),
        confirmLabel: i18nT('privateCrews.crew.delete'),
      })
      if (!ok) return
    }
    setBusy({ id: crew.id, action })
    try {
      if (action === 'open') {
        const answer = await openCrewInBrowser(crew)
        if (answer) void refresh()
      } else if (action === 'start') replace(await portalApi.startCrew(crew.id))
      else if (action === 'stop') replace(await portalApi.stopCrew(crew.id))
      else if (action === 'restart') replace(await portalApi.restartCrew(crew.id))
      else if (action === 'delete') {
        await portalApi.deleteCrew(crew.id)
        client.setQueryData<Crew[]>(QK.crews, list => (list ?? []).filter(c => c.id !== crew.id))
        notify(i18nT('privateCrews.crew.deleted', { name: crew.name }))
      }
    } catch (err) {
      if (err instanceof PopupBlocked) notify(i18nT('privateCrews.crew.popup_blocked'))
      else setActionError(errorText(err, i18nT('privateCrews.crew.action_failed', { name: crew.name })))
    } finally {
      setBusy(null)
    }
  }

  const runAsSaved = async (crew: Crew, restartNeeded: boolean) => {
    setRunAs(null)
    replace(crew)
    if (!restartNeeded) return
    const ok = await confirm({
      title: i18nT('privateCrews.runAs.restart_title'),
      body: i18nT('privateCrews.runAs.restart_body'),
      confirmLabel: i18nT('privateCrews.crew.restart'),
      danger: false,
      primary: true,
    })
    if (ok) void run(crew, 'restart')
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="crews-page">
      <PageHeader title={i18nT('privateCrews.crews.title')} subtitle={i18nT('privateCrews.crews.subtitle')} />
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-8 sm:px-6">
        <AnimatePresence>
          {welcome && (
            <Celebration
              key="welcome"
              title={i18nT('privateCrews.crews.welcome_title')}
              body={i18nT('privateCrews.crews.welcome_body')}
              onDismiss={dismissWelcome}
              action={member.role === 'admin' ? {
                label: i18nT('privateCrews.crews.welcome_action'),
                onClick: () => { dismissWelcome(); navigate(settingsPath('sign_in')) },
              } : undefined}
            />
          )}
          {celebrate && !welcome && (
            <Celebration
              key="first-running"
              title={i18nT('privateCrews.crews.first_up_title', { name: celebrate.name })}
              body={i18nT('privateCrews.crews.first_up_body')}
              onDismiss={() => setCelebrate(null)}
            />
          )}
        </AnimatePresence>
        <div className="mb-4 flex flex-wrap items-center gap-2">
          {all.length > 0 && (
            <SearchInput
              className="w-[240px]"
              placeholder={i18nT('privateCrews.crews.filter')}
              aria-label={i18nT('privateCrews.crews.filter')}
              value={filter}
              onChange={e => setFilter(e.target.value)}
            />
          )}
          <span className="flex-1" />
          <SendBtn onClick={() => setCreating(true)} data-testid="new-crew" className="shrink-0">
            <Plus className="lucide-inline" aria-hidden="true" />
            {i18nT('privateCrews.crews.new')}
          </SendBtn>
        </div>
        <ErrorNotice message={actionError} onDismiss={() => setActionError('')} className="mb-3" askAgent />
        {crews.isPending ? <ContentSkeleton rows={4} /> : crews.isError ? (
          <ErrorNotice
            message={errorText(crews.error, i18nT('privateCrews.crews.load_failed'))}
            askAgent
            actions={<Btn onClick={() => { void crews.refetch() }}>{i18nT('privateCrews.common.retry')}</Btn>}
          />
        ) : all.length === 0 ? (
          <EmptyState
            icon={<Ghost size={28} />}
            title={i18nT('privateCrews.crews.empty_title')}
            subtitle={i18nT('privateCrews.crews.empty_body')}
            action={<SendBtn onClick={() => setCreating(true)}><Plus className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.crews.new')}</SendBtn>}
          />
        ) : groups.length === 0 ? (
          <FilteredEmpty query={filter} onClear={() => setFilter('')} />
        ) : (
          groups.map(g => (
            <section key={g.key} className="mb-6" data-testid={`crews-group-${g.key}`}>
              <PanelSectionHeader label={g.label} count={g.crews.length} />
              <motion.div layout className={GRID}>
                {g.crews.map(c => (
                  <CrewCard
                    key={c.id}
                    crew={c}
                    profileName={profileNames.get(c.profile_id)}
                    busy={busy?.id === c.id ? busy.action : null}
                    onAction={a => { void run(c, a) }}
                  />
                ))}
              </motion.div>
            </section>
          ))
        )}
      </div>
      <CreateCrewDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={crew => {
          setCreating(false)
          client.setQueryData<Crew[]>(QK.crews, list => [crew, ...(list ?? [])])
          notify(i18nT('privateCrews.create.created', { name: crew.name }))
        }}
      />
      <ShareDialog crew={sharing} onClose={() => setSharing(null)} onChanged={() => { void refresh() }} />
      <RenameCrewDialog crew={renaming} onClose={() => setRenaming(null)} onSaved={c => { setRenaming(null); replace(c) }} />
      <RunAsDialog crew={runAs} onClose={() => setRunAs(null)} onSaved={(c, r) => { void runAsSaved(c, r) }} />
      {confirmDialog}
    </div>
  )
}
