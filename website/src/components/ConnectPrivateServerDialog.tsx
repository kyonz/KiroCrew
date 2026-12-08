/**
 * Connect to a private server: Settings → Remote Crew → Private servers.
 *
 * Three steps in one modal. The person types the server's address and the
 * gateway reads what the server calls itself (name, logo). *Sign in* opens the
 * server's own sign-in and consent page in a new tab. Then either the server
 * sends that tab back to this gateway, which finishes by itself while this
 * dialog polls the connect's outcome (a dashboard on this computer), or the
 * server shows a code the person types here (a phone, a remote browser).
 *
 * The gateway holds the PKCE verifier and the token; nothing secret passes
 * through this page. Flow and routes: `handlers/private_servers.py`.
 */
import { useEffect, useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, ExternalLink, LogIn } from 'lucide-react'
import { api, type PrivateServerInfo } from '../api/client'
import {
  CONNECT_STATUS_POLL_MS, PRIVATE_SERVERS_KEY, PRIVATE_SERVER_CREWS_KEY, connectOrigin, expectsPastedCode,
  openInNewTab, privateServerErrorCode, privateServerRefusalText,
} from '../hooks/usePrivateServers'
import Modal from './Modal'
import { Btn, Input } from './ui'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'

/** A server's mark: its own logo when it has one, else its initial on its accent. */
export function ServerMark({ name, logoUrl, size = 32 }: { name: string; logoUrl?: string | null; size?: number }) {
  const [broken, setBroken] = useState(false)
  if (logoUrl && !broken) {
    return (
      <img
        src={logoUrl}
        alt=""
        width={size}
        height={size}
        onError={() => setBroken(true)}
        className="shrink-0 rounded-md object-contain bg-bg-elevated"
        style={{ width: size, height: size }}
        referrerPolicy="no-referrer"
      />
    )
  }
  return (
    <span
      aria-hidden
      className="shrink-0 grid place-items-center rounded-md bg-accent-subtle text-accent text-sm font-semibold"
      style={{ width: size, height: size }}
    >
      {(name.trim()[0] ?? '?').toUpperCase()}
    </span>
  )
}

type Flow = { state: string; pasteCode: boolean }

export default function ConnectPrivateServerDialog({ onClose, initialUrl = '' }: {
  onClose: () => void
  /** Connect again to a server already listed: its address, read at once. */
  initialUrl?: string
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const urlId = useId()
  const codeId = useId()
  const addressFormId = useId()
  const codeFormId = useId()
  const [url, setUrl] = useState(initialUrl)
  const [server, setServer] = useState<PrivateServerInfo | null>(null)
  const [flow, setFlow] = useState<Flow | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [connectedName, setConnectedName] = useState<string | null>(null)

  const probe = useMutation({
    mutationFn: (address: string) => api.privateServerProbe(address),
    onMutate: () => setError(null),
    onSuccess: res => setServer(res.server),
    onError: err => setError(privateServerRefusalText(privateServerErrorCode(err))),
  })
  // Connect again starts on the server step: the address is known.
  useEffect(() => {
    if (initialUrl) probe.mutate(initialUrl)
    // Once, for the address the dialog opened with.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const done = (name: string) => {
    setConnectedName(name)
    void queryClient.invalidateQueries({ queryKey: PRIVATE_SERVERS_KEY })
    void queryClient.invalidateQueries({ queryKey: PRIVATE_SERVER_CREWS_KEY })
  }

  // While the person signs in in the other tab, ask how the connect ended.
  const polling = !!flow && !flow.pasteCode && connectedName === null
  const status = useQuery({
    queryKey: ['private-servers', 'connect', flow?.state ?? ''],
    queryFn: () => api.privateServerConnectStatus(flow!.state),
    enabled: polling,
    refetchInterval: query => (query.state.data && query.state.data.status !== 'pending' ? false : CONNECT_STATUS_POLL_MS),
  })
  const outcome = status.data
  useEffect(() => {
    if (!polling || !outcome) return
    if (outcome.status === 'connected') done(outcome.server.name)
    else if (outcome.status === 'failed') setError(privateServerRefusalText(outcome.code, outcome.error))
    else if (outcome.status === 'expired') setError(privateServerRefusalText('FLOW_EXPIRED'))
    // done() only writes state and the query cache.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outcome, polling])

  const [signingIn, setSigningIn] = useState(false)
  const signIn = () => {
    if (!server) return
    setError(null)
    setSigningIn(true)
    void openInNewTab(async () => {
      const started = await api.privateServerConnect(server.url, connectOrigin())
      setFlow({ state: started.state, pasteCode: started.pasteCode })
      setCode('')
      return started.authorizeUrl
    }).then(res => {
      setSigningIn(false)
      if (!res.ok) setError(privateServerRefusalText(res.error))
    })
  }

  const finish = useMutation({
    mutationFn: () => api.privateServerConnectFinish(flow!.state, code.trim()),
    onMutate: () => setError(null),
    onSuccess: res => done(res.server.name),
    onError: err => {
      const failed = privateServerErrorCode(err)
      setError(privateServerRefusalText(failed))
      // The flow is spent by any finish; a new code needs a new sign-in.
      setFlow(null)
    },
  })

  const step: 'address' | 'server' | 'waiting' | 'done' =
    connectedName !== null ? 'done' : flow ? 'waiting' : server ? 'server' : 'address'
  const back = () => {
    setError(null)
    if (step === 'waiting') setFlow(null)
    else { setServer(null); setFlow(null) }
  }
  const submitAddress = (e: FormEvent) => {
    e.preventDefault()
    if (url.trim()) probe.mutate(url.trim())
  }
  const submitCode = (e: FormEvent) => {
    e.preventDefault()
    if (code.trim() && flow) finish.mutate()
  }
  const busy = probe.isPending || finish.isPending || signingIn

  return (
    <Modal
      open
      onClose={onClose}
      title={t('components.privateServers.connect_title')}
      maxWidth={480}
      // The address and the code are typed values; a stray click must not drop them.
      guardAccidentalDismiss={step !== 'done'}
      footer={(
        // Three buttons do not fit a phone's dialog in one row: Back keeps its
        // name for a screen reader but shows only its arrow there, the labels
        // never break inside a button, and a row still too long (a longer
        // language) wraps the actions under Back instead of running past the edge.
        <div className="flex w-full flex-wrap items-center justify-between gap-2 [&_button]:whitespace-nowrap" data-testid="private-server-connect-footer">
          {step === 'server' || step === 'waiting' ? (
            <Btn onClick={back} disabled={busy}>
              <ArrowLeft className="lucide-inline" aria-hidden /> <span className="sr-only sm:not-sr-only">{t('app.nav_back')}</span>
            </Btn>
          ) : <span />}
          <div className="ml-auto flex items-center gap-2">
            {step !== 'done' && <Btn onClick={onClose}>{t('components.privateServers.cancel')}</Btn>}
            {/* The step's one primary action sits on the right, as in every dashboard dialog. */}
            {step === 'address' && (
              <Btn primary type="submit" form={addressFormId} busy={probe.isPending} disabled={!url.trim() || probe.isPending} data-testid="private-server-continue">
                {t('components.privateServers.continue')}
              </Btn>
            )}
            {step === 'server' && (
              // Focus follows the step: the address field it replaced is gone.
              <Btn primary onClick={signIn} busy={signingIn} disabled={signingIn} data-testid="private-server-sign-in" autoFocus>
                <LogIn className="lucide-inline" /> {t('components.privateServers.sign_in')} <ExternalLink className="lucide-inline" aria-hidden />
              </Btn>
            )}
            {step === 'waiting' && flow?.pasteCode && (
              <Btn primary type="submit" form={codeFormId} busy={finish.isPending} disabled={!code.trim() || finish.isPending} data-testid="private-server-finish">
                {t('components.privateServers.connect')}
              </Btn>
            )}
            {step === 'done' && (
              <Btn primary onClick={onClose} data-testid="private-server-connect-done" autoFocus>{t('components.privateServers.done')}</Btn>
            )}
          </div>
        </div>
      )}
    >
      <div className="space-y-3" data-testid="private-server-connect" data-step={step}>
        {step === 'address' && (
          <form id={addressFormId} onSubmit={submitAddress} className="space-y-3">
            <p className="text-[13px] text-muted">{t('components.privateServers.connect_desc')}</p>
            <div className="space-y-1">
              <label htmlFor={urlId} className="block text-[13px] font-medium text-text">{t('components.privateServers.address_label')}</label>
              <Input
                id={urlId}
                type="url"
                inputMode="url"
                autoComplete="url"
                autoCapitalize="none"
                spellCheck={false}
                placeholder="https://crews.example.com"
                value={url}
                onChange={e => setUrl(e.target.value)}
                data-testid="private-server-url"
                className="w-full"
                autoFocus
              />
            </div>
          </form>
        )}

        {server && step !== 'address' && (
          <div className="flex items-center gap-3 rounded-lg border border-border px-3.5 py-3" data-testid="private-server-identity">
            <ServerMark name={server.productName} logoUrl={server.logoUrl} size={40} />
            <div className="min-w-0">
              <div className="text-sm font-medium text-text-strong truncate">{server.productName}</div>
              <div className="text-[12px] text-muted truncate">{server.url}</div>
            </div>
          </div>
        )}

        {step === 'server' && (
          <>
            <p className="text-[13px] text-muted">{t('components.privateServers.sign_in_desc', { name: server!.productName })}</p>
            {expectsPastedCode() && (
              <p className="text-[12px] text-muted" data-testid="private-server-paste-hint">{t('components.privateServers.paste_hint')}</p>
            )}
          </>
        )}

        {step === 'waiting' && flow && !flow.pasteCode && (
          <StatusNotice tone="info" testId="private-server-waiting" message={t('components.privateServers.waiting')} />
        )}

        {step === 'waiting' && flow?.pasteCode && (
          <form id={codeFormId} onSubmit={submitCode} className="space-y-3">
            <p className="text-[13px] text-muted">{t('components.privateServers.paste_desc')}</p>
            <div className="space-y-1">
              <label htmlFor={codeId} className="block text-[13px] font-medium text-text">{t('components.privateServers.code_label')}</label>
              <Input
                id={codeId}
                autoComplete="one-time-code"
                autoCapitalize="characters"
                spellCheck={false}
                value={code}
                onChange={e => setCode(e.target.value)}
                data-testid="private-server-code"
                className="w-full font-mono tracking-wider"
                autoFocus
              />
            </div>
          </form>
        )}

        {step === 'done' && (
          <StatusNotice tone="ok" testId="private-server-connected" message={t('components.privateServers.connected', { name: connectedName })} />
        )}

        {/* No hand-off: the typed address or code is an unsaved draft the hand-off would leave. */}
        {error && <ErrorNotice variant="inline" message={error} testId="private-server-connect-error" />}
      </div>
    </Modal>
  )
}
