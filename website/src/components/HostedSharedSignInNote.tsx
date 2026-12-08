import { UsersRound } from 'lucide-react'
import { useHostedCrew } from '../hooks/useHostedSignIn'
import { i18nT } from '../i18n/t'

/** On a Crew a Private Shared Crews server hosts, said beside a sign-in its owner
 *  may start: every Crew there can be shared, and everyone it is shared with works
 *  in it too, so their agents can use whatever the owner signs in with here.
 *  Nothing anywhere else, or for a person who may not sign in. */
export default function HostedSharedSignInNote({ className = '' }: { className?: string }) {
  const hosted = useHostedCrew()
  if (!hosted || hosted.may_sign_in === false) return null
  return (
    <p
      role="note"
      data-testid="hosted-shared-sign-in-note"
      className={`${className} m-0 flex items-start gap-2 text-[12px] leading-relaxed text-muted`}
    >
      <UsersRound className="lucide-inline mt-0.5 shrink-0" aria-hidden="true" />
      <span>{i18nT('components.hostedSharedSignIn.note')}</span>
    </p>
  )
}
