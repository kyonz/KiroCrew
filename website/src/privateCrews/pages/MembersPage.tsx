/**
 * Members (administrators only): everyone who has signed in, their role, and
 * whether they may sign in at all.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Ban, MoreHorizontal, ShieldCheck, ShieldOff, UserCheck } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Badge, ContentSkeleton, FilteredEmpty, IconButton, PageHeader, PanelSectionHeader, SearchInput } from '../../components/ui'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { MemberInitials } from '../shell/AccountMenu'
import { ago, when } from '../time'
import type { Member } from '../types'

function MemberRow({ member, self, onChange }: { member: Member; self: boolean; onChange: (changes: Partial<Pick<Member, 'role' | 'status'>>) => void }) {
  const admin = member.role === 'admin'
  const disabled = member.status === 'disabled'
  return (
    <div className={`flex items-center gap-3 ${disabled ? 'opacity-60' : ''}`} data-testid="member-row">
      <MemberInitials member={member} size={32} />
      <div className="min-w-0 flex-1">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate text-[13px] font-semibold text-text-strong">{member.name || member.email}</span>
          {self && <Badge variant="muted">{i18nT('privateCrews.members.you')}</Badge>}
          {admin && <Badge variant="aim">{i18nT('privateCrews.members.role_admin')}</Badge>}
          {disabled && <Badge variant="err">{i18nT('privateCrews.members.disabled')}</Badge>}
        </div>
        <div className="truncate text-[12px] text-muted">
          {member.email}
          {member.groups.length > 0 && <span> · {member.groups.join(', ')}</span>}
        </div>
      </div>
      <div className="hidden shrink-0 text-right text-[12px] text-muted sm:block" title={when(member.last_seen_at)}>
        <div>{member.provider}</div>
        <div>{member.last_seen_at ? i18nT('privateCrews.members.seen', { when: ago(member.last_seen_at) }) : i18nT('privateCrews.members.never_seen')}</div>
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <IconButton aria-label={i18nT('privateCrews.members.actions', { name: member.name || member.email })} disabled={self}>
            <MoreHorizontal size={15} />
          </IconButton>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-[200px]">
          <DropdownMenuItem onSelect={() => onChange({ role: admin ? 'member' : 'admin' })}>
            {admin ? <ShieldOff size={13} className="shrink-0 text-muted" /> : <ShieldCheck size={13} className="shrink-0 text-muted" />}
            <span>{admin ? i18nT('privateCrews.members.make_member') : i18nT('privateCrews.members.make_admin')}</span>
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => onChange({ status: disabled ? 'active' : 'disabled' })} className={disabled ? '' : 'text-danger'}>
            {disabled ? <UserCheck size={13} className="shrink-0 text-muted" /> : <Ban size={13} className="shrink-0" />}
            <span>{disabled ? i18nT('privateCrews.members.enable') : i18nT('privateCrews.members.disable')}</span>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

export function MembersPage({ self }: { self: Member }) {
  const client = useQueryClient()
  const members = useQuery({ queryKey: QK.members, queryFn: portalApi.listMembers })
  const { confirm, confirmDialog } = useConfirm()
  const [filter, setFilter] = useState('')
  const update = useMutation({
    mutationFn: ({ member, changes }: { member: Member; changes: Partial<Pick<Member, 'role' | 'status'>> }) => portalApi.updateMember(member.id, changes),
    onSuccess: (saved) => {
      client.setQueryData<Member[]>(QK.members, list => (list ?? []).map(m => (m.id === saved.id ? saved : m)))
      notify(i18nT('privateCrews.members.updated', { name: saved.name || saved.email }))
    },
  })
  const change = async (member: Member, changes: Partial<Pick<Member, 'role' | 'status'>>) => {
    if (changes.status === 'disabled') {
      const ok = await confirm({
        title: i18nT('privateCrews.members.disable_title', { name: member.name || member.email }),
        body: i18nT('privateCrews.members.disable_body'),
        confirmLabel: i18nT('privateCrews.members.disable'),
      })
      if (!ok) return
    }
    update.mutate({ member, changes })
  }
  const needle = filter.trim().toLowerCase()
  const all = members.data ?? []
  const shown = needle ? all.filter(m => `${m.name} ${m.email} ${m.groups.join(' ')}`.toLowerCase().includes(needle)) : all
  const admins = shown.filter(m => m.role === 'admin')
  const others = shown.filter(m => m.role !== 'admin')

  const list = (rows: Member[]) => (
    <div data-settings-box="" className="mb-5 overflow-hidden rounded-xl border border-border bg-card [&>*]:px-4 [&>*]:py-3 [&>*:not(:first-child)]:border-t [&>*:not(:first-child)]:border-border">
      {rows.map(m => <MemberRow key={m.id} member={m} self={m.id === self.id} onChange={c => { void change(m, c) }} />)}
    </div>
  )

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="members-page">
      <PageHeader title={i18nT('privateCrews.members.title')} subtitle={i18nT('privateCrews.members.subtitle')} />
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-8 sm:px-6">
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <SearchInput className="w-[240px]" placeholder={i18nT('privateCrews.members.filter')} aria-label={i18nT('privateCrews.members.filter')} value={filter} onChange={e => setFilter(e.target.value)} />
        </div>
        <ErrorNotice message={update.isError ? errorText(update.error, i18nT('privateCrews.members.update_failed')) : null} className="mb-3" askAgent />
        {members.isPending ? <ContentSkeleton rows={5} /> : members.isError ? (
          <ErrorNotice message={errorText(members.error, i18nT('privateCrews.members.load_failed'))} askAgent />
        ) : shown.length === 0 ? (
          <FilteredEmpty query={filter} onClear={() => setFilter('')} />
        ) : (
          <>
            {admins.length > 0 && <><PanelSectionHeader label={i18nT('privateCrews.members.group_admins')} count={admins.length} />{list(admins)}</>}
            {others.length > 0 && <><PanelSectionHeader label={i18nT('privateCrews.members.group_members')} count={others.length} />{list(others)}</>}
          </>
        )}
      </div>
      {confirmDialog}
    </div>
  )
}
