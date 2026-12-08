/**
 * Runners (administrators only): the machines that run Crews for a `runner`
 * sandbox profile, and the one-time registration that adds another.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { Plus, Server, Trash2 } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsField } from '../../components/settings'
import { Badge, Btn, IconButton, Input } from '../../components/ui'
import SegmentedControl from '../../components/SegmentedControl'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader, StatRow } from '../art'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { RegistrationToken, Runner } from '../types'

type Isolation = 'container' | 'process'

/** How a runner said it isolates the Crews it runs, when it said. */
function isolationOf(runner: Runner): Isolation | null {
  const agent = runner.info?.agent
  const value = agent && typeof agent === 'object' ? (agent as Record<string, unknown>).isolation : null
  return value === 'process' || value === 'container' ? value : null
}

function RunnerRow({ runner, onRemove }: { runner: Runner; onRemove: () => void }) {
  const load = runner.capacity > 0 ? Math.min(1, runner.load / runner.capacity) : 0
  const isolation = isolationOf(runner)
  return (
    <div className="flex items-center gap-3" data-testid="runner-row">
      <span className={`relative inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg ${runner.online ? 'bg-accent-subtle text-accent' : 'bg-bg-elevated text-muted'}`}>
        <Server size={16} aria-hidden="true" />
        <span
          role="status"
          aria-label={runner.online ? i18nT('privateCrews.runners.online') : i18nT('privateCrews.runners.offline')}
          className={`absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full ring-2 ring-card ${runner.online ? 'bg-ok' : 'bg-muted'}`}
        />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-[13px] font-semibold text-text-strong">{runner.name}</span>
          <Badge variant={runner.online ? 'ok' : 'muted'}>{runner.online ? i18nT('privateCrews.runners.online') : i18nT('privateCrews.runners.offline')}</Badge>
          {isolation && <Badge variant="aim" className="shrink-0" data-testid="runner-isolation">{isolation === 'process' ? i18nT('privateCrews.sandboxes.isolation_process') : i18nT('privateCrews.sandboxes.isolation_container')}</Badge>}
        </div>
        <div className="mt-1 flex flex-wrap items-center gap-1">
          {runner.labels.map(l => <Badge key={l} variant="muted">{l}</Badge>)}
          <span className="text-[12px] text-muted" title={when(runner.last_seen_at)}>
            {runner.last_seen_at ? i18nT('privateCrews.runners.seen', { when: ago(runner.last_seen_at) }) : i18nT('privateCrews.runners.never_seen')}
          </span>
        </div>
      </div>
      <div className="hidden w-36 shrink-0 sm:block">
        <div className="text-[12px] text-muted">{i18nT('privateCrews.runners.load', { used: fmtNumber(runner.load), capacity: fmtNumber(runner.capacity) })}</div>
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-bg-elevated" aria-hidden="true">
          <motion.div className="h-full rounded-full bg-accent" initial={{ width: 0 }} animate={{ width: `${Math.round(load * 100)}%` }} transition={{ duration: 0.5, ease: 'easeOut' }} />
        </div>
      </div>
      <IconButton aria-label={i18nT('privateCrews.runners.remove_named', { name: runner.name })} onClick={onRemove} className="mc-touch-hit">
        <Trash2 size={14} />
      </IconButton>
    </div>
  )
}

export function RunnersPage() {
  const client = useQueryClient()
  const runners = useQuery({ queryKey: QK.runners, queryFn: portalApi.listRunners, refetchInterval: 15_000 })
  const { confirm, confirmDialog } = useConfirm()
  const [adding, setAdding] = useState(false)
  const [labels, setLabels] = useState('')
  const [isolation, setIsolation] = useState<Isolation>('container')
  const [registration, setRegistration] = useState<RegistrationToken | null>(null)
  const register = useMutation({
    mutationFn: () => portalApi.createRegistrationToken(labels.split(',').map(l => l.trim()).filter(Boolean), isolation),
    onSuccess: setRegistration,
  })
  const remove = useMutation({
    mutationFn: (runner: Runner) => portalApi.removeRunner(runner.id),
    onSuccess: (_v, runner) => {
      void client.invalidateQueries({ queryKey: QK.runners })
      notify(i18nT('privateCrews.runners.removed', { name: runner.name }))
    },
  })
  const close = () => { setAdding(false); setRegistration(null); setLabels(''); setIsolation('container'); register.reset() }
  const askRemove = async (runner: Runner) => {
    const ok = await confirm({
      title: i18nT('privateCrews.runners.remove_title', { name: runner.name }),
      body: i18nT('privateCrews.runners.remove_body'),
      confirmLabel: i18nT('privateCrews.runners.remove'),
    })
    if (ok) remove.mutate(runner)
  }
  const all = runners.data ?? []

  const online = all.filter(r => r.online).length
  const capacity = all.reduce((n, r) => n + (r.online ? r.capacity : 0), 0)
  const used = all.reduce((n, r) => n + (r.online ? r.load : 0), 0)
  const addButton = <Btn primary onClick={() => setAdding(true)} data-testid="add-runner"><Plus className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.runners.add')}</Btn>

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="runners-page">
      <PortalPageHeader
        art={ART.runners}
        icon={<Server />}
        title={i18nT('privateCrews.runners.title')}
        subtitle={i18nT('privateCrews.runners.subtitle')}
        actions={all.length > 0 ? addButton : undefined}
      />
      <div className="px-4 md:px-6">
        {all.length > 0 && (
          <StatRow
            stats={[
              { label: i18nT('privateCrews.runners.stat_runners'), value: all.length },
              { label: i18nT('privateCrews.runners.online'), value: online, tone: online ? 'ok' : 'warn' },
              { label: i18nT('privateCrews.runners.stat_slots'), value: capacity, accent: true },
              { label: i18nT('privateCrews.runners.stat_in_use'), value: used },
            ]}
          />
        )}
        <ErrorNotice message={remove.isError ? errorText(remove.error, i18nT('privateCrews.runners.remove_failed')) : null} className="mb-3" noHandoffReason="the portal runs no agent" />
        {runners.isPending ? <CardSkeletons count={2} /> : runners.isError ? (
          <ErrorNotice message={errorText(runners.error, i18nT('privateCrews.runners.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : all.length === 0 ? (
          <PortalEmpty art={ART.runners} icon={<Server size={28} />} title={i18nT('privateCrews.runners.empty_title')} body={i18nT('privateCrews.runners.empty_body')} action={addButton} />
        ) : (
          <div data-settings-box="" className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
            {all.map(r => <RunnerRow key={r.id} runner={r} onRemove={() => { void askRemove(r) }} />)}
          </div>
        )}
      </div>
      <Modal
        open={adding}
        onClose={close}
        title={i18nT('privateCrews.runners.add')}
        maxWidth={600}
        footer={registration
          ? <Btn primary onClick={close}>{i18nT('privateCrews.common.done')}</Btn>
          : (
            <>
              <Btn onClick={close}>{i18nT('privateCrews.common.cancel')}</Btn>
              <Btn primary busy={register.isPending} onClick={() => register.mutate()} data-testid="create-registration">{i18nT('privateCrews.runners.create_command')}</Btn>
            </>
          )}
      >
        {registration ? (
          <div className="flex flex-col gap-3" data-testid="runner-registration">
            <p className="text-[13px] text-text">{i18nT('privateCrews.runners.command_hint')}</p>
            <CopyCommand><code>{registration.command}</code></CopyCommand>
            <StatusNotice message={i18nT('privateCrews.runners.command_once', { when: when(registration.expires_at) })} />
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            {/* No hand-off: the dialog holds the labels being typed. */}
            <ErrorNotice message={register.isError ? errorText(register.error, i18nT('privateCrews.runners.register_failed')) : null} noHandoffReason="unsaved runner labels" />
            <p className="text-[13px] text-muted">{i18nT('privateCrews.runners.add_hint')}</p>
            <SettingsField label={i18nT('privateCrews.sandboxes.isolation')} description={isolation === 'process' ? i18nT('privateCrews.runners.isolation_process_hint') : i18nT('privateCrews.runners.isolation_container_hint')}>
              <SegmentedControl<Isolation>
                layoutId="pcs-runner-isolation"
                collapse={false}
                value={isolation}
                onChange={setIsolation}
                ariaLabel={i18nT('privateCrews.sandboxes.isolation')}
                segments={[
                  { key: 'container', label: i18nT('privateCrews.sandboxes.isolation_container') },
                  { key: 'process', label: i18nT('privateCrews.sandboxes.isolation_process') },
                ]}
              />
            </SettingsField>
            <SettingsField label={i18nT('privateCrews.runners.labels')} description={i18nT('privateCrews.runners.labels_hint')} controlId="pcs-runner-labels">
              <Input id="pcs-runner-labels" value={labels} onChange={e => setLabels(e.target.value)} />
            </SettingsField>
          </div>
        )}
      </Modal>
      {confirmDialog}
    </div>
  )
}
