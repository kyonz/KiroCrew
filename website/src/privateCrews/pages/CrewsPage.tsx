/**
 * Crews: the person's own Crews, the Crews shared with them, and (for an
 * administrator) everyone else's, as the dashboard's Crews roster draws them.
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AnimatePresence, motion } from 'framer-motion'
import { Ghost, Plus, X } from 'lucide-react'
import { FirstRunConfetti } from '../../components/FirstRunConfetti'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn, FilteredEmpty, IconButton, PanelSectionHeader, SearchInput } from '../../components/ui'
import { copyToClipboard } from '../../utils/clipboard'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../../utils/safeStorage'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader, StatRow } from '../art'
import type { Crew, Member } from '../types'
import { CrewCard, type CrewAction } from '../crews/CrewCard'
import { CreateCrewDialog, RenameCrewDialog, RunAsDialog } from '../crews/CrewDialogs'
import { ShareDialog } from '../crews/ShareDialog'
import { PopupBlocked, TRANSITIONAL, claimFirstRunning, crewLink, isUp, openCrewInBrowser, sharedWithViewer } from '../crews/crewModel'
import { FIRST_RUN_KEY } from './SetupPage'
import { SETUP_DISMISSED_KEY, SetupChecklist, useSetupSteps } from './SetupChecklist'

// Never wider than the page: a 320px phone has 288px for a card, under the 300px floor.
export const CREW_GRID = 'grid gap-3 [grid-template-columns:repeat(auto-fill,minmax(min(300px,100%),1fr))]'

/**
 * A Crew of the person's own came up for the first time: the dashboard's
 * first-run ghost with its burst of confetti, centred so the burst has room
 * on either side at any width.
 */
function Celebration({ title, body, onDismiss }: { title: string; body: string; onDismiss: () => void }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -8 }}
      className="relative mb-5 flex flex-col items-center gap-2 rounded-xl border border-accent-subtle bg-card px-4 pb-4 pt-5 text-center"
      role="status"
      data-testid="crews-celebration"
    >
      <FirstRunConfetti />
      <div className="text-base font-semibold text-text-strong">{title}</div>
      <div className="text-[13px] text-muted">{body}</div>
      <span className="absolute right-2 top-2">
        <IconButton aria-label={i18nT('privateCrews.common.dismiss')} onClick={onDismiss} className="mc-touch-hit"><X size={14} /></IconButton>
      </span>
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
  const [setupDismissed, setSetupDismissed] = useState(() => safeGetItem(SETUP_DISMISSED_KEY) === '1')
  const [celebrate, setCelebrate] = useState<Crew | null>(null)
  const admin = member.role === 'admin'
  const steps = useSetupSteps(crews.data?.length ?? 0, () => setCreating(true))
  const showSetup = admin && !setupDismissed && steps !== null && steps.some(s => !s.done)
  const dismissSetup = () => {
    safeRemoveItem(FIRST_RUN_KEY)
    safeSetItem(SETUP_DISMISSED_KEY, '1')
    setWelcome(false)
    setSetupDismissed(true)
  }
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
    { key: 'shared', label: i18nT('privateCrews.crews.group_shared'), crews: shown.filter(sharedWithViewer) },
    { key: 'admin', label: i18nT('privateCrews.crews.group_admin'), crews: shown.filter(c => c.access === 'admin' && !sharedWithViewer(c)) },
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
      } else if (action === 'start') {
        // The card says Starting the moment it is pressed; the answer replaces it.
        replace({ ...crew, state: 'starting', state_detail: '' })
        replace(await portalApi.startCrew(crew.id))
      }
      else if (action === 'stop') replace(await portalApi.stopCrew(crew.id))
      else if (action === 'restart') replace(await portalApi.restartCrew(crew.id))
      else if (action === 'delete') {
        await portalApi.deleteCrew(crew.id)
        client.setQueryData<Crew[]>(QK.crews, list => (list ?? []).filter(c => c.id !== crew.id))
        notify(i18nT('privateCrews.crew.deleted', { name: crew.name }))
      }
    } catch (err) {
      if (action === 'start') replace(crew)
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

  const noProfiles = profiles.isSuccess && profiles.data.profiles.length === 0
  const running = all.filter(isUp).length
  const newCrew = (
    <Btn
      primary
      onClick={() => setCreating(true)}
      disabled={noProfiles}
      title={noProfiles ? i18nT('privateCrews.crews.no_profiles') : undefined}
      data-testid="new-crew"
      className="shrink-0"
    >
      <Plus className="lucide-inline" aria-hidden="true" />
      {i18nT('privateCrews.crews.new')}
    </Btn>
  )

  return (
    // One scroller for the whole page, header included: the celebration's
    // confetti then flies over the header instead of being cut at its edge.
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="crews-page">
      <PortalPageHeader
        art={ART.crews}
        icon={<Ghost />}
        title={i18nT('privateCrews.crews.title')}
        subtitle={i18nT('privateCrews.crews.subtitle')}
        actions={newCrew}
      />
      <div className="px-4 md:px-6">
        <AnimatePresence>
          {showSetup && steps && (
            <SetupChecklist key="setup" steps={steps} celebrate={welcome} onDismiss={dismissSetup} />
          )}
          {celebrate && !(showSetup && welcome) && (
            <Celebration
              key="first-running"
              title={i18nT('privateCrews.crews.first_up_title', { name: celebrate.name })}
              body={i18nT('privateCrews.crews.first_up_body')}
              onDismiss={() => setCelebrate(null)}
            />
          )}
        </AnimatePresence>
        {all.length > 0 && (
          <StatRow
            stats={[
              { label: i18nT('privateCrews.crews.stat_total'), value: all.length },
              { label: i18nT('privateCrews.crews.stat_running'), value: running, tone: running ? 'ok' : undefined },
              { label: i18nT('privateCrews.crews.stat_shared_by_you'), value: all.filter(c => c.access === 'owner' && (c.share_count ?? 0) > 0).length },
              { label: i18nT('privateCrews.crews.stat_shared'), value: all.filter(sharedWithViewer).length, accent: true },
            ]}
          />
        )}
        {all.length > 0 && (
          <div className="mb-4 flex items-center gap-2">
            <SearchInput
              className="min-w-0 flex-1 sm:max-w-[280px]"
              placeholder={i18nT('privateCrews.crews.filter')}
              aria-label={i18nT('privateCrews.crews.filter')}
              value={filter}
              onChange={e => setFilter(e.target.value)}
            />
          </div>
        )}
        {noProfiles && !admin && <ErrorNotice variant="inline" impact="partial" message={i18nT('privateCrews.crews.no_profiles')} className="mb-3" noHandoffReason="the portal runs no agent" />}
        <ErrorNotice message={actionError} onDismiss={() => setActionError('')} className="mb-3" noHandoffReason="the portal runs no agent" />
        {crews.isPending ? <CardSkeletons count={3} grid /> : crews.isError ? (
          <ErrorNotice
            message={errorText(crews.error, i18nT('privateCrews.crews.load_failed'))}
            noHandoffReason="the portal runs no agent"
            actions={<Btn onClick={() => { void crews.refetch() }}>{i18nT('privateCrews.common.retry')}</Btn>}
          />
        ) : all.length === 0 ? (
          showSetup ? null : (
            <PortalEmpty
              art={ART.crews}
              icon={<Ghost size={28} />}
              title={i18nT('privateCrews.crews.empty_title')}
              body={i18nT('privateCrews.crews.empty_body')}
              action={newCrew}
            />
          )
        ) : groups.length === 0 ? (
          <FilteredEmpty query={filter} onClear={() => setFilter('')} />
        ) : (
          groups.map(g => (
            <section key={g.key} className="mb-6" data-testid={`crews-group-${g.key}`}>
              <PanelSectionHeader label={g.label} count={g.crews.length} />
              <motion.div layout className={CREW_GRID}>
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
