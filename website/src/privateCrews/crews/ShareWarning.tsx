/**
 * The warning a Crew's owner confirms before sharing it: everyone they share it
 * with works in the same Crew, so their agents can reach what the owner signed
 * the Crew in with. The server lists those credentials by kind, never a value
 * (`GET /api/v1/crews/{id}/credentials`), and refuses a share without the
 * confirmation (409 `personal_credentials_unconfirmed`, listing them again).
 */
import { useId } from 'react'
import StatusNotice from '../../components/StatusNotice'
import { Checkbox } from '../../components/ui'
import { acpBackendName } from '../../api/acpBackend'
import { i18nT } from '../../i18n/t'
import { PortalApiError } from '../api'
import type { CrewCredential } from '../types'

export const CODE_CREDENTIALS_UNCONFIRMED = 'personal_credentials_unconfirmed'

const LABELS: Record<string, string> = {
  owner_kiro_key: 'privateCrews.credential.owner_kiro_key',
  kiro_sign_in: 'privateCrews.credential.kiro_sign_in',
  limited_token: 'privateCrews.credential.limited_token',
  harness_key: 'privateCrews.credential.harness_key',
  git_credentials: 'privateCrews.credential.git_credentials',
  github_cli: 'privateCrews.credential.github_cli',
  ssh_keys: 'privateCrews.credential.ssh_keys',
  mcp_tokens: 'privateCrews.credential.mcp_tokens',
}

/** One line a person reads for a credential the server listed. */
export function credentialLabel(entry: CrewCredential): string {
  if (entry.id === 'harness_login') {
    return i18nT('privateCrews.credential.harness_login', { harness: acpBackendName({ id: entry.harness ?? '' }) })
  }
  const key = LABELS[entry.id]
  return key ? i18nT(key) : i18nT('privateCrews.credential.other')
}

/** The credentials a refused share named, or `null` when `error` is some other failure. */
export function unconfirmedCredentials(error: unknown): CrewCredential[] | null {
  if (!(error instanceof PortalApiError) || error.code !== CODE_CREDENTIALS_UNCONFIRMED) return null
  const listed = error.detail.credentials
  return Array.isArray(listed) ? (listed as CrewCredential[]) : []
}

export function ShareWarning({ credentials, confirmed, onConfirm }: {
  credentials: CrewCredential[]
  confirmed: boolean
  onConfirm: (confirmed: boolean) => void
}) {
  const id = useId()
  if (!credentials.length) return null
  return (
    <StatusNotice
      tone="warn"
      testId="share-warning"
      message={`${i18nT('privateCrews.share.warn_title')}\n${i18nT('privateCrews.share.warn_body')}`}
      footer={(
        <div className="flex flex-col gap-2">
          <ul className="list-disc pl-5 text-[13px]" data-testid="share-warning-credentials">
            {credentials.map(entry => <li key={`${entry.id}:${entry.harness ?? ''}`}>{credentialLabel(entry)}</li>)}
          </ul>
          <label htmlFor={id} className="flex cursor-pointer items-start gap-2 text-[13px] font-medium text-text-strong">
            <Checkbox id={id} checked={confirmed} onChange={e => onConfirm(e.target.checked)} data-testid="share-warning-confirm" style={{ marginTop: 3 }} />
            <span>{i18nT('privateCrews.share.warn_confirm')}</span>
          </label>
        </div>
      )}
    />
  )
}
