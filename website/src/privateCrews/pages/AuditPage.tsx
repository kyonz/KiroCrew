/**
 * Audit log (administrators only): every sign-in, Crew change, share and
 * settings change the server recorded, newest first, a page at a time.
 */
import { useInfiniteQuery } from '@tanstack/react-query'
import { ScrollText } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, ContentSkeleton, EmptyState, PageHeader } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { AuditEntry } from '../types'

const PAGE = 50

/** The entry's detail as `key=value` pairs: data, shown verbatim. */
function detailText(detail: AuditEntry['detail']): string {
  if (!detail) return ''
  return Object.entries(detail)
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
    .join('  ')
}

function tone(action: string): string {
  if (action.endsWith('.refused') || action.endsWith('.failed') || action.includes('delete') || action.includes('remove')) return 'text-danger-ink'
  if (action.startsWith('auth.')) return 'text-muted'
  return 'text-accent'
}

function AuditRow({ entry }: { entry: AuditEntry }) {
  const detail = detailText(entry.detail)
  return (
    <div className="flex flex-col gap-1 sm:flex-row sm:items-baseline sm:gap-4" data-testid="audit-row">
      <div className="w-32 shrink-0 text-[12px] text-muted" title={when(entry.at)}>{ago(entry.at)}</div>
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2">
          <span className="truncate text-[13px] font-semibold text-text-strong">{entry.actor_label || entry.actor || i18nT('privateCrews.audit.system')}</span>
          <code className={`font-mono text-[12px] ${tone(entry.action)}`}>{entry.action}</code>
          {entry.target && <code className="truncate font-mono text-[12px] text-muted">{entry.target}</code>}
        </div>
        {detail && <div className="mt-0.5 truncate font-mono text-[12px] text-muted" title={detail}>{detail}</div>}
      </div>
    </div>
  )
}

export function AuditPage() {
  const audit = useInfiniteQuery({
    queryKey: QK.audit,
    queryFn: ({ pageParam }) => portalApi.audit(pageParam, PAGE),
    initialPageParam: null as number | null,
    getNextPageParam: last => last.nextBefore ?? undefined,
  })
  const entries = audit.data?.pages.flatMap(p => p.entries) ?? []
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="audit-page">
      <PageHeader title={i18nT('privateCrews.audit.title')} subtitle={i18nT('privateCrews.audit.subtitle')} />
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-8 sm:px-6">
        {audit.isPending ? <ContentSkeleton rows={8} /> : audit.isError && entries.length === 0 ? (
          <ErrorNotice message={errorText(audit.error, i18nT('privateCrews.audit.load_failed'))} askAgent />
        ) : entries.length === 0 ? (
          <EmptyState icon={<ScrollText size={28} />} title={i18nT('privateCrews.audit.empty')} />
        ) : (
          <>
            <div data-settings-box="" className="overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-2.5 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
              {entries.map(e => <AuditRow key={e.id} entry={e} />)}
            </div>
            {audit.isFetchNextPageError && <ErrorNotice message={errorText(audit.error, i18nT('privateCrews.audit.load_failed'))} className="mt-3" askAgent />}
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
