import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ExternalLink, KeyRound } from 'lucide-react'

import { api } from '../../api/client'
import type { HarnessLimitedLogin } from '../../api/client'
import { ApiError } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Badge, Btn, Checkbox, Input } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { safeHttpUrl } from '../../lib/safeUrl'

/** The settings-search anchor and test id prefix of the card. */
export const LIMITED_LOGIN_ANCHOR = 'limited-login'

export const limitedLoginQueryKey = (backend: string) => ['harness-limited-login', backend] as const

/** The refusal to show for a failed write: the catalog's words for a code the
 *  dashboard knows, else the gateway's sentence (the sign-in command's own words
 *  when it refused the code). */
function failureText(error: unknown): string {
  if (error instanceof ApiError) {
    let code = ''
    try {
      code = String((JSON.parse(error.body) as { code?: unknown }).code ?? '')
    } catch {
      code = ''
    }
    if (code === 'limited_login_invalid_token') return i18nT('pages.developer.limitedLogin.invalid_token')
    if (code === 'sign_in_owner_only') return i18nT('pages.developer.limitedLogin.owner_only')
    if (code === 'limited_login_not_started') return i18nT('pages.developer.limitedLogin.not_started')
    if (error.message) return error.message
  }
  return i18nT('pages.developer.limitedLogin.failed')
}

/**
 * Settings > Agent Harness > Claude Code on a hosted Crew: its owner's limited
 * login (`limited_token`). Claude Code's `claude setup-token` mints a one-year
 * token Claude limits to inference: no claude.ai connectors, no Remote Control.
 * The card runs that command on the Crew, hands the owner the sign-in address,
 * takes the code back, and keeps the token on the Crew; or keeps one the owner
 * minted on their own machine. Never shows the token. On a team Crew the owner
 * first confirms that teammates' agents can read it. A teammate sees the status.
 */
export function LimitedLoginCard({ backend, name }: { backend: string; name: string }) {
  const qc = useQueryClient()
  const key = limitedLoginQueryKey(backend)
  const statusQ = useQuery<HarnessLimitedLogin>({ queryKey: key, queryFn: () => api.harnessLimitedLogin(backend) })
  const [confirmed, setConfirmed] = useState(false)
  const [code, setCode] = useState('')
  const [token, setToken] = useState('')
  const [url, setUrl] = useState('')
  const [notice, setNotice] = useState('')
  const confirmId = useId()
  const codeId = useId()
  const tokenId = useId()

  const refresh = () => qc.invalidateQueries({ queryKey: key })
  const start = useMutation({
    mutationFn: () => api.harnessLimitedLoginStart(backend, confirmed),
    onSuccess: r => { setUrl(r.url); setCode(''); setNotice('') },
  })
  const finish = useMutation({
    mutationFn: () => api.harnessLimitedLoginCode(backend, code.trim()),
    onSuccess: () => { setUrl(''); setCode(''); setNotice(i18nT('pages.developer.limitedLogin.signed_in_now')); void refresh() },
    onError: () => { setUrl(''); void refresh() },
  })
  const paste = useMutation({
    mutationFn: () => api.harnessLimitedLoginToken(backend, token.trim(), confirmed),
    onSuccess: () => { setToken(''); setNotice(i18nT('pages.developer.limitedLogin.signed_in_now')); void refresh() },
  })
  const cancel = useMutation({
    mutationFn: () => api.harnessLimitedLoginCancel(backend),
    onSettled: () => { setUrl(''); setCode(''); void refresh() },
  })
  const signOut = useMutation({
    mutationFn: () => api.harnessLimitedLoginSignOut(backend),
    onSuccess: () => { setNotice(i18nT('pages.developer.limitedLogin.signed_out_now')); void refresh() },
  })

  const status = statusQ.data
  if (!status?.available) {
    // No hand-off: the card may hold an unsaved code or token.
    return statusQ.isError
      ? <ErrorNotice variant="inline" message={i18nT('pages.developer.limitedLogin.read_failed')} />
      : null
  }
  const title = i18nT('pages.developer.limitedLogin.title')
  const team = Boolean(status.team)
  const mayGo = !team || confirmed
  // The command drew this address; only an http(s) link is ever offered to open.
  const openUrl = safeHttpUrl(url || (status.flow?.state === 'awaiting_code' ? status.flow.url ?? '' : '')) ?? ''
  const busy = start.isPending || finish.isPending || paste.isPending || signOut.isPending
  const error = start.error || finish.error || paste.error || signOut.error

  return (
    <section
      aria-label={title}
      className="border-t border-border pt-3 space-y-2"
      data-setting-key={LIMITED_LOGIN_ANCHOR}
      data-testid="limited-login-card"
    >
      <h3 className="mb-1 flex items-center gap-1.5 text-[13px] font-semibold text-text-strong">
        <KeyRound className="lucide-inline" aria-hidden="true" />
        {title}
        {status.stored
          ? <Badge variant="ok">{i18nT('pages.developer.limitedLogin.signed_in')}</Badge>
          : <Badge variant="muted">{i18nT('pages.developer.limitedLogin.not_signed_in')}</Badge>}
      </h3>
      <p className="text-[12px] leading-relaxed text-muted">
        {i18nT('pages.developer.limitedLogin.intro', { name })}
      </p>
      <StatusNotice tone="ok" testId="limited-login-notice" message={notice} onDismiss={() => setNotice('')} />
      {!status.may_sign_in ? (
        <p className="text-[13px] leading-relaxed text-text" data-testid="limited-login-owner-only">
          {status.stored
            ? i18nT('pages.developer.limitedLogin.teammate_signed_in', { name })
            : i18nT('pages.developer.limitedLogin.teammate_signed_out', { name })}
        </p>
      ) : status.stored ? (
        <>
          <p className="text-[12px] leading-relaxed text-muted">
            {i18nT('pages.developer.limitedLogin.revoke_note')}
          </p>
          <Btn type="button" danger busy={signOut.isPending} disabled={busy} onClick={() => signOut.mutate()} data-testid="limited-login-sign-out">
            {i18nT('pages.developer.limitedLogin.sign_out')}
          </Btn>
        </>
      ) : (
        <>
          {team && (
            <StatusNotice
              tone="warn"
              testId="limited-login-team-warning"
              message={i18nT('pages.developer.limitedLogin.team_warning', { name })}
              footer={(
                <label htmlFor={confirmId} className="mt-2 flex items-start gap-2 text-[13px] text-text cursor-pointer">
                  <Checkbox
                    id={confirmId}
                    checked={confirmed}
                    onChange={e => setConfirmed(e.target.checked)}
                    data-testid="limited-login-confirm"
                    className="mt-[3px]"
                  />
                  <span>{i18nT('pages.developer.limitedLogin.team_confirm')}</span>
                </label>
              )}
            />
          )}
          {openUrl ? (
            <div className="space-y-2" data-testid="limited-login-awaiting-code">
              <p className="text-[13px] leading-relaxed text-text">{i18nT('pages.developer.limitedLogin.open_step')}</p>
              <a
                href={openUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-[13px] text-accent underline"
                data-testid="limited-login-open"
              >
                {i18nT('pages.developer.limitedLogin.open_link')}
                <ExternalLink className="lucide-inline" aria-hidden="true" />
              </a>
              <label htmlFor={codeId} className="block text-[12px] text-muted">{i18nT('pages.developer.limitedLogin.code_label')}</label>
              <div className="flex flex-wrap gap-2">
                <Input
                  id={codeId}
                  value={code}
                  autoComplete="off"
                  spellCheck={false}
                  onChange={e => setCode(e.target.value)}
                  className="min-w-0 flex-1"
                  data-testid="limited-login-code"
                />
                <Btn type="button" primary busy={finish.isPending} disabled={busy || !code.trim()} onClick={() => finish.mutate()} data-testid="limited-login-finish">
                  {i18nT('pages.developer.limitedLogin.finish')}
                </Btn>
                <Btn type="button" disabled={finish.isPending} onClick={() => cancel.mutate()}>
                  {i18nT('pages.developer.limitedLogin.cancel')}
                </Btn>
              </div>
            </div>
          ) : status.setup_supported ? (
            <Btn type="button" primary busy={start.isPending} disabled={busy || !mayGo} onClick={() => start.mutate()} data-testid="limited-login-start">
              {i18nT('pages.developer.limitedLogin.start')}
            </Btn>
          ) : null}
          <details className="text-[13px]" data-testid="limited-login-paste">
            <summary className="cursor-pointer text-muted">{i18nT('pages.developer.limitedLogin.paste_summary')}</summary>
            <div className="mt-2 space-y-2">
              <label htmlFor={tokenId} className="block text-[12px] text-muted">{i18nT('pages.developer.limitedLogin.paste_label')}</label>
              <div className="flex flex-wrap gap-2">
                <Input
                  id={tokenId}
                  type="password"
                  value={token}
                  autoComplete="off"
                  spellCheck={false}
                  onChange={e => setToken(e.target.value)}
                  className="min-w-0 flex-1"
                  data-testid="limited-login-token"
                />
                <Btn type="button" busy={paste.isPending} disabled={busy || !mayGo || !token.trim()} onClick={() => paste.mutate()} data-testid="limited-login-save-token">
                  {i18nT('pages.developer.limitedLogin.paste_save')}
                </Btn>
              </div>
            </div>
          </details>
        </>
      )}
      {/* No hand-off: the card may hold an unsaved code or token. */}
      <ErrorNotice variant="inline" testId="limited-login-error" message={error ? failureText(error) : null} />
    </section>
  )
}
