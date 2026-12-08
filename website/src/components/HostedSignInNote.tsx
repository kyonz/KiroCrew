import { UsersRound } from 'lucide-react'
import type { HostedSignInBlock } from '../hooks/useHostedSignIn'
import { i18nT } from '../i18n/t'

/** Why nobody here may start this hosted Crew's Kiro sign-in, shown in place of
 *  the sign-in choices: a teammate works on the owner's sign-in, and a Crew on a
 *  service account uses the organization's. */
export default function HostedSignInNote({ reason, className = '' }: {
  reason: NonNullable<HostedSignInBlock>
  className?: string
}) {
  const ownerOnly = reason === 'owner_only'
  return (
    <div
      role="note"
      data-testid="kas-login-hosted-block"
      data-reason={reason}
      className={`${className} flex w-full items-start gap-2.5 rounded-lg border border-border bg-bg-elevated px-3.5 py-3 text-left`}
    >
      <UsersRound className="mt-0.5 shrink-0 text-muted" size={16} aria-hidden="true" />
      <div className="min-w-0">
        <p className="m-0 text-[13px] font-medium text-text-strong">
          {i18nT(ownerOnly ? 'components.kasLogin.sign_in_not_yours' : 'components.kasLogin.sign_in_managed_by_server')}
        </p>
        <p className="m-0 mt-0.5 text-[13px] leading-relaxed text-muted">
          {i18nT(ownerOnly ? 'components.kasLogin.sign_in_not_yours_detail' : 'components.kasLogin.sign_in_managed_by_server_detail')}
        </p>
      </div>
    </div>
  )
}
