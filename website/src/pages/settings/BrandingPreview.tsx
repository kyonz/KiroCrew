import { useState } from 'react'
import { i18nT } from '../../i18n/t'
import { getProductName } from '../../i18n'
import { useOptionalTheme } from '../../hooks/useTheme'
import { deriveBrandAccent } from '../../whiteLabel/brandAccent'

/**
 * A miniature of the dashboard's top bar and browser tab under the branding
 * being edited: the logo, the product name and the brand colour, read from the
 * unsaved draft so a change shows before it is saved. While the brand accent is
 * on, the sample button wears the accent derived from that colour for the
 * painted mode (`whiteLabel/brandAccent.ts`); otherwise the theme's own.
 *
 * Drawn from theme tokens; the only literal colour is the operator's own brand
 * colour, which is the thing being previewed.
 */
export function BrandingPreview({ productName, logoUrl, faviconUrl, themeColor, brandAccent = true }: {
  productName: string
  logoUrl: string
  faviconUrl: string
  themeColor: string
  brandAccent?: boolean
}) {
  const name = productName.trim() || getProductName()
  const mode = useOptionalTheme()?.theme ?? 'dark'
  const accent = brandAccent ? deriveBrandAccent(themeColor, mode) : null
  return (
    <div className="flex flex-col gap-2 py-2" data-testid="branding-preview" aria-label={i18nT('pages.settings.brandingPanel.preview_label')} role="img">
      {/* The browser tab: favicon and title, on the brand colour's toolbar. */}
      <div
        className="flex items-center gap-2 rounded-t-lg border border-border px-3 py-1.5"
        style={{ background: themeColor || 'var(--bg-accent)' }}
        data-testid="branding-preview-toolbar"
      >
        <div className="flex min-w-0 max-w-[60%] items-center gap-1.5 rounded-md bg-bg px-2 py-1">
          <PreviewImage src={faviconUrl || logoUrl} className="h-3.5 w-3.5 rounded-sm" />
          <span className="truncate text-[12px] text-text" data-testid="branding-preview-tab-title">{name}</span>
        </div>
      </div>
      {/* The rail's brand row. */}
      <div className="flex items-center gap-2.5 rounded-b-lg border border-t-0 border-border bg-bg-accent px-3 py-2.5">
        <PreviewImage src={logoUrl} className="h-7 w-7 rounded-lg object-cover" />
        <span className="truncate text-[14px] font-semibold text-text-strong" data-testid="branding-preview-name">{name}</span>
        <span
          className="ml-auto shrink-0 rounded-md px-2.5 py-1 text-[12px] font-medium"
          style={{ background: accent?.['--accent'] ?? 'var(--accent)', color: accent?.['--accent-fg'] ?? 'var(--accent-fg)' }}
          data-testid="branding-preview-accent"
          data-accent={accent?.['--accent'] ?? ''}
        >
          {i18nT('pages.settings.brandingPanel.preview_accent_sample')}
        </span>
      </div>
    </div>
  )
}

/** The stock logo stands in for an image that is missing or fails to load. */
function PreviewImage({ src, className }: { src: string; className: string }) {
  const [failed, setFailed] = useState<string | null>(null)
  const shown = src && failed !== src ? src : '/logo.png'
  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- `onError` is the image's load-failure hook, not a user interaction; the image is decorative
    <img src={shown} alt="" className={`${className} shrink-0 bg-bg-hover`} onError={() => setFailed(src)} />
  )
}
