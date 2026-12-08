/**
 * Keys & tokens: the person's own Kiro key (the one their Crews run with when
 * they run as their owner) and their API tokens for scripts and the desktop
 * and mobile apps.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { KeyRound, Plus, Ticket, Trash2 } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import Modal from '../../components/Modal'
import { SecretField } from '../../components/SecretField'
import { SETTINGS_CONTENT_MAX_W, SettingsCard, SettingsField, SettingsSection } from '../../components/settings'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn, CardFrameContext, ContentSkeleton, IconButton, Input } from '../../components/ui'
import { ART, PortalPageHeader } from '../art'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { ApiToken } from '../types'

/** One half of "which is which": what a Kiro key is for, and what a token is for. */
function Explainer({ icon, title, body, delay }: { icon: React.ReactNode; title: string; body: string; delay: number }) {
  return (
    <div className="stat-accent relative flex gap-3 overflow-hidden rounded-md border border-border bg-card px-4 py-3.5 animate-rise" style={{ animationDelay: `${delay}ms` }}>
      <span aria-hidden="true" className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent-subtle text-accent">{icon}</span>
      <div className="min-w-0">
        <div className="text-[13.5px] font-semibold text-text-strong">{title}</div>
        <p className="m-0 mt-0.5 text-[12.5px] leading-relaxed text-muted">{body}</p>
      </div>
    </div>
  )
}

function KiroKeyCard() {
  const client = useQueryClient()
  const key = useQuery({ queryKey: QK.kiroKey, queryFn: portalApi.kiroKey })
  const [draft, setDraft] = useState('')
  const [cleared, setCleared] = useState(false)
  const [editing, setEditing] = useState(false)
  const save = useMutation({
    mutationFn: async () => {
      if (cleared) { await portalApi.removeKiroKey(); return null }
      return portalApi.setKiroKey(draft.trim())
    },
    onSuccess: () => {
      setDraft(''); setCleared(false); setEditing(false)
      void client.invalidateQueries({ queryKey: QK.kiroKey })
      void client.invalidateQueries({ queryKey: QK.runAs })
      notify(cleared ? i18nT('privateCrews.keys.kiro_removed') : i18nT('privateCrews.keys.kiro_saved'))
    },
  })
  const dirty = cleared || draft.trim() !== ''
  if (key.isPending) return <ContentSkeleton rows={2} />
  return (
    <SettingsCard>
      <div>
        {/* No hand-off: the field may hold a key the person just pasted. */}
        <ErrorNotice
          message={key.isError ? errorText(key.error, i18nT('privateCrews.keys.kiro_load_failed')) : save.isError ? errorText(save.error, i18nT('privateCrews.keys.kiro_save_failed')) : null}
          className="mb-2"
          noHandoffReason="the field may hold an unsaved credential"
        />
        <SecretField
          label={i18nT('privateCrews.keys.kiro_label')}
          description={i18nT('privateCrews.keys.kiro_description')}
          placeholder={i18nT('privateCrews.keys.kiro_placeholder')}
          isSet={Boolean(key.data?.set)}
          preview={key.data?.hint ? `••••${key.data.hint}` : '••••••••'}
          value={draft}
          onChange={setDraft}
          editing={editing}
          onEditingChange={setEditing}
          cleared={cleared}
          onClearedChange={setCleared}
          replaceLabel={i18nT('privateCrews.keys.kiro_replace')}
        />
        {key.data?.updated_at && !dirty && (
          <div className="mt-1 text-[12px] text-muted" title={when(key.data.updated_at)}>{i18nT('privateCrews.keys.updated', { when: ago(key.data.updated_at) })}</div>
        )}
        {dirty && (
          <div className="mt-2 flex justify-end gap-2">
            <Btn onClick={() => { setDraft(''); setCleared(false); setEditing(false) }}>{i18nT('privateCrews.common.cancel')}</Btn>
            <Btn primary busy={save.isPending} onClick={() => save.mutate()} data-testid="kiro-key-save">{i18nT('privateCrews.common.save')}</Btn>
          </div>
        )}
      </div>
    </SettingsCard>
  )
}

function TokenRow({ token, onRevoke }: { token: ApiToken; onRevoke: () => void }) {
  const lastUsed = token.last_used_at ? i18nT('privateCrews.keys.token_used', { when: ago(token.last_used_at) }) : i18nT('privateCrews.keys.token_never_used')
  return (
    <div className="flex items-center gap-3" data-testid="token-row">
      <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-bg-elevated text-muted"><KeyRound size={15} aria-hidden="true" /></span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold text-text-strong">{token.name}</div>
        <div className="truncate text-[12px] text-muted" title={when(token.created_at)}>
          {i18nT('privateCrews.keys.token_meta', { created: ago(token.created_at), used: lastUsed })}
        </div>
      </div>
      <IconButton aria-label={i18nT('privateCrews.keys.revoke_named', { name: token.name })} onClick={onRevoke} className="mc-touch-hit">
        <Trash2 size={14} />
      </IconButton>
    </div>
  )
}

export function KeysPage() {
  const client = useQueryClient()
  const tokens = useQuery({ queryKey: QK.tokens, queryFn: portalApi.listTokens })
  const { confirm, confirmDialog } = useConfirm()
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState('')
  const [secret, setSecret] = useState<{ name: string; secret: string } | null>(null)
  const create = useMutation({
    mutationFn: () => portalApi.createToken(name.trim()),
    onSuccess: answer => {
      setCreating(false)
      setName('')
      setSecret({ name: answer.token.name, secret: answer.secret })
      void client.invalidateQueries({ queryKey: QK.tokens })
    },
  })
  const revoke = useMutation({
    mutationFn: (token: ApiToken) => portalApi.revokeToken(token.id),
    onSuccess: (_void, token) => {
      void client.invalidateQueries({ queryKey: QK.tokens })
      notify(i18nT('privateCrews.keys.revoked', { name: token.name }))
    },
  })
  const askRevoke = async (token: ApiToken) => {
    const ok = await confirm({
      title: i18nT('privateCrews.keys.revoke_title', { name: token.name }),
      body: i18nT('privateCrews.keys.revoke_body'),
      confirmLabel: i18nT('privateCrews.keys.revoke'),
    })
    if (ok) revoke.mutate(token)
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto pb-8" data-testid="keys-page">
      <PortalPageHeader art={ART.keys} icon={<KeyRound />} title={i18nT('privateCrews.keys.title')} subtitle={i18nT('privateCrews.keys.subtitle')} />
      <div className="px-4 md:px-2">
        <div className={`mb-6 grid gap-2.5 px-0 sm:grid-cols-2 md:px-4 ${SETTINGS_CONTENT_MAX_W}`} data-testid="keys-explainer">
          <Explainer icon={<KeyRound size={16} />} title={i18nT('privateCrews.keys.kiro_section')} body={i18nT('privateCrews.keys.explain_key')} delay={0} />
          <Explainer icon={<Ticket size={16} />} title={i18nT('privateCrews.keys.tokens_section')} body={i18nT('privateCrews.keys.explain_tokens')} delay={60} />
        </div>
        <CardFrameContext.Provider value="grouped">
          <SettingsSection title={i18nT('privateCrews.keys.kiro_section')} description={i18nT('privateCrews.keys.kiro_section_hint')}>
            <KiroKeyCard />
          </SettingsSection>
          <SettingsSection title={i18nT('privateCrews.keys.tokens_section')}>
            <div className="mb-2 flex justify-end">
              <Btn primary onClick={() => setCreating(true)} data-testid="new-token">
                <Plus className="lucide-inline" aria-hidden="true" />
                {i18nT('privateCrews.keys.new_token')}
              </Btn>
            </div>
            <ErrorNotice message={revoke.isError ? errorText(revoke.error, i18nT('privateCrews.keys.revoke_failed')) : null} className="mb-2" noHandoffReason="the portal runs no agent" />
            {tokens.isPending ? <ContentSkeleton rows={2} /> : tokens.isError ? (
              <ErrorNotice message={errorText(tokens.error, i18nT('privateCrews.keys.tokens_load_failed'))} noHandoffReason="the portal runs no agent" />
            ) : (tokens.data?.length ?? 0) === 0 ? (
              <SettingsCard><div className="text-[13px] text-muted">{i18nT('privateCrews.keys.no_tokens')}</div></SettingsCard>
            ) : (
              <SettingsCard>
                {tokens.data!.map(t => <TokenRow key={t.id} token={t} onRevoke={() => { void askRevoke(t) }} />)}
              </SettingsCard>
            )}
          </SettingsSection>
        </CardFrameContext.Provider>
      </div>
      <Modal
        open={creating}
        onClose={() => setCreating(false)}
        title={i18nT('privateCrews.keys.new_token')}
        maxWidth={460}
        footer={(
          <>
            <Btn onClick={() => setCreating(false)}>{i18nT('privateCrews.common.cancel')}</Btn>
            <Btn primary busy={create.isPending} disabled={!name.trim() || create.isPending} onClick={() => create.mutate()} data-testid="create-token">{i18nT('privateCrews.keys.create_token')}</Btn>
          </>
        )}
      >
        <form className="flex flex-col gap-3" onSubmit={e => { e.preventDefault(); if (name.trim()) create.mutate() }}>
          {/* No hand-off: the dialog holds the name being typed. */}
          <ErrorNotice message={create.isError ? errorText(create.error, i18nT('privateCrews.keys.create_failed')) : null} noHandoffReason="unsaved token name" />
          <SettingsField label={i18nT('privateCrews.keys.token_name')} description={i18nT('privateCrews.keys.token_name_hint')} controlId="pcs-token-name">
            <Input id="pcs-token-name" value={name} onChange={e => setName(e.target.value)} autoFocus maxLength={80} />
          </SettingsField>
        </form>
      </Modal>
      <Modal
        open={!!secret}
        onClose={() => setSecret(null)}
        title={i18nT('privateCrews.keys.token_created', { name: secret?.name ?? '' })}
        maxWidth={520}
        footer={<Btn primary onClick={() => setSecret(null)}>{i18nT('privateCrews.common.done')}</Btn>}
      >
        <div className="flex flex-col gap-3" data-testid="token-secret">
          <StatusNotice message={i18nT('privateCrews.keys.token_once')} />
          <CopyCommand><code>{secret?.secret}</code></CopyCommand>
        </div>
      </Modal>
      {confirmDialog}
    </div>
  )
}
