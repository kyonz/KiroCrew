/**
 * Settings > Embedding, Try it: mint one short-lived token for an allowed
 * origin with the owner's own session, and get a host page fragment to paste.
 * A production host mints with a host key from its own backend instead.
 */
import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { Copy, Sparkles } from 'lucide-react'
import { api } from '../../api/client'
import type { EmbeddingConfig } from '../../api/client/embedding'
import { SettingsCard, SettingsSection, SettingsSelect } from '../../components/settings'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Btn } from '../../components/ui'
import { reportForError } from '../../utils/errorReport'
import { copyToClipboard } from '../../utils/clipboard'
import { uiLocation } from '../../uiLocations/uiLocation'
import { EMBED_CATALOG, type EmbedComponentId } from '../../embed/catalog'
import { i18nT } from '../../i18n/t'
import { fmtDateTime } from '../../i18n/format'
import { embedSnippet } from '../../embed/embedSnippet'

export function EmbeddingTryIt({ config, disabledReason }: { config: EmbeddingConfig; disabledReason: string | null }) {
  const components = EMBED_CATALOG.filter(e => config.components.length === 0 || config.components.includes(e.id))
  const [origin, setOrigin] = useState<string>('')
  const [component, setComponent] = useState<EmbedComponentId | ''>('')
  const [copied, setCopied] = useState<boolean | null>(null)
  const chosenOrigin = config.allowed_origins.includes(origin) ? origin : config.allowed_origins[0] ?? ''
  const chosenComponent = components.find(c => c.id === component)?.id ?? components[0]?.id ?? null
  const mint = useMutation({
    // Unscoped beyond the config: one trial token can frame every allowed
    // component, which is what a side-by-side test page (examples/host.html) needs.
    mutationFn: () => api.mintEmbedToken({ origin: chosenOrigin }),
    onSuccess: () => setCopied(null),
  })
  const snippet = mint.data && chosenComponent
    ? embedSnippet({ gatewayOrigin: window.location.origin, component: chosenComponent, token: mint.data.token })
    : null
  const blocked = disabledReason ?? (config.allowed_origins.length === 0 ? i18nT('pages.settings.embedding.try_no_origins') : null)

  return (
    <SettingsSection title={i18nT('pages.settings.embedding.section_try')} description={i18nT('pages.settings.embedding.section_try_description')}>
      <SettingsCard index={2}>
        {blocked ? <StatusNotice tone="info" testId="embedding-try-blocked" message={blocked} /> : (
          <>
            <SettingsSelect
              label={i18nT('pages.settings.embedding.try_origin_label')}
              value={chosenOrigin}
              options={config.allowed_origins}
              onChange={setOrigin}
              settingId="embedding.try.origin"
            />
            <SettingsSelect
              label={i18nT('pages.settings.embedding.try_component_label')}
              value={chosenComponent ?? ''}
              options={components.map(c => c.id)}
              optionLabels={components.map(c => i18nT(c.labelKey))}
              onChange={v => setComponent(v as EmbedComponentId)}
              settingId="embedding.try.component"
            />
            <div className="py-2">
              <Btn primary busy={mint.isPending} disabled={!chosenComponent} onClick={() => mint.mutate()} {...uiLocation('embedding.try-it')}>
                <Sparkles className="lucide-inline" aria-hidden="true" />
                {i18nT('pages.settings.embedding.try_mint')}
              </Btn>
            </div>
            {mint.isError && (
              <ErrorNotice
                testId="embedding-try-failed"
                message={i18nT('pages.settings.embedding.try_failed')}
                report={reportForError(mint.error)}
                onDismiss={() => mint.reset()}
                askAgent
              />
            )}
            {snippet && mint.data && (
              <div className="flex flex-col gap-2 pb-2" data-testid="embedding-try-snippet">
                <div className="text-[12px] text-muted">
                  {i18nT('pages.settings.embedding.try_expires', { when: fmtDateTime(mint.data.expires_at * 1000) })}
                </div>
                <pre className="whitespace-pre-wrap break-all rounded-md border border-border bg-bg-elevated px-2 py-1.5 font-mono text-[12px] text-text">{snippet}</pre>
                <div className="flex items-center gap-2">
                  <Btn onClick={() => void copyToClipboard(snippet).then(setCopied)}>
                    <Copy className="lucide-inline" aria-hidden="true" />
                    {i18nT('pages.settings.embedding.try_copy')}
                  </Btn>
                  <span className="text-[12px] text-muted" aria-live="polite">
                    {copied === true ? i18nT('pages.settings.embedding.copied') : copied === false ? i18nT('pages.settings.embedding.copy_failed') : ''}
                  </span>
                </div>
              </div>
            )}
          </>
        )}
      </SettingsCard>
    </SettingsSection>
  )
}
