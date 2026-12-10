/**
 * Audit log (administrators only): every sign-in, Crew change, share and
 * settings change the server recorded, newest first, a page at a time, read
 * as sentences: who did what, to which Crew or person, by name. The raw
 * action and ids stay one hover away for whoever needs to match them.
 */
import { useState } from 'react'
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { ScrollText } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { AuditEntry } from '../types'
import { ART, CardSkeletons, PortalEmpty, PortalPageHeader } from '../art'

const PAGE = 50

/** Every action the server writes to the log, and the catalog sentence it
 *  reads as (test_private_crews_audit_labels.py pins these against the
 *  server's audit calls). An action a newer server writes shows as recorded. */
export const ACTION_KEYS: Readonly<Record<string, string>> = {
  'account.create': 'privateCrews.auditAction.account_create',
  'account.reset': 'privateCrews.auditAction.account_reset',
  'auth.password_changed': 'privateCrews.auditAction.auth_password_changed',
  'auth.password_set': 'privateCrews.auditAction.auth_password_set',
  'auth.refused': 'privateCrews.auditAction.auth_refused',
  'auth.sign_in': 'privateCrews.auditAction.auth_sign_in',
  'auth.sign_out': 'privateCrews.auditAction.auth_sign_out',
  'connect.approve': 'privateCrews.auditAction.connect_approve',
  'connect.deny': 'privateCrews.auditAction.connect_deny',
  'connect.refused': 'privateCrews.auditAction.connect_refused',
  'crew.create': 'privateCrews.auditAction.crew_create',
  'crew.delete': 'privateCrews.auditAction.crew_delete',
  'crew.delete_failed': 'privateCrews.auditAction.crew_delete_failed',
  'crew.drained': 'privateCrews.auditAction.crew_drained',
  'crew.draining': 'privateCrews.auditAction.crew_draining',
  'crew.failed': 'privateCrews.auditAction.crew_failed',
  'crew.idle_stop': 'privateCrews.auditAction.crew_idle_stop',
  'crew.key_delivered': 'privateCrews.auditAction.crew_key_delivered',
  'crew.launch': 'privateCrews.auditAction.crew_launch',
  'crew.lease.release': 'privateCrews.auditAction.crew_lease_release',
  'crew.lease.start': 'privateCrews.auditAction.crew_lease_start',
  'crew.open': 'privateCrews.auditAction.crew_open',
  'crew.rename': 'privateCrews.auditAction.crew_rename',
  'crew.restart': 'privateCrews.auditAction.crew_restart',
  'crew.restarting': 'privateCrews.auditAction.crew_restarting',
  'crew.run_as': 'privateCrews.auditAction.crew_run_as',
  'crew.schedule_start': 'privateCrews.auditAction.crew_schedule_start',
  'crew.start': 'privateCrews.auditAction.crew_start',
  'crew.start_failed': 'privateCrews.auditAction.crew_start_failed',
  'crew.stop': 'privateCrews.auditAction.crew_stop',
  'crew.stopped': 'privateCrews.auditAction.crew_stopped',
  'crew.stopping': 'privateCrews.auditAction.crew_stopping',
  'crew.viewer.open': 'privateCrews.auditAction.crew_viewer_open',
  'member.kiro_key_removed': 'privateCrews.auditAction.member_kiro_key_removed',
  'member.kiro_key_set': 'privateCrews.auditAction.member_kiro_key_set',
  'member.role': 'privateCrews.auditAction.member_role',
  'member.status': 'privateCrews.auditAction.member_status',
  'runner.delete': 'privateCrews.auditAction.runner_delete',
  'runner.register': 'privateCrews.auditAction.runner_register',
  'runner.register_refused': 'privateCrews.auditAction.runner_register_refused',
  'runner.registration_token': 'privateCrews.auditAction.runner_registration_token',
  'runner.work_failed': 'privateCrews.auditAction.runner_work_failed',
  'runner.work_lost': 'privateCrews.auditAction.runner_work_lost',
  'settings.revert': 'privateCrews.auditAction.settings_revert',
  'settings.save': 'privateCrews.auditAction.settings_save',
  'settings.test': 'privateCrews.auditAction.settings_test',
  'setup.complete': 'privateCrews.auditAction.setup_complete',
  'setup.refused': 'privateCrews.auditAction.setup_refused',
  'share.add': 'privateCrews.auditAction.share_add',
  'share.claim': 'privateCrews.auditAction.share_claim',
  'share.remove': 'privateCrews.auditAction.share_remove',
  'token.create': 'privateCrews.auditAction.token_create',
  'token.delete': 'privateCrews.auditAction.token_delete',
}

/** The filter's categories: an action prefix the server matches. */
const CATEGORIES: { prefix: string; key: string }[] = [
  { prefix: '', key: 'privateCrews.audit.cat_all' },
  { prefix: 'auth.', key: 'privateCrews.audit.cat_auth' },
  { prefix: 'crew.', key: 'privateCrews.audit.cat_crew' },
  { prefix: 'share.', key: 'privateCrews.audit.cat_share' },
  { prefix: 'member.', key: 'privateCrews.audit.cat_member' },
  { prefix: 'runner.', key: 'privateCrews.audit.cat_runner' },
  { prefix: 'settings.', key: 'privateCrews.audit.cat_settings' },
  { prefix: 'token.', key: 'privateCrews.audit.cat_token' },
]

export function actionLabel(action: string): string {
  const key = ACTION_KEYS[action]
  return key ? i18nT(key) : action
}

type Tone = 'danger' | 'quiet' | 'accent'

function toneOf(action: string): Tone {
  if (action.endsWith('refused') || action.endsWith('failed') || action.endsWith('_lost') || action.includes('delete') || action.includes('remove')) return 'danger'
  if (action.startsWith('auth.')) return 'quiet'
  return 'accent'
}

const DOT: Record<Tone, string> = { danger: 'bg-danger', quiet: 'bg-muted', accent: 'bg-accent' }

/** A detail value that names a member, Crew or runner, by its name. */
function named(value: unknown, labels: Record<string, string>): string {
  if (typeof value === 'string') return labels[value] ?? value
  return JSON.stringify(value)
}

function AuditRow({ entry, labels, index }: { entry: AuditEntry; labels: Record<string, string>; index: number }) {
  const detail = entry.detail ? Object.entries(entry.detail) : []
  // A sign-in names its own actor as its target: said once.
  const target = entry.target && entry.target !== entry.actor ? labels[entry.target] ?? entry.target : ''
  const tone = toneOf(entry.action)
  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, delay: Math.min(index, 12) * 0.02 }}
      className="flex items-start gap-3"
      data-testid="audit-row"
    >
      <span aria-hidden="true" className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${DOT[tone]}`} />
      <div className="min-w-0 flex-1">
        <div className="text-[13px] text-text">
          <span className="font-semibold text-text-strong" title={entry.actor ?? undefined}>{entry.actor_label || entry.actor || i18nT('privateCrews.audit.system')}</span>
          {' '}
          <span className={tone === 'danger' ? 'text-danger-ink' : ''} title={entry.action} data-testid="audit-action">{actionLabel(entry.action)}</span>
          {target && (
            <>
              {' · '}
              <span className="font-medium text-text-strong" title={entry.target ?? undefined}>{target}</span>
            </>
          )}
        </div>
        {detail.length > 0 && (
          <div className="mt-0.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[12px] text-muted">
            {detail.map(([k, v]) => (
              <span key={k} className="min-w-0 max-w-full truncate" title={typeof v === 'string' ? v : JSON.stringify(v)}>
                <span className="text-muted-strong">{k.replace(/_/g, ' ')}</span> {named(v, labels)}
              </span>
            ))}
          </div>
        )}
      </div>
      <div className="shrink-0 text-right text-[12px] text-muted" title={when(entry.at)}>{ago(entry.at)}</div>
    </motion.div>
  )
}

export function AuditPage() {
  const [actor, setActor] = useState('')
  const [category, setCategory] = useState('')
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers, staleTime: 60_000 })
  const audit = useInfiniteQuery({
    queryKey: QK.audit(actor, category),
    queryFn: ({ pageParam }) => portalApi.audit(pageParam, PAGE, { actor, action: category }),
    initialPageParam: null as number | null,
    getNextPageParam: last => last.nextBefore ?? undefined,
  })
  const entries = audit.data?.pages.flatMap(p => p.entries) ?? []
  const labels = Object.assign({}, ...(audit.data?.pages.map(p => p.labels) ?? [])) as Record<string, string>
  const people = members.data ?? []
  const filtered = actor !== '' || category !== ''

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="audit-page">
      <PortalPageHeader art={ART.audit} icon={<ScrollText />} title={i18nT('privateCrews.audit.title')} subtitle={i18nT('privateCrews.audit.subtitle')} />
      <div className="px-4 md:px-6">
        <div className="mb-4 flex flex-wrap items-center gap-2" data-testid="audit-filters">
          <div className="min-w-0 flex-1 sm:max-w-[240px]">
            <SimpleSelect
              aria-label={i18nT('privateCrews.audit.filter_actor')}
              options={['', ...people.map(m => m.id)]}
              optionLabels={[i18nT('privateCrews.audit.anyone'), ...people.map(m => m.name || m.email)]}
              value={actor}
              onChange={setActor}
            />
          </div>
          <div className="min-w-0 flex-1 sm:max-w-[200px]">
            <SimpleSelect
              aria-label={i18nT('privateCrews.audit.filter_category')}
              options={CATEGORIES.map(c => c.prefix)}
              optionLabels={CATEGORIES.map(c => i18nT(c.key))}
              value={category}
              onChange={setCategory}
            />
          </div>
        </div>
        {audit.isPending ? <CardSkeletons count={4} /> : audit.isError && entries.length === 0 ? (
          <ErrorNotice message={errorText(audit.error, i18nT('privateCrews.audit.load_failed'))} noHandoffReason="the portal runs no agent" />
        ) : entries.length === 0 ? (
          <PortalEmpty
            art={ART.audit}
            icon={<ScrollText size={28} />}
            title={filtered ? i18nT('privateCrews.audit.empty_filtered') : i18nT('privateCrews.audit.empty')}
            action={filtered ? <Btn onClick={() => { setActor(''); setCategory('') }}>{i18nT('privateCrews.audit.clear_filters')}</Btn> : undefined}
          />
        ) : (
          <>
            <div data-settings-box="" className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-2.5 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
              {entries.map((e, i) => <AuditRow key={e.id} entry={e} labels={labels} index={i} />)}
            </div>
            {audit.isFetchNextPageError && <ErrorNotice message={errorText(audit.error, i18nT('privateCrews.audit.load_failed'))} className="mt-3" noHandoffReason="the portal runs no agent" />}
            {audit.hasNextPage && (
              <div className="mt-3 flex justify-center">
                <Btn busy={audit.isFetchingNextPage} onClick={() => { void audit.fetchNextPage() }} data-testid="audit-more">{i18nT('privateCrews.audit.more')}</Btn>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  )
}
