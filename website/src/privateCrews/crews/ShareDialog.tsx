/**
 * Share a team Crew: who already has it, and adding a person (from the
 * server's directory, or by email before they first sign in) or a group.
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AtSign, Link2, Plus, Users, X } from 'lucide-react'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import Clickable from '../../components/Clickable'
import { Btn, ContentSkeleton, IconButton, PanelSectionHeader, SearchInput } from '../../components/ui'
import { copyToClipboard } from '../../utils/clipboard'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { MemberInitials } from '../shell/AccountMenu'
import type { Crew, Share } from '../types'
import { crewLink } from './crewModel'

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

function useDebounced(value: string, delay = 200): string {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])
  return debounced
}

function ShareRow({ share, onRemove, busy }: { share: Share; onRemove: () => void; busy: boolean }) {
  const icon = share.grantee_type === 'group'
    ? <span className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-bg-elevated text-muted"><Users size={14} aria-hidden="true" /></span>
    : <MemberInitials member={{ email: share.grantee, name: share.label }} />
  return (
    <li className="flex items-center gap-3 py-2" data-testid="share-row">
      {icon}
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-medium text-text-strong">{share.label || share.grantee}</div>
        <div className="truncate text-[12px] text-muted">
          {share.grantee_type === 'group' ? i18nT('privateCrews.share.group') : share.grantee}
        </div>
      </div>
      <IconButton aria-label={i18nT('privateCrews.share.remove', { name: share.label || share.grantee })} onClick={onRemove} disabled={busy}>
        <X size={14} />
      </IconButton>
    </li>
  )
}

export function ShareDialog({ crew, onClose, onChanged }: { crew: Crew | null; onClose: () => void; onChanged: () => void }) {
  const client = useQueryClient()
  const crewId = crew?.id ?? ''
  const [query, setQuery] = useState('')
  const term = useDebounced(query.trim())
  const shares = useQuery({ queryKey: QK.shares(crewId), queryFn: () => portalApi.listShares(crewId), enabled: !!crew })
  const directory = useQuery({
    queryKey: ['pcs', 'directory', term],
    queryFn: ({ signal }) => portalApi.directory(term, signal),
    enabled: !!crew && term.length > 0,
    staleTime: 30_000,
  })
  useEffect(() => { if (!crew) setQuery('') }, [crew])
  const changed = () => {
    void client.invalidateQueries({ queryKey: QK.shares(crewId) })
    onChanged()
  }
  const add = useMutation({
    mutationFn: (grantee: Parameters<typeof portalApi.addShare>[1]) => portalApi.addShare(crewId, grantee),
    onSuccess: () => { setQuery(''); changed() },
  })
  const remove = useMutation({
    mutationFn: (share: Share) => portalApi.removeShare(crewId, share.id),
    onSuccess: changed,
  })
  const taken = new Set((shares.data ?? []).map(s => s.grantee))
  const members = (directory.data?.members ?? []).filter(m => !taken.has(m.id) && !taken.has(m.email))
  const groups = (directory.data?.groups ?? []).filter(g => !taken.has(g))
  const byEmail = EMAIL.test(term) && !members.some(m => m.email.toLowerCase() === term.toLowerCase()) && !taken.has(term.toLowerCase())
  const copyLink = async () => {
    if (!crew) return
    notify(await copyToClipboard(crewLink(crew)) ? i18nT('privateCrews.share.link_copied') : i18nT('privateCrews.share.link_copy_failed'))
  }
  const failure = add.error ?? remove.error

  return (
    <Modal
      open={!!crew}
      onClose={onClose}
      title={i18nT('privateCrews.share.title', { name: crew?.name ?? '' })}
      maxWidth={520}
      footer={(
        <>
          <Btn onClick={() => { void copyLink() }} className="mr-auto">
            <Link2 className="lucide-inline" aria-hidden="true" />
            {i18nT('privateCrews.share.copy_link')}
          </Btn>
          <Btn primary onClick={onClose}>{i18nT('privateCrews.common.done')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-3" data-testid="share-dialog">
        <p className="text-[13px] text-muted">{i18nT('privateCrews.share.hint')}</p>
        <SearchInput
          value={query}
          onChange={e => setQuery(e.target.value)}
          placeholder={i18nT('privateCrews.share.search_placeholder')}
          aria-label={i18nT('privateCrews.share.search_placeholder')}
          autoFocus
        />
        {term && (
          <ul className="flex max-h-56 flex-col overflow-y-auto rounded-lg border border-border" data-testid="share-suggestions">
            {members.map(m => (
              <li key={m.id}>
                <Clickable onClick={() => add.mutate({ member_id: m.id })} className="flex items-center gap-3 px-3 py-2 hover:bg-bg-hover focus-ring">
                  <MemberInitials member={m} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] text-text-strong">{m.name || m.email}</div>
                    <div className="truncate text-[12px] text-muted">{m.email}</div>
                  </div>
                  <Plus size={14} className="text-muted" aria-hidden="true" />
                </Clickable>
              </li>
            ))}
            {groups.map(g => (
              <li key={`g:${g}`}>
                <Clickable onClick={() => add.mutate({ group: g })} className="flex items-center gap-3 px-3 py-2 hover:bg-bg-hover focus-ring">
                  <span className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-bg-elevated text-muted"><Users size={14} aria-hidden="true" /></span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[13px] text-text-strong">{g}</div>
                    <div className="truncate text-[12px] text-muted">{i18nT('privateCrews.share.group')}</div>
                  </div>
                  <Plus size={14} className="text-muted" aria-hidden="true" />
                </Clickable>
              </li>
            ))}
            {byEmail && (
              <li>
                <Clickable onClick={() => add.mutate({ email: term.toLowerCase() })} className="flex items-center gap-3 px-3 py-2 hover:bg-bg-hover focus-ring">
                  <span className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-bg-elevated text-muted"><AtSign size={14} aria-hidden="true" /></span>
                  <div className="min-w-0 flex-1 truncate text-[13px] text-text-strong">{i18nT('privateCrews.share.invite_email', { email: term })}</div>
                  <Plus size={14} className="text-muted" aria-hidden="true" />
                </Clickable>
              </li>
            )}
            {!directory.isPending && members.length === 0 && groups.length === 0 && !byEmail && (
              <li className="px-3 py-2 text-[13px] text-muted">{i18nT('privateCrews.share.no_match')}</li>
            )}
          </ul>
        )}
        <ErrorNotice message={failure ? errorText(failure, i18nT('privateCrews.share.failed')) : null} askAgent />
        <PanelSectionHeader label={i18nT('privateCrews.share.people_with_access')} count={shares.data?.length} />
        {shares.isPending ? <ContentSkeleton rows={2} /> : shares.isError ? (
          <ErrorNotice message={errorText(shares.error, i18nT('privateCrews.share.load_failed'))} askAgent />
        ) : (shares.data?.length ?? 0) === 0 ? (
          <p className="text-[13px] text-muted">{i18nT('privateCrews.share.none')}</p>
        ) : (
          <ul className="divide-y divide-border">
            {shares.data!.map(s => <ShareRow key={s.id} share={s} busy={remove.isPending} onRemove={() => remove.mutate(s)} />)}
          </ul>
        )}
      </div>
    </Modal>
  )
}
