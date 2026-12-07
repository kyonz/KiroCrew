import { useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { Btn, Checkbox, ContentSkeleton, SendBtn } from '../../components/ui'
import { SettingsCard, SettingsField, SettingsInput, SettingsSection, SettingsToggle } from '../../components/settings'
import { useViewerIsNotOwner } from '../../hooks/sharedCrew/useSharedCrew'
import { UPSTREAM_PRODUCT_NAME } from '../../i18n'
import { fmtBytes } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
// Registers the built-in surfaces the hidden-page checklist is built from.
import '../../surfaces/builtins'
import { getBuiltinSurfaces, surfaceLabel, surfacePreviewEnabled } from '../../surfaces/registry'
import { reportForError } from '../../utils/errorReport'
import {
  ASSET_MAX_BYTES,
  WHITE_LABEL_QUERY_KEY,
  type WhiteLabelPatch,
  type WhiteLabelSettings,
} from '../../whiteLabel/settingsTypes'
import { NON_HIDEABLE_SURFACES } from '../../whiteLabel/whiteLabel'
import { BrandingAssetField } from './BrandingAssetField'
import { BrandingPreview } from './BrandingPreview'
import {
  draftFromConfig,
  draftPatch,
  draftProblems,
  refusedField,
  FIELD_PROBLEM_KEYS,
  type BrandingTextDraft,
  type BrandingTextField,
} from './brandingDraft'

/**
 * Settings > Branding: the owner's editor for `dashboard.white_label`.
 *
 * The four text fields share one Save (a half-typed name must not rename the
 * dashboard on every keystroke); the switches, the page checklist and the
 * images write as soon as they change. Every write lands through the gateway's
 * own validation (`PUT /api/white-label`), and the shared `['branding']` read is
 * refetched after it, so the rail, the tab icon and the hidden pages follow
 * without a reload. A new product name in catalog copy needs one: it is applied
 * before the first render.
 *
 * Spec: docs/system-specs/modules/white-label.md ("Frontend").
 */
export function BrandingPanel() {
  const { notOwner, settled } = useViewerIsNotOwner()
  const query = useQuery({
    queryKey: WHITE_LABEL_QUERY_KEY,
    queryFn: () => api.whiteLabelSettings(),
    // Asked once the owner check answers, so a teammate never sends the read.
    // A gateway that does not report the check is a single-owner one.
    enabled: settled && !notOwner,
    retry: false,
  })
  if (notOwner) {
    return <StatusNotice tone="info" testId="branding-owner-only" message={i18nT('pages.settings.brandingPanel.owner_only')} />
  }
  if (query.isPending) return <ContentSkeleton rows={6} />
  if (query.isError) {
    return (
      <div className="flex flex-col items-start gap-2">
        <ErrorNotice
          message={i18nT('pages.settings.brandingPanel.load_failed')}
          report={reportForError(query.error)}
          askAgent
          testId="branding-load-error"
        />
        <Btn type="button" onClick={() => { void query.refetch() }}>{i18nT('pages.settings.brandingPanel.retry')}</Btn>
      </div>
    )
  }
  return <BrandingEditor settings={query.data} />
}

function BrandingEditor({ settings }: { settings: WhiteLabelSettings }) {
  const queryClient = useQueryClient()
  const { config, assets } = settings
  const [draft, setDraft] = useState<BrandingTextDraft>(() => draftFromConfig(config))
  const [saved, setSaved] = useState(false)
  const problems = draftProblems(draft)
  const patch = draftPatch(draft, config)
  const dirty = Object.keys(patch).length > 0
  const ids = { product_name: useId(), short_name: useId(), support_url: useId(), theme_color: useId() }

  const onWritten = (next: WhiteLabelSettings) => {
    queryClient.setQueryData(WHITE_LABEL_QUERY_KEY, next)
    void queryClient.invalidateQueries({ queryKey: ['branding'] })
  }
  const saveText = useMutation({
    mutationFn: (body: WhiteLabelPatch) => api.updateWhiteLabel(body),
    // The draft restarts from what the gateway stored (it trims, for one).
    onSuccess: next => { setDraft(draftFromConfig(next.config)); setSaved(true); onWritten(next) },
  })
  const saveNow = useMutation({
    mutationFn: (body: WhiteLabelPatch) => api.updateWhiteLabel(body),
    onSuccess: onWritten,
  })

  const refused = saveText.error instanceof ApiError ? refusedField(saveText.error.body) : null
  const edit = (field: BrandingTextField) => (value: string) => {
    setSaved(false)
    if (saveText.isError) saveText.reset()
    setDraft(d => ({ ...d, [field]: value }))
  }
  /** The refusal under one field: ours first, then the gateway's. */
  const fieldNotice = (field: BrandingTextField) => {
    const problem = problems[field]
    const message = problem
      ? i18nT(FIELD_PROBLEM_KEYS[problem])
      : refused === field && saveText.error instanceof Error ? saveText.error.message : null
    // No hand-off: the field holds the unsaved draft being fixed.
    return message ? <ErrorNotice id={ids[field]} variant="inline" message={message} testId={`branding-${field}-problem`} /> : null
  }
  const invalid = (field: BrandingTextField) => (problems[field] || refused === field ? ids[field] : undefined)

  const hidden = new Set(config.hidden_surfaces)
  const hideable = getBuiltinSurfaces().filter(s =>
    !NON_HIDEABLE_SURFACES.has(s.navId) && !s.pinnable && (surfacePreviewEnabled(s) || hidden.has(s.navId)))
  const toggleSurface = (navId: string, hide: boolean) => {
    const next = config.hidden_surfaces.filter(id => id !== navId)
    if (hide) next.push(navId)
    saveNow.mutate({ hidden_surfaces: next })
  }
  const busy = saveText.isPending || saveNow.isPending
  const colorShown = draft.theme_color.trim()

  return (
    <div className="flex flex-col gap-4" data-testid="branding-panel">
      <SettingsSection title={i18nT('pages.settings.brandingPanel.identity_section')} description={i18nT('pages.settings.brandingPanel.identity_description')}>
        <SettingsCard>
          <SettingsInput
            label={i18nT('pages.settings.brandingPanel.product_name')}
            hint={i18nT('pages.settings.brandingPanel.product_name_hint')}
            value={draft.product_name}
            onChange={edit('product_name')}
            configKey="dashboard.white_label.product_name"
            invalidMessageId={invalid('product_name')}
            after={fieldNotice('product_name')}
          />
          <SettingsInput
            label={i18nT('pages.settings.brandingPanel.short_name')}
            hint={i18nT('pages.settings.brandingPanel.short_name_hint')}
            value={draft.short_name}
            onChange={edit('short_name')}
            configKey="dashboard.white_label.short_name"
            invalidMessageId={invalid('short_name')}
            after={fieldNotice('short_name')}
          />
          <SettingsInput
            label={i18nT('pages.settings.brandingPanel.support_url')}
            hint={i18nT('pages.settings.brandingPanel.support_url_hint')}
            value={draft.support_url}
            onChange={edit('support_url')}
            configKey="dashboard.white_label.support_url"
            invalidMessageId={invalid('support_url')}
            after={fieldNotice('support_url')}
          />
          <SettingsInput
            label={i18nT('pages.settings.brandingPanel.theme_color')}
            hint={i18nT('pages.settings.brandingPanel.theme_color_hint')}
            value={draft.theme_color}
            onChange={edit('theme_color')}
            configKey="dashboard.white_label.theme_color"
            invalidMessageId={invalid('theme_color')}
            after={<>
              {colorShown && !problems.theme_color && (
                <span
                  className="mt-1 inline-block h-4 w-10 rounded border border-border"
                  style={{ background: colorShown }}
                  data-testid="branding-color-swatch"
                  role="img"
                  aria-label={i18nT('pages.settings.brandingPanel.color_swatch_label')}
                />
              )}
              {fieldNotice('theme_color')}
            </>}
          />
        </SettingsCard>
        <div className="flex max-w-[720px] items-center justify-end gap-3">
          {saved && !dirty && <span role="status" className="text-[12px] text-muted">{i18nT('pages.settings.brandingPanel.saved')}</span>}
          {saveText.isError && !refused && (
            // No hand-off: the draft above is unsaved and the hand-off navigates away.
            <ErrorNotice variant="inline" message={saveText.error instanceof Error ? saveText.error.message : i18nT('pages.settings.brandingPanel.save_failed')} testId="branding-save-error" />
          )}
          <SendBtn
            type="button"
            busy={saveText.isPending}
            disabled={!dirty || busy || Object.keys(problems).length > 0}
            onClick={() => saveText.mutate(patch)}
          >
            {i18nT('pages.settings.brandingPanel.save')}
          </SendBtn>
        </div>
      </SettingsSection>

      <SettingsSection title={i18nT('pages.settings.brandingPanel.assets_section')} description={i18nT('pages.settings.brandingPanel.assets_description', { size: fmtBytes(ASSET_MAX_BYTES) })}>
        <SettingsCard index={1}>
          <BrandingAssetField kind="logo" asset={assets.logo} disabled={busy} />
          <BrandingAssetField kind="favicon" asset={assets.favicon} disabled={busy} />
        </SettingsCard>
      </SettingsSection>

      <SettingsSection title={i18nT('pages.settings.brandingPanel.preview_section')} description={i18nT('pages.settings.brandingPanel.preview_description')}>
        <SettingsCard index={2}>
          <BrandingPreview
            productName={draft.product_name}
            logoUrl={assets.logo?.url ?? ''}
            faviconUrl={assets.favicon?.url ?? ''}
            themeColor={problems.theme_color ? '' : colorShown}
          />
        </SettingsCard>
      </SettingsSection>

      {saveNow.isError && (
        // No hand-off: the Identity draft above may be unsaved.
        <ErrorNotice
          message={saveNow.error instanceof Error ? saveNow.error.message : i18nT('pages.settings.brandingPanel.save_failed')}
          report={reportForError(saveNow.error)}
          testId="branding-switch-error"
        />
      )}

      <SettingsSection title={i18nT('pages.settings.brandingPanel.appearance_section')}>
        <SettingsCard index={3}>
          <SettingsToggle
            label={i18nT('pages.settings.brandingPanel.show_powered_by', { upstream: UPSTREAM_PRODUCT_NAME })}
            description={i18nT('pages.settings.brandingPanel.show_powered_by_desc', { upstream: UPSTREAM_PRODUCT_NAME })}
            checked={config.show_powered_by}
            onChange={v => saveNow.mutate({ show_powered_by: v })}
            busy={saveNow.isPending}
            configKey="dashboard.white_label.show_powered_by"
          />
          <SettingsToggle
            label={i18nT('pages.settings.brandingPanel.lock_theme')}
            description={i18nT('pages.settings.brandingPanel.lock_theme_desc')}
            checked={config.lock_theme}
            onChange={v => saveNow.mutate({ lock_theme: v })}
            busy={saveNow.isPending}
            configKey="dashboard.white_label.lock_theme"
          />
        </SettingsCard>
      </SettingsSection>

      <SettingsSection title={i18nT('pages.settings.brandingPanel.navigation_section')} description={i18nT('pages.settings.brandingPanel.navigation_description')}>
        <SettingsCard index={4}>
          <SettingsField label={i18nT('pages.settings.brandingPanel.hidden_pages')} configKey="dashboard.white_label.hidden_surfaces">
            <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2" data-testid="branding-hidden-surfaces">
              {hideable.map(s => (
                <label key={s.navId} className="flex cursor-pointer items-center gap-2 py-1.5 text-[13px] text-text">
                  <Checkbox
                    checked={hidden.has(s.navId)}
                    disabled={busy}
                    onChange={e => toggleSurface(s.navId, e.target.checked)}
                  />
                  <span>{surfaceLabel(s)}</span>
                </label>
              ))}
            </div>
          </SettingsField>
        </SettingsCard>
      </SettingsSection>
    </div>
  )
}
