/**
 * Settings > Embedding (owner only): the `dashboard.embedding` section that
 * lets a third-party console frame selected dashboard components, the host
 * keys its backend mints tokens with, and a "Try it" minter.
 *
 * Every write goes through `PUT /api/embedding`, which validates and writes
 * `config.json` through the standard config path; the panel shows the
 * gateway's refusal as is. Spec: docs/system-specs/modules/embedding.md.
 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import type { EmbeddingConfig } from '../../api/client/embedding'
import { SettingsCard, SettingsField, SettingsInput, SettingsSection, SettingsToggle } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Btn, Checkbox, FormSkeleton } from '../../components/ui'
import { reportForError } from '../../utils/errorReport'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { EMBED_CATALOG } from '../../embed/catalog'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'
import { embeddingKeys, ORIGIN_EXAMPLE, TTL_MAX_SECONDS, TTL_MIN_SECONDS, originListProblem, originProblemText, parseOriginList, ttlInRange } from './embeddingModel'
import { EmbeddingHosts } from './EmbeddingHosts'
import { EmbeddingTryIt } from './EmbeddingTryIt'

/** The allowed-origins editor: one origin per line, saved as a whole. */
function OriginsEditor({ saved, onSave, busy }: { saved: string[]; onSave: (origins: string[]) => void; busy: boolean }) {
  const [draft, setDraft] = useState<string | null>(null)
  const text = draft ?? saved.join('\n')
  const parsed = parseOriginList(text)
  const problem = originListProblem(parsed)
  const dirty = draft !== null && parsed.join('\n') !== saved.join('\n')
  const problemId = 'embedding-origins-problem'
  return (
    <SettingsInput
      label={i18nT('pages.settings.embedding.origins_label')}
      description={i18nT('pages.settings.embedding.origins_description')}
      value={text}
      onChange={setDraft}
      multiline
      placeholder={ORIGIN_EXAMPLE}
      configKey="dashboard.embedding.allowed_origins"
      invalidMessageId={problem ? problemId : undefined}
      after={(
        <div className="flex flex-col gap-2 mt-2">
          {problem && (
            <StatusNotice tone="warn" testId={problemId} message={originProblemText(problem)} />
          )}
          <div className="flex gap-2">
            <Btn primary disabled={!dirty || !!problem} busy={busy} onClick={() => { onSave(parsed); setDraft(null) }}>
              {i18nT('pages.settings.embedding.origins_save')}
            </Btn>
            {dirty && <Btn onClick={() => setDraft(null)}>{i18nT('pages.settings.embedding.origins_discard')}</Btn>}
          </div>
        </div>
      )}
    />
  )
}

/** The components a token may name; none ticked means every one. */
function ComponentsEditor({ value, onChange, disabled }: { value: string[]; onChange: (next: string[]) => void; disabled: boolean }) {
  return (
    <SettingsField
      label={i18nT('pages.settings.embedding.components_label')}
      description={i18nT('pages.settings.embedding.components_description')}
      configKey="dashboard.embedding.components"
    >
      <div className="flex flex-wrap gap-x-4 gap-y-2" role="group" aria-label={i18nT('pages.settings.embedding.components_label')}>
        {EMBED_CATALOG.map(entry => (
          <label key={entry.id} className="inline-flex items-center gap-1.5 text-[13px] text-text">
            <Checkbox
              checked={value.includes(entry.id)}
              disabled={disabled}
              onChange={e => onChange(e.target.checked ? [...value, entry.id] : value.filter(id => id !== entry.id))}
            />
            {i18nT(entry.labelKey)}
          </label>
        ))}
      </div>
    </SettingsField>
  )
}

/** Token lifetime in seconds, saved on blur when in range. */
function TtlEditor({ saved, onSave, disabled }: { saved: number; onSave: (ttl: number) => void; disabled: boolean }) {
  const [draft, setDraft] = useState<string | null>(null)
  const text = draft ?? String(saved)
  const seconds = Number(text)
  const valid = ttlInRange(seconds)
  const problemId = 'embedding-ttl-problem'
  return (
    <SettingsInput
      label={i18nT('pages.settings.embedding.ttl_label')}
      description={i18nT('pages.settings.embedding.ttl_description', { min: fmtNumber(TTL_MIN_SECONDS), max: fmtNumber(TTL_MAX_SECONDS) })}
      type="number"
      min={TTL_MIN_SECONDS}
      max={TTL_MAX_SECONDS}
      step={60}
      value={text}
      disabled={disabled}
      onChange={setDraft}
      onBlur={() => {
        if (draft === null) return
        if (valid && seconds !== saved) onSave(seconds)
        if (valid) setDraft(null)
      }}
      configKey="dashboard.embedding.token_ttl_seconds"
      invalidMessageId={valid ? undefined : problemId}
      after={valid ? undefined : (
        <StatusNotice tone="warn" testId={problemId} message={i18nT('pages.settings.embedding.ttl_invalid', { min: fmtNumber(TTL_MIN_SECONDS), max: fmtNumber(TTL_MAX_SECONDS) })} />
      )}
    />
  )
}

export function EmbeddingPanel() {
  const owner = useViewerIsNotOwner()
  const queryClient = useQueryClient()
  const config = useQuery({ queryKey: embeddingKeys.config, queryFn: () => api.embeddingConfig(), enabled: owner.owner })
  const save = useMutation({
    mutationFn: (patch: Partial<EmbeddingConfig>) => api.updateEmbeddingConfig(patch),
    onSuccess: next => queryClient.setQueryData(embeddingKeys.config, next),
  })

  if (owner.notOwner) {
    return <StatusNotice tone="info" testId="embedding-owner-only" message={i18nT('pages.settings.embedding.owner_only')} />
  }
  if (owner.failed) {
    return (
      <ErrorNotice
        testId="embedding-owner-check-failed"
        message={i18nT('pages.settings.embedding.load_failed')}
        report={reportForError(owner.error)}
        actions={<Btn onClick={() => void owner.retry()}>{i18nT('pages.settings.embedding.retry')}</Btn>}
        askAgent
      />
    )
  }
  if (config.isPending) return <FormSkeleton rows={['toggle', 'field', 'field', 'field', 'toggle']} />
  if (config.isError) {
    return (
      <ErrorNotice
        testId="embedding-load-failed"
        message={i18nT('pages.settings.embedding.load_failed')}
        report={reportForError(config.error)}
        actions={<Btn onClick={() => void config.refetch()}>{i18nT('pages.settings.embedding.retry')}</Btn>}
        askAgent
      />
    )
  }
  const cfg = config.data
  const write = (patch: Partial<EmbeddingConfig>) => save.mutate(patch)
  const off = !cfg.enabled

  return (
    <div data-testid="embedding-panel">
      <SettingsSection title={i18nT('pages.settings.embedding.section_access')} description={i18nT('pages.settings.embedding.section_access_description')}>
        <SettingsCard>
          <SettingsToggle
            label={i18nT('pages.settings.embedding.enabled_label')}
            description={i18nT('pages.settings.embedding.enabled_description')}
            checked={cfg.enabled}
            busy={save.isPending}
            onChange={enabled => write({ enabled })}
            configKey="dashboard.embedding.enabled"
          />
          <OriginsEditor saved={cfg.allowed_origins} busy={save.isPending} onSave={allowed_origins => write({ allowed_origins })} />
          <ComponentsEditor value={cfg.components} disabled={save.isPending} onChange={components => write({ components })} />
          <TtlEditor saved={cfg.token_ttl_seconds} disabled={save.isPending} onSave={token_ttl_seconds => write({ token_ttl_seconds })} />
          <SettingsToggle
            label={i18nT('pages.settings.embedding.theme_overrides_label')}
            description={i18nT('pages.settings.embedding.theme_overrides_description')}
            checked={cfg.allow_theme_overrides}
            busy={save.isPending}
            onChange={allow_theme_overrides => write({ allow_theme_overrides })}
            configKey="dashboard.embedding.allow_theme_overrides"
          />
        </SettingsCard>
        {save.isError && (
          <ErrorNotice
            testId="embedding-save-failed"
            message={i18nT('pages.settings.embedding.save_failed')}
            report={reportForError(save.error)}
            onDismiss={() => save.reset()}
            askAgent
          />
        )}
      </SettingsSection>
      <EmbeddingHosts allowedOrigins={cfg.allowed_origins} />
      <EmbeddingTryIt config={cfg} disabledReason={off ? i18nT('pages.settings.embedding.try_disabled') : null} />
    </div>
  )
}
