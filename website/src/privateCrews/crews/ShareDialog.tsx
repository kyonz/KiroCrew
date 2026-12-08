/**
 * Share a Crew: who already has it, and adding a person (from the server's
 * directory, or by email before they first sign in) or a group. A Crew holding
 * its owner's own credentials is shared only once the owner confirms that
 * teammates' agents could reach them (`ShareWarning`).
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AtSign, Link2, Plus, Users, X } from 'lucide-react'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import { Badge, Btn, ContentSkeleton, IconButton, PanelSectionHeader, SearchInput } from '../../components/ui'
import { copyToClipboard } from '../../utils/clipboard'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { MemberInitials } from '../shell/AccountMenu'
import type { Crew, Share } from '../types'
import { crewLink } from './crewModel'
import { ShareWarning, unconfirmedCredentials } from './ShareWarning'

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

function useDebounced(value: string, delay = 200): string {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay)
    return () => window.clearTimeout(timer)
  }, [value, delay])
  return debounced
}

const GROUP_ICON = <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-bg-elevated text-muted"><Users size={14} aria-hidden="true" /></span>
const EMAIL_ICON = <span className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-bg-elevated text-muted"><AtSign size={14} aria-hidden="true" /></span>

/** Who a grant reaches, as a person reads it: a name and an email, never a member id. */
export function shareDisplay(share: Share): { title: string; detail: string; person: { name: string; email: string } | null } {
  if (share.grantee_type === 'group') return { title: share.grantee, detail: i18nT('privateCrews.share.group'), person: null }
  if (share.grantee_type === 'email') return { title: share.grantee, detail: i18nT('privateCrews.share.invited'), person: null }
  const name = share.member?.name ?? ''
  const email = share.member?.email ?? ''
  const title = name || email || share.label || share.grantee
  return { title, detail: name && email ? email : '', person: { name, email } }
}

function ShareRow({ share, onRemove, busy }: { share: Share; onRemove: () => void; busy: boolean }) {
  const shown = shareDisplay(share)
  const icon = share.grantee_type === 'group' ? GROUP_ICON : shown.person ? <MemberInitials member={shown.person} /> : EMAIL_ICON
  return (
    <li className="flex items-center gap-3 py-2" data-testid="share-row" data-grantee-type={share.grantee_type}>
      {icon}
      <div className="min-w-0 flex-1">
        {/* The badge follows the name and wraps under it when both do not fit:
            beside the row's button on a phone it cut an email to a few letters. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="share-row-title">
          {/* An invited address is all this row has to name the person, so it
              wraps rather than losing its domain on a phone. */}
          <div className={`min-w-0 max-w-full text-[13px] font-medium text-text-strong ${share.grantee_type === 'email' ? '[overflow-wrap:anywhere]' : 'truncate'}`}>{shown.title}</div>
          {share.grantee_type === 'email' && <Badge variant="warn" className="shrink-0">{i18nT('privateCrews.share.pending')}</Badge>}
        </div>
        {shown.detail && <div className="truncate text-[12px] text-muted">{shown.detail}</div>}
      </div>
      <IconButton aria-label={i18nT('privateCrews.share.remove', { name: shown.title })} onClick={onRemove} disabled={busy} className="mc-touch-hit">
        <X size={14} />
      </IconButton>
    </li>
  )
}

interface Suggestion { key: string; icon: React.ReactNode; title: string; detail: string; grantee: Parameters<typeof portalApi.addShare>[1] }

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
  const credentials = useQuery({ queryKey: QK.credentials(crewId), queryFn: () => portalApi.crewCredentials(crewId), enabled: !!crew })
  const [confirmed, setConfirmed] = useState(false)
  useEffect(() => { if (!crew) { setQuery(''); setConfirmed(false) } }, [crew])
  const changed = () => {
    void client.invalidateQueries({ queryKey: QK.shares(crewId) })
    onChanged()
  }
  const add = useMutation({
    mutationFn: (grantee: Parameters<typeof portalApi.addShare>[1]) => portalApi.addShare(crewId, grantee, confirmed),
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
  const suggestions: Suggestion[] = [
    ...members.map(m => ({ key: m.id, icon: <MemberInitials member={m} />, title: m.name || m.email, detail: m.name ? m.email : '', grantee: { member_id: m.id } })),
    ...groups.map(g => ({ key: `g:${g}`, icon: GROUP_ICON, title: g, detail: i18nT('privateCrews.share.group'), grantee: { group: g } })),
    ...(byEmail ? [{ key: `e:${term}`, icon: EMAIL_ICON, title: i18nT('privateCrews.share.invite_email', { email: term }), detail: i18nT('privateCrews.share.invite_hint'), grantee: { email: term.toLowerCase() } }] : []),
  ]
  const [active, setActive] = useState(0)
  useEffect(() => { setActive(0) }, [term, suggestions.length])
  const listOpen = term.length > 0
  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (!listOpen || suggestions.length === 0) return
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(i => (i + 1) % suggestions.length) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(i => (i - 1 + suggestions.length) % suggestions.length) }
    else if (e.key === 'Enter') { e.preventDefault(); add.mutate(suggestions[Math.min(active, suggestions.length - 1)].grantee) }
  }
  const copyLink = async () => {
    if (!crew) return
    notify(await copyToClipboard(crewLink(crew)) ? i18nT('privateCrews.share.link_copied') : i18nT('privateCrews.share.link_copy_failed'))
  }
  // A refusal lists what the Crew holds now, which may be newer than the query's answer.
  const refused = unconfirmedCredentials(add.error)
  const held = refused ?? credentials.data?.credentials ?? []
  const failure = refused ? null : add.error ?? remove.error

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
        <ShareWarning credentials={held} confirmed={confirmed} onConfirm={value => { setConfirmed(value); add.reset() }} />
        {refused && !confirmed && (
          <ErrorNotice variant="inline" message={i18nT('privateCrews.share.warn_required')} noHandoffReason="the portal runs no agent" />
        )}
        <SearchInput
          value={query}
          onChange={e => setQuery(e.target.value)}
          onKeyDown={onKey}
          placeholder={i18nT('privateCrews.share.search_placeholder')}
          aria-label={i18nT('privateCrews.share.search_placeholder')}
          role="combobox"
          aria-expanded={listOpen}
          aria-controls="pcs-share-suggestions"
          aria-autocomplete="list"
          aria-activedescendant={listOpen && suggestions.length ? `pcs-share-option-${active}` : undefined}
          autoFocus
        />
        {listOpen && (
          <div
            id="pcs-share-suggestions"
            role="listbox"
            aria-label={i18nT('privateCrews.share.search_placeholder')}
            className="flex max-h-56 flex-col overflow-y-auto rounded-lg border border-border"
            data-testid="share-suggestions"
          >
            {suggestions.map((s, i) => (
              <div
                key={s.key}
                id={`pcs-share-option-${i}`}
                role="option"
                aria-selected={i === active}
                tabIndex={-1}
                className={`flex cursor-pointer items-center gap-3 px-3 py-2 transition-colors ${i === active ? 'bg-accent-subtle' : 'hover:bg-bg-hover'}`}
                onMouseMove={() => setActive(i)}
                onMouseDown={e => { e.preventDefault(); add.mutate(s.grantee) }}
                data-testid="share-option"
              >
                {s.icon}
                <div className="min-w-0 flex-1">
                  <div className="truncate text-[13px] text-text-strong">{s.title}</div>
                  {s.detail && <div className="truncate text-[12px] text-muted">{s.detail}</div>}
                </div>
                <Plus size={14} className="text-muted" aria-hidden="true" />
              </div>
            ))}
            {!directory.isPending && suggestions.length === 0 && (
              <div className="px-3 py-2 text-[13px] text-muted">{i18nT('privateCrews.share.no_match')}</div>
            )}
          </div>
        )}
        <ErrorNotice message={failure ? errorText(failure, i18nT('privateCrews.share.failed')) : null} noHandoffReason="the portal runs no agent" />
        <PanelSectionHeader label={i18nT('privateCrews.share.people_with_access')} count={shares.data?.length} />
        {shares.isPending ? <ContentSkeleton rows={2} /> : shares.isError ? (
          <ErrorNotice message={errorText(shares.error, i18nT('privateCrews.share.load_failed'))} noHandoffReason="the portal runs no agent" />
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
