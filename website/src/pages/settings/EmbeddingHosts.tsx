/**
 * Settings > Embedding, Host keys: the server-to-server keys a host console's
 * backend presents (`Authorization: Bearer kce_…`) to mint embed tokens. A key
 * is shown once, when it is created; the gateway keeps only its hash.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Copy, KeyRound, Plus, Trash2 } from 'lucide-react'
import { api } from '../../api/client'
import type { CreatedEmbedHost, EmbedHost } from '../../api/client/embedding'
import { SettingsCard, SettingsInput, SettingsSection } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Btn, EmptyState, FormSkeleton } from '../../components/ui'
import { reportForError } from '../../utils/errorReport'
import { copyToClipboard } from '../../utils/clipboard'
import { askAppConfirm } from '../../lib/appConfirm'
import { uiLocation } from '../../uiLocations/uiLocation'
import { i18nT } from '../../i18n/t'
import { fmtDateTime, fmtList } from '../../i18n/format'
import { ORIGIN_EXAMPLE, embeddingKeys, epochValue, originListProblem, originProblemText, parseOriginList } from './embeddingModel'

const hostsKey = embeddingKeys.hosts

/** The key just created, with a copy button and the warning that it is shown once. */
function NewKeyNotice({ created, onDone }: { created: CreatedEmbedHost; onDone: () => void }) {
  const [copied, setCopied] = useState<boolean | null>(null)
  return (
    <div className="flex flex-col gap-2 py-2" data-testid="embedding-new-key">
      <StatusNotice tone="warn" message={i18nT('pages.settings.embedding.key_shown_once', { name: created.host.name })} />
      <code className="block break-all rounded-md border border-border bg-bg-elevated px-2 py-1.5 font-mono text-[12px] text-text" data-testid="embedding-new-key-value">
        {created.key}
      </code>
      <div className="flex items-center gap-2">
        <Btn primary onClick={() => void copyToClipboard(created.key).then(setCopied)}>
          <Copy className="lucide-inline" aria-hidden="true" />
          {i18nT('pages.settings.embedding.copy_key')}
        </Btn>
        <Btn onClick={onDone}>{i18nT('pages.settings.embedding.key_done')}</Btn>
        <span className="text-[12px] text-muted" aria-live="polite">
          {copied === true ? i18nT('pages.settings.embedding.copied') : copied === false ? i18nT('pages.settings.embedding.copy_failed') : ''}
        </span>
      </div>
    </div>
  )
}

function HostRow({ host, onRevoke, busy }: { host: EmbedHost; onRevoke: () => void; busy: boolean }) {
  const lastUsed = epochValue(host.last_used_at)
  return (
    <div className="flex items-start justify-between gap-3 py-2" data-testid="embedding-host-row">
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5 text-[13px] font-semibold text-text">
          <KeyRound className="lucide-inline text-muted" aria-hidden="true" />
          <span className="truncate">{host.name}</span>
          <code className="font-mono text-[12px] text-muted">{i18nT('pages.settings.embedding.key_prefix', { prefix: host.key_prefix })}</code>
        </div>
        <div className="text-[12px] text-muted break-all">{fmtList(host.origins)}</div>
        <div className="text-[12px] text-muted">
          {lastUsed !== null
            ? i18nT('pages.settings.embedding.last_used', { when: fmtDateTime(lastUsed) })
            : i18nT('pages.settings.embedding.never_used')}
        </div>
      </div>
      <Btn danger busy={busy} onClick={onRevoke} aria-label={i18nT('pages.settings.embedding.revoke_named', { name: host.name })}>
        <Trash2 className="lucide-inline" aria-hidden="true" />
        {i18nT('pages.settings.embedding.revoke')}
      </Btn>
    </div>
  )
}

/** The create form: a name and the origins this key may mint for. */
function CreateHostForm({ allowedOrigins, onCreated }: { allowedOrigins: string[]; onCreated: (created: CreatedEmbedHost) => void }) {
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [originsText, setOriginsText] = useState('')
  const origins = parseOriginList(originsText)
  const problem = originListProblem(origins)
  const outside = origins.filter(o => !allowedOrigins.includes(o))
  const create = useMutation({
    mutationFn: () => api.createEmbedHost({ name: name.trim(), origins }),
    onSuccess: created => {
      setName('')
      setOriginsText('')
      void queryClient.invalidateQueries({ queryKey: hostsKey })
      onCreated(created)
    },
  })
  const ready = name.trim().length > 0 && origins.length > 0 && !problem && outside.length === 0
  return (
    <div className="flex flex-col gap-2 pt-2">
      <SettingsInput label={i18nT('pages.settings.embedding.host_name_label')} value={name} onChange={setName} />
      <SettingsInput
        label={i18nT('pages.settings.embedding.host_origins_label')}
        description={i18nT('pages.settings.embedding.host_origins_description')}
        value={originsText}
        onChange={setOriginsText}
        placeholder={ORIGIN_EXAMPLE}
        multiline
      />
      {origins.length > 0 && (problem || outside.length > 0) && (
        <StatusNotice
          tone="warn"
          testId="embedding-host-origins-problem"
          message={problem
            ? originProblemText(problem)
            : i18nT('pages.settings.embedding.host_origin_not_allowed', { origin: outside[0] })}
        />
      )}
      {create.isError && (
        <ErrorNotice
          testId="embedding-host-create-failed"
          message={i18nT('pages.settings.embedding.host_create_failed')}
          report={reportForError(create.error)}
          onDismiss={() => create.reset()}
          askAgent
        />
      )}
      <div>
        <Btn primary disabled={!ready} busy={create.isPending} onClick={() => create.mutate()} {...uiLocation('embedding.add-host')}>
          <Plus className="lucide-inline" aria-hidden="true" />
          {i18nT('pages.settings.embedding.add_host')}
        </Btn>
      </div>
    </div>
  )
}

export function EmbeddingHosts({ allowedOrigins }: { allowedOrigins: string[] }) {
  const queryClient = useQueryClient()
  const hosts = useQuery({ queryKey: hostsKey, queryFn: () => api.embedHosts() })
  const [created, setCreated] = useState<CreatedEmbedHost | null>(null)
  const revoke = useMutation({
    mutationFn: (id: string) => api.revokeEmbedHost(id),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: hostsKey }),
  })
  const confirmRevoke = async (host: EmbedHost) => {
    const yes = await askAppConfirm({
      title: i18nT('pages.settings.embedding.revoke_confirm_title', { name: host.name }),
      body: i18nT('pages.settings.embedding.revoke_confirm_body'),
      confirmLabel: i18nT('pages.settings.embedding.revoke'),
      danger: true,
    })
    if (yes) revoke.mutate(host.id)
  }

  return (
    <SettingsSection title={i18nT('pages.settings.embedding.section_hosts')} description={i18nT('pages.settings.embedding.section_hosts_description')}>
      <SettingsCard index={1}>
        {created && <NewKeyNotice created={created} onDone={() => setCreated(null)} />}
        {hosts.isPending ? <FormSkeleton rows={['info', 'info']} />
          : hosts.isError ? (
            <ErrorNotice
              testId="embedding-hosts-load-failed"
              message={i18nT('pages.settings.embedding.hosts_load_failed')}
              report={reportForError(hosts.error)}
              actions={<Btn onClick={() => void hosts.refetch()}>{i18nT('pages.settings.embedding.retry')}</Btn>}
              askAgent
            />
          ) : hosts.data.length === 0 ? (
            <EmptyState icon={<KeyRound size={20} />} title={i18nT('pages.settings.embedding.no_hosts')} subtitle={i18nT('pages.settings.embedding.no_hosts_subtitle')} testId="embedding-hosts-empty" />
          ) : hosts.data.map(host => (
            <HostRow key={host.id} host={host} busy={revoke.isPending && revoke.variables === host.id} onRevoke={() => void confirmRevoke(host)} />
          ))}
        {revoke.isError && (
          <ErrorNotice
            testId="embedding-host-revoke-failed"
            message={i18nT('pages.settings.embedding.revoke_failed')}
            report={reportForError(revoke.error)}
            onDismiss={() => revoke.reset()}
            askAgent
          />
        )}
        <CreateHostForm allowedOrigins={allowedOrigins} onCreated={setCreated} />
      </SettingsCard>
    </SettingsSection>
  )
}
