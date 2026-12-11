import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { Layers, Plus, Trash2 } from 'lucide-react'

import {
  api,
  type RunnerPlan,
  type RunnerPool,
  type RunnerProfile,
  type RunnerRule,
  type RunnersOverview,
  type RunnerStrategy,
} from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn, Checkbox, Input, PanelSectionHeader } from '../../components/ui'
import { fmtNumber } from '../../i18n/format'

/** Mirrors STRATEGIES in runner_pools/catalog.py. */
const STRATEGIES: RunnerStrategy[] = ['least_loaded', 'first_free', 'round_robin', 'weighted']
const RUNNERS_QUERY_KEY = ['runners'] as const
/** Live load moves as chats start and end elsewhere. */
const RUNNERS_POLL_MS = 15_000

type ProfileDraft = Omit<RunnerProfile, 'owner' | 'mine'> & { shared: boolean; isNew: boolean }

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err)
}

function strategyLabel(t: (key: string) => string, strategy: RunnerStrategy): string {
  switch (strategy) {
    case 'first_free': return t('sessionEnvironments.runners.strategy.first_free')
    case 'round_robin': return t('sessionEnvironments.runners.strategy.round_robin')
    case 'weighted': return t('sessionEnvironments.runners.strategy.weighted')
    default: return t('sessionEnvironments.runners.strategy.least_loaded')
  }
}

function LoadBar({ load, capacity }: { load: number; capacity: number }) {
  const { t } = useTranslation()
  const ratio = capacity > 0 ? Math.min(1, load / capacity) : 0
  return (
    <div className="flex items-center gap-2 text-sm text-muted" data-testid="runner-load">
      <div className="h-1.5 w-24 overflow-hidden rounded bg-bg-hover" aria-hidden="true">
        <div className="h-full bg-accent" style={{ width: `${Math.round(ratio * 100)}%` }} />
      </div>
      <span>{t('sessionEnvironments.runners.load', { load: fmtNumber(load), capacity: fmtNumber(capacity) })}</span>
    </div>
  )
}

function PlanSteps({ plan }: { plan: RunnerPlan }) {
  const { t } = useTranslation()
  return (
    <ol className="mt-2 space-y-1 text-sm" data-testid="runner-plan">
      {plan.steps.map(step => {
        const values = { rule: fmtNumber(step.rule + 1), pool: step.pool, runner: step.runner }
        let text: string
        switch (step.outcome) {
          case 'placed': text = t('sessionEnvironments.runners.outcome.placed', values); break
          case 'pool_missing': text = t('sessionEnvironments.runners.outcome.pool_missing', values); break
          case 'not_member': text = t('sessionEnvironments.runners.outcome.not_member', values); break
          case 'person_cap': text = t('sessionEnvironments.runners.outcome.person_cap', values); break
          case 'spill': text = t('sessionEnvironments.runners.outcome.spill', values); break
          case 'no_environment': text = t('sessionEnvironments.runners.outcome.no_environment', values); break
          default: text = t('sessionEnvironments.runners.outcome.pool_full', values)
        }
        return <li key={step.rule}>{text}</li>
      })}
      {!plan.placed && <li className="text-danger">{t('sessionEnvironments.runners.outcome.none')}</li>}
    </ol>
  )
}

function PoolsEditor({ overview, onSaved }: { overview: RunnersOverview; onSaved: (o: RunnersOverview) => void }) {
  const { t } = useTranslation()
  const [draft, setDraft] = useState<RunnerPool[]>(() => overview.pools ?? [])
  const [defaultProfile, setDefaultProfile] = useState(overview.default_profile ?? '')
  const environments = (overview.environments ?? []).map(e => e.id)
  const shared = (overview.profiles ?? []).filter(p => !p.owner)
  const live = new Map((overview.pools ?? []).map(p => [p.id, p]))
  const save = useMutation({
    mutationFn: () => api.saveRunnerPools(
      draft.map(p => ({
        id: p.id, name: p.name, description: p.description, max_per_person: p.max_per_person, members: p.members,
        runners: p.runners.map(r => ({ profile: r.profile, capacity: r.capacity, weight: r.weight })),
      })),
      defaultProfile,
    ),
    onSuccess: onSaved,
  })
  const update = (index: number, change: Partial<RunnerPool>) =>
    setDraft(pools => pools.map((p, i) => (i === index ? { ...p, ...change } : p)))
  return (
    <section className="space-y-3">
      <PanelSectionHeader label={t('sessionEnvironments.runners.pools')} count={draft.length} />
      {draft.map((pool, index) => {
        const current = live.get(pool.id)
        return (
          <div key={index} className="space-y-2 rounded border border-border p-3" data-testid="runner-pool">
            <div className="flex flex-wrap items-center gap-2">
              <Input aria-label={t('sessionEnvironments.runners.poolId')} placeholder={t('sessionEnvironments.runners.poolId')} value={pool.id} onChange={e => update(index, { id: e.target.value })} />
              <Input aria-label={t('sessionEnvironments.runners.name')} placeholder={t('sessionEnvironments.runners.name')} value={pool.name} onChange={e => update(index, { name: e.target.value })} />
              {current && <LoadBar load={current.load ?? 0} capacity={current.capacity ?? 0} />}
              <Btn aria-label={t('sessionEnvironments.runners.remove')} onClick={() => setDraft(pools => pools.filter((_, i) => i !== index))}>
                <Trash2 size={14} />
              </Btn>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-2 text-sm">
                {t('sessionEnvironments.runners.maxPerPerson')}
                <Input type="number" min={0} className="w-20" value={pool.max_per_person} onChange={e => update(index, { max_per_person: Number(e.target.value) || 0 })} />
              </label>
              <label className="flex flex-1 items-center gap-2 text-sm">
                {t('sessionEnvironments.runners.members')}
                <Input
                  className="flex-1"
                  placeholder={t('sessionEnvironments.runners.everyone')}
                  value={pool.members.join(', ')}
                  onChange={e => update(index, { members: e.target.value.split(',').map(m => m.trim()).filter(Boolean) })}
                />
              </label>
            </div>
            {pool.runners.map((runner, r) => {
              const liveRunner = current?.runners.find(x => x.profile === runner.profile)
              const setRunner = (change: Partial<typeof runner>) =>
                update(index, { runners: pool.runners.map((x, i) => (i === r ? { ...x, ...change } : x)) })
              return (
                <div key={r} className="flex flex-wrap items-center gap-2 pl-4" data-testid="runner-row">
                  <SimpleSelect
                    aria-label={t('sessionEnvironments.runners.environment')}
                    options={environments}
                    value={runner.profile}
                    onChange={profile => setRunner({ profile })}
                  />
                  <label className="flex items-center gap-1 text-sm">
                    {t('sessionEnvironments.runners.capacity')}
                    <Input type="number" min={1} className="w-16" value={runner.capacity} onChange={e => setRunner({ capacity: Number(e.target.value) || 1 })} />
                  </label>
                  <label className="flex items-center gap-1 text-sm">
                    {t('sessionEnvironments.runners.weight')}
                    <Input type="number" min={1} className="w-16" value={runner.weight} onChange={e => setRunner({ weight: Number(e.target.value) || 1 })} />
                  </label>
                  {liveRunner && <LoadBar load={liveRunner.load ?? 0} capacity={runner.capacity} />}
                  <Btn aria-label={t('sessionEnvironments.runners.remove')} onClick={() => update(index, { runners: pool.runners.filter((_, i) => i !== r) })}>
                    <Trash2 size={14} />
                  </Btn>
                </div>
              )
            })}
            <Btn
              disabled={environments.length === 0}
              onClick={() => update(index, { runners: [...pool.runners, { profile: environments[0] ?? '', capacity: 1, weight: 1 }] })}
            >
              <Plus size={14} className="lucide-inline" /> {t('sessionEnvironments.runners.addRunner')}
            </Btn>
          </div>
        )
      })}
      <div className="flex flex-wrap items-center gap-2">
        <Btn onClick={() => setDraft(pools => [...pools, { id: '', name: '', description: '', runners: [], max_per_person: 0, members: [] }])}>
          <Plus size={14} className="lucide-inline" /> {t('sessionEnvironments.runners.addPool')}
        </Btn>
        <label className="flex items-center gap-2 text-sm">
          {t('sessionEnvironments.runners.defaultProfile')}
          <SimpleSelect
            aria-label={t('sessionEnvironments.runners.defaultProfile')}
            options={['', ...shared.map(p => p.id)]}
            optionLabels={[t('sessionEnvironments.runners.none'), ...shared.map(p => p.name)]}
            value={defaultProfile}
            onChange={setDefaultProfile}
          />
        </label>
        <Btn primary busy={save.isPending} onClick={() => save.mutate()}>{t('sessionEnvironments.runners.savePools')}</Btn>
      </div>
      {/* No hand-off: the unsaved pool draft above would be lost. */}
      {save.error && <ErrorNotice message={errorText(save.error)} />}
    </section>
  )
}

function toDraft(profile: RunnerProfile): ProfileDraft {
  return {
    id: profile.id, name: profile.name, description: profile.description, rules: profile.rules,
    when_full: profile.when_full, wait_secs: profile.wait_secs, shared: !profile.owner, isNew: false,
  }
}

function ProfileEditor({ draft, pools, onChange, onSaved }: {
  draft: ProfileDraft
  pools: RunnerPool[]
  onChange: (d: ProfileDraft) => void
  onSaved: (o: RunnersOverview) => void
}) {
  const { t } = useTranslation()
  const [plan, setPlan] = useState<RunnerPlan | null>(null)
  const poolIds = pools.map(p => p.id)
  const save = useMutation({
    mutationFn: () => api.saveRunnerProfile(
      { id: draft.id, name: draft.name, description: draft.description, rules: draft.rules, when_full: draft.when_full, wait_secs: draft.wait_secs },
      draft.shared,
    ),
    onSuccess: o => { onSaved(o); onChange({ ...draft, isNew: false }) },
  })
  const remove = useMutation({ mutationFn: () => api.deleteRunnerProfile(draft.id), onSuccess: onSaved })
  const preview = useMutation({ mutationFn: () => api.runnerPlan(draft.id), onSuccess: setPlan })
  const setRule = (index: number, change: Partial<RunnerRule>) =>
    onChange({ ...draft, rules: draft.rules.map((r, i) => (i === index ? { ...r, ...change } : r)) })
  return (
    <div className="space-y-2 rounded border border-border p-3" data-testid="runner-profile">
      <div className="flex flex-wrap items-center gap-2">
        <Input aria-label={t('sessionEnvironments.runners.profileId')} placeholder={t('sessionEnvironments.runners.profileId')} value={draft.id} disabled={!draft.isNew} onChange={e => onChange({ ...draft, id: e.target.value })} />
        <Input aria-label={t('sessionEnvironments.runners.name')} placeholder={t('sessionEnvironments.runners.name')} value={draft.name} onChange={e => onChange({ ...draft, name: e.target.value })} />
        <label className="flex items-center gap-1 text-sm">
          <Checkbox checked={draft.shared} onChange={e => onChange({ ...draft, shared: e.target.checked })} />
          {t('sessionEnvironments.runners.shared')}
        </label>
      </div>
      {draft.rules.map((rule, index) => (
        <div key={index} className="flex flex-wrap items-center gap-2 pl-4" data-testid="runner-rule">
          <span className="text-sm text-muted">{t('sessionEnvironments.runners.ruleNumber', { n: fmtNumber(index + 1) })}</span>
          <SimpleSelect aria-label={t('sessionEnvironments.runners.pool')} options={poolIds} value={rule.pool} onChange={pool => setRule(index, { pool })} />
          <SimpleSelect
            aria-label={t('sessionEnvironments.runners.balancing')}
            options={STRATEGIES}
            optionLabels={STRATEGIES.map(s => strategyLabel(t, s))}
            value={rule.strategy}
            onChange={strategy => setRule(index, { strategy: strategy as RunnerStrategy })}
          />
          <label className="flex items-center gap-1 text-sm">
            {t('sessionEnvironments.runners.spillAt')}
            <Input type="number" min={1} max={100} className="w-16" value={rule.spill_at} onChange={e => setRule(index, { spill_at: Number(e.target.value) || 100 })} />
          </label>
          <Btn aria-label={t('sessionEnvironments.runners.remove')} onClick={() => onChange({ ...draft, rules: draft.rules.filter((_, i) => i !== index) })}>
            <Trash2 size={14} />
          </Btn>
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-2">
        <Btn disabled={poolIds.length === 0} onClick={() => onChange({ ...draft, rules: [...draft.rules, { pool: poolIds[0] ?? '', strategy: 'least_loaded', spill_at: 100 }] })}>
          <Plus size={14} className="lucide-inline" /> {t('sessionEnvironments.runners.addRule')}
        </Btn>
        <label className="flex items-center gap-2 text-sm">
          {t('sessionEnvironments.runners.whenFull')}
          <SimpleSelect
            aria-label={t('sessionEnvironments.runners.whenFull')}
            options={['fail', 'wait']}
            optionLabels={[t('sessionEnvironments.runners.whenFullFail'), t('sessionEnvironments.runners.whenFullWait')]}
            value={draft.when_full}
            onChange={v => onChange({ ...draft, when_full: v === 'wait' ? 'wait' : 'fail', wait_secs: v === 'wait' ? draft.wait_secs || 120 : 0 })}
          />
        </label>
        {draft.when_full === 'wait' && (
          <label className="flex items-center gap-1 text-sm">
            {t('sessionEnvironments.runners.waitSecs')}
            <Input type="number" min={1} max={1800} className="w-20" value={draft.wait_secs} onChange={e => onChange({ ...draft, wait_secs: Number(e.target.value) || 1 })} />
          </label>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Btn primary busy={save.isPending} onClick={() => save.mutate()}>{t('sessionEnvironments.runners.saveProfile')}</Btn>
        {!draft.isNew && <Btn busy={preview.isPending} onClick={() => preview.mutate()}>{t('sessionEnvironments.runners.preview')}</Btn>}
        {!draft.isNew && <Btn danger busy={remove.isPending} onClick={() => remove.mutate()}>{t('sessionEnvironments.runners.deleteProfile')}</Btn>}
      </div>
      {plan && <PlanSteps plan={plan} />}
      {/* No hand-off: the unsaved profile draft above would be lost. */}
      {save.error && <ErrorNotice message={errorText(save.error)} />}
      {remove.error && <ErrorNotice message={errorText(remove.error)} />}
      {preview.error && <ErrorNotice message={errorText(preview.error)} />}
    </div>
  )
}

/** Settings > Session Environments > Runner pools: shared pools of environments,
 *  the runner profiles that balance and fall back across them, and live leases. */
export function RunnerPoolsCard() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { data, error, isLoading } = useQuery({ queryKey: RUNNERS_QUERY_KEY, queryFn: api.runners, refetchInterval: RUNNERS_POLL_MS })
  const [drafts, setDrafts] = useState<Record<string, ProfileDraft>>({})
  const [added, setAdded] = useState<ProfileDraft[]>([])
  const onSaved = (overview: RunnersOverview) => {
    queryClient.setQueryData(RUNNERS_QUERY_KEY, overview)
    setAdded([])
  }
  if (isLoading) return null
  if (error) return <ErrorNotice message={t('sessionEnvironments.runners.loadError')} askAgent />
  if (!data?.enabled) return <p className="text-sm text-muted">{t('sessionEnvironments.runners.off')}</p>
  const pools = data.pools ?? []
  const leases = data.leases ?? []
  return (
    <div className="space-y-6" data-testid="runner-pools-card">
      <h3 className="flex items-center gap-2 text-base font-semibold">
        <Layers size={16} aria-hidden="true" /> {t('sessionEnvironments.runners.title')}
      </h3>
      <PoolsEditor key={JSON.stringify(pools.map(p => p.id))} overview={data} onSaved={onSaved} />
      <section className="space-y-3">
        <PanelSectionHeader label={t('sessionEnvironments.runners.profiles')} count={(data.profiles ?? []).length} />
        {(data.profiles ?? []).filter(p => !p.owner || p.mine).map(profile => (
          <ProfileEditor
            key={profile.id}
            draft={drafts[profile.id] ?? toDraft(profile)}
            pools={pools}
            onChange={d => setDrafts(all => ({ ...all, [profile.id]: d }))}
            onSaved={onSaved}
          />
        ))}
        {added.map((draft, index) => (
          <ProfileEditor
            key={`new-${index}`}
            draft={draft}
            pools={pools}
            onChange={d => setAdded(all => all.map((x, i) => (i === index ? d : x)))}
            onSaved={onSaved}
          />
        ))}
        <Btn onClick={() => setAdded(all => [...all, { id: '', name: '', description: '', rules: [], when_full: 'fail', wait_secs: 0, shared: false, isNew: true }])}>
          <Plus size={14} className="lucide-inline" /> {t('sessionEnvironments.runners.addProfile')}
        </Btn>
      </section>
      <section className="space-y-2">
        <PanelSectionHeader label={t('sessionEnvironments.runners.leases')} count={leases.length} />
        {leases.length === 0
          ? <p className="text-sm text-muted">{t('sessionEnvironments.runners.leasesNone')}</p>
          : (
            <ul className="space-y-1 text-sm" data-testid="runner-leases">
              {leases.map(lease => (
                <li key={lease.session_key}>
                  {t('sessionEnvironments.runners.leaseRow', { runner: lease.runner, pool: lease.pool, person: lease.person || t('sessionEnvironments.runners.nobody') })}
                </li>
              ))}
            </ul>
          )}
      </section>
    </div>
  )
}
