import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ImageUp, Trash2 } from 'lucide-react'
import { api } from '../../api/client'
import { Btn } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsField } from '../../components/settings'
import { fmtBytes } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'
import {
  ASSET_ACCEPT,
  ASSET_MAX_BYTES,
  WHITE_LABEL_QUERY_KEY,
  type WhiteLabelAsset,
  type WhiteLabelAssetKind,
} from '../../whiteLabel/settingsTypes'
import { ASSET_PROBLEM_KEYS, assetProblem } from './brandingDraft'

const LABEL_KEY = {
  logo: 'pages.settings.brandingPanel.logo',
  favicon: 'pages.settings.brandingPanel.favicon',
} as const satisfies Record<WhiteLabelAssetKind, string>

const CONFIG_KEY: Record<WhiteLabelAssetKind, string> = {
  logo: 'dashboard.white_label.logo',
  favicon: 'dashboard.white_label.favicon',
}

/**
 * One uploaded image of the white label: its preview, Upload (or Replace) and
 * Remove. Each action writes at once, then re-reads the settings and the
 * branding, so the rail and the tab icon follow without a reload.
 */
export function BrandingAssetField({ kind, asset, disabled }: {
  kind: WhiteLabelAssetKind
  asset: WhiteLabelAsset | null
  disabled?: boolean
}) {
  const queryClient = useQueryClient()
  const input = useRef<HTMLInputElement>(null)
  const [localProblem, setLocalProblem] = useState<string | null>(null)
  const refresh = () => Promise.all([
    queryClient.invalidateQueries({ queryKey: WHITE_LABEL_QUERY_KEY }),
    queryClient.invalidateQueries({ queryKey: ['branding'] }),
  ])
  const upload = useMutation({
    mutationFn: (file: File) => api.uploadWhiteLabelAsset(kind, file),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: () => api.deleteWhiteLabelAsset(kind),
    onSuccess: refresh,
  })
  const busy = upload.isPending || remove.isPending
  const label = i18nT(LABEL_KEY[kind])

  const onPick = (file: File | undefined) => {
    if (input.current) input.current.value = ''
    if (!file) return
    upload.reset()
    remove.reset()
    const problem = assetProblem(file)
    if (problem) {
      setLocalProblem(i18nT(ASSET_PROBLEM_KEYS[problem], { size: fmtBytes(ASSET_MAX_BYTES) }))
      return
    }
    setLocalProblem(null)
    upload.mutate(file)
  }

  const failure = upload.error ?? remove.error
  return (
    <SettingsField label={label} configKey={CONFIG_KEY[kind]}>
      <div className="flex flex-wrap items-center gap-3" data-testid={`branding-asset-${kind}`}>
        <div className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-border bg-bg-hover">
          {asset
            ? <img src={asset.url} alt={i18nT('pages.settings.brandingPanel.asset_preview_alt', { name: label })} className="h-full w-full object-contain" />
            : <ImageUp size={18} className="text-muted" aria-hidden />}
        </div>
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="text-[13px] text-text">
            {asset ? fmtBytes(asset.bytes) : i18nT('pages.settings.brandingPanel.no_asset')}
          </span>
        </div>
        <input
          ref={input}
          type="file"
          accept={ASSET_ACCEPT}
          className="hidden"
          aria-label={label}
          data-testid={`branding-asset-${kind}-input`}
          onChange={e => onPick(e.target.files?.[0])}
        />
        <Btn type="button" disabled={disabled || busy} busy={upload.isPending} onClick={() => input.current?.click()}>
          <ImageUp className="lucide-inline" aria-hidden />
          {i18nT(asset ? 'pages.settings.brandingPanel.replace' : 'pages.settings.brandingPanel.upload')}
        </Btn>
        {asset && (
          <Btn
            type="button"
            danger
            disabled={disabled || busy}
            busy={remove.isPending}
            aria-label={i18nT('pages.settings.brandingPanel.remove_named', { name: label })}
            onClick={() => { setLocalProblem(null); upload.reset(); remove.mutate() }}
          >
            <Trash2 className="lucide-inline" aria-hidden />
            {i18nT('pages.settings.brandingPanel.remove')}
          </Btn>
        )}
      </div>
      {/* No hand-off: the panel's unsaved text draft sits above this field. */}
      <ErrorNotice variant="inline" message={localProblem} testId={`branding-asset-${kind}-problem`} />
      {failure && (
        <ErrorNotice
          title={i18nT(upload.error ? 'pages.settings.brandingPanel.upload_failed' : 'pages.settings.brandingPanel.remove_failed')}
          message={failure instanceof Error && failure.message ? failure.message : i18nT('pages.settings.brandingPanel.no_reason')}
          report={reportForError(failure)}
          testId={`branding-asset-${kind}-error`}
        />
      )}
    </SettingsField>
  )
}
