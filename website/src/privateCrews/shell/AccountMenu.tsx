/**
 * The signed-in person's menu in the top bar: who they are, light or dark, the
 * organization's support link, and sign out.
 */
import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { LifeBuoy, LogOut, Moon, Sun } from 'lucide-react'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '../../components/ui/dropdown-menu'
import { Badge, Btn } from '../../components/ui'
import { useTheme } from '../../hooks/useTheme'
import { useWhiteLabel } from '../../whiteLabel/useWhiteLabel'
import { emailInitials } from '../../lib/emailInitials'
import { safeHttpUrl } from '../../lib/safeUrl'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK } from '../queries'
import type { Member } from '../types'

export function MemberInitials({ member, size = 28 }: { member: Pick<Member, 'email' | 'name'>; size?: number }) {
  return (
    <span
      aria-hidden="true"
      className="inline-flex shrink-0 items-center justify-center rounded-full bg-accent-subtle font-semibold text-accent"
      style={{ width: size, height: size, fontSize: Math.max(10, Math.round(size * 0.4)) }}
    >
      {emailInitials(member.email || member.name)}
    </span>
  )
}

export function AccountMenu({ member }: { member: Member }) {
  const [open, setOpen] = useState(false)
  const client = useQueryClient()
  const { theme, setTheme } = useTheme()
  const { supportUrl } = useWhiteLabel()
  const support = supportUrl ? safeHttpUrl(supportUrl) : null
  const signOut = async () => {
    try { await portalApi.logout() } catch { /* the session is gone either way */ }
    client.setQueryData(QK.me, null)
  }
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Btn className="!border-transparent !bg-transparent !px-1 !py-1 hover:!bg-bg-hover" aria-label={i18nT('privateCrews.account.menu', { name: member.name || member.email })} data-testid="portal-account">
          <MemberInitials member={member} />
        </Btn>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-[240px]">
        <DropdownMenuLabel>
          <div className="flex items-center gap-2.5 py-1">
            <MemberInitials member={member} size={34} />
            <div className="min-w-0">
              <div className="truncate text-[13px] font-semibold text-text-strong">{member.name || member.email}</div>
              <div className="truncate text-[12px] font-normal text-muted">{member.email}</div>
            </div>
          </div>
          {member.role === 'admin' && <Badge variant="aim" className="mt-1">{i18nT('privateCrews.members.role_admin')}</Badge>}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
          {theme === 'dark' ? <Sun size={13} className="shrink-0 text-muted" /> : <Moon size={13} className="shrink-0 text-muted" />}
          <span>{theme === 'dark' ? i18nT('privateCrews.account.light') : i18nT('privateCrews.account.dark')}</span>
        </DropdownMenuItem>
        {support && (
          <DropdownMenuItem onSelect={() => window.open(support, '_blank', 'noopener,noreferrer')}>
            <LifeBuoy size={13} className="shrink-0 text-muted" />
            <span>{i18nT('privateCrews.account.support')}</span>
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => { void signOut() }} data-testid="portal-sign-out">
          <LogOut size={13} className="shrink-0 text-muted" />
          <span>{i18nT('privateCrews.account.sign_out')}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
