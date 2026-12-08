/**
 * The short settings sections: Branding (the organization's name, colour,
 * logo and the ghost mascot), Limits, the read-only Server section, and the
 * JSON editor for a section this portal has no form for.
 */
import { useEffect, useState } from 'react'
import { SettingsCard, SettingsField, SettingsToggle } from '../../components/settings'
import { LookingGhost } from '../../assets/onboarding/LookingGhost'
import { BrandingValueProvider } from '../../hooks/useBranding'
import { STOCK_WHITE_LABEL } from '../../whiteLabel/whiteLabel'
import { Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { getProductName } from '../../i18n'
import { i18nT } from '../../i18n/t'
import { safeLogoUrl } from '../branding'
import { deriveBrandAccent } from '../../whiteLabel/brandAccent'
import { useTheme } from '../../hooks/useTheme'
import { NumberField, PortalSettingsSection, SectionFrame, TextField } from './fields'
import { type Doc, str, useSectionEditor } from './useSectionEditor'

const HEX = /^#[0-9a-fA-F]{6}$/

/** The theme's own accent, for the colour picker before one is chosen. */
function themeAccent(): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()
  return HEX.test(value) ? value : '#000000'
}

function BrandPreview({ doc }: { doc: Doc }) {
  const name = str(doc.product_name) || getProductName()
  const logo = safeLogoUrl(str(doc.logo_url))
  const { theme } = useTheme()
  const accent = deriveBrandAccent(str(doc.accent_color), theme)
  const mascot = doc.mascot !== false
  return (
    <div
      aria-label={i18nT('privateCrews.branding.preview')}
      role="img"
      className="flex items-center gap-3 rounded-xl border border-border bg-bg-elevated p-4"
      style={accent ? ({ ...accent } as React.CSSProperties) : undefined}
      data-testid="branding-preview"
    >
      {logo
        ? <img src={logo} alt="" className="h-10 w-10 rounded-md object-contain" />
        : (
          <BrandingValueProvider value={{ botName: name, whiteLabel: { ...STOCK_WHITE_LABEL, mascot } }}>
            <LookingGhost size={40} />
          </BrandingValueProvider>
        )}
      <div className="min-w-0">
        <div className="truncate text-[15px] font-bold uppercase tracking-[.14em] text-text-strong">{name}</div>
        <div className="mt-1 h-1.5 w-24 rounded-full bg-accent" />
      </div>
    </div>
  )
}

export function BrandingSection() {
  const editor = useSectionEditor('branding')
  const { doc, update } = editor
  const color = str(doc.accent_color)
  return (
    <SectionFrame editor={editor} title={i18nT('privateCrews.settingsNav.branding')} description={i18nT('privateCrews.branding.body')}>
      <SettingsCard>
        <TextField doc={doc} field="product_name" onEdit={update} label={i18nT('privateCrews.branding.product_name')} description={i18nT('privateCrews.branding.product_name_hint')} />
        <SettingsField label={i18nT('privateCrews.branding.accent_color')} description={i18nT('privateCrews.branding.accent_hint')} controlId="pcs-accent">
          <div className="flex items-center gap-2">
            <input
              type="color"
              aria-label={i18nT('privateCrews.branding.pick_color')}
              value={HEX.test(color) ? color : themeAccent()}
              onChange={e => update(d => { d.accent_color = e.target.value })}
              className="h-9 w-11 shrink-0 cursor-pointer rounded-md border border-border bg-transparent p-0.5"
            />
            <Input id="pcs-accent" className="font-mono" value={color} onChange={e => update(d => { if (e.target.value) d.accent_color = e.target.value; else delete d.accent_color })} />
          </div>
        </SettingsField>
        <TextField doc={doc} field="logo_url" onEdit={update} label={i18nT('privateCrews.branding.logo_url')} description={i18nT('privateCrews.branding.logo_hint')} />
        <SettingsToggle
          label={i18nT('privateCrews.branding.mascot')}
          description={i18nT('privateCrews.branding.mascot_hint')}
          checked={doc.mascot !== false}
          onChange={v => update(d => { if (v) delete d.mascot; else d.mascot = false })}
        />
        {/* A row of its own, so the card's row padding insets the preview's
            frame; drawn as the row itself, its border sat on the card's. */}
        <div data-testid="branding-preview-row"><BrandPreview doc={doc} /></div>
      </SettingsCard>
    </SectionFrame>
  )
}

export function LimitsSection() {
  const editor = useSectionEditor('limits')
  return (
    <SectionFrame editor={editor} title={i18nT('privateCrews.settingsNav.limits')} description={i18nT('privateCrews.limits.body')}>
      <SettingsCard>
        <NumberField doc={editor.doc} field="crews_per_member" onEdit={editor.update} min={1} max={500} label={i18nT('privateCrews.limits.crews_per_member')} description={i18nT('privateCrews.limits.crews_per_member_hint')} />
      </SettingsCard>
    </SectionFrame>
  )
}

/** The values only `server.json` sets: shown, never edited here. */
export const BOOTSTRAP_KEYS = ['public_url', 'crew_domain', 'region', 'listen', 'tls', 'trusted_proxies', 'hosted_ui', 'dev_login'] as const

export function ServerSection({ bootstrap }: { bootstrap: Record<string, unknown> }) {
  const shown = BOOTSTRAP_KEYS.filter(k => bootstrap[k] !== undefined && bootstrap[k] !== null && bootstrap[k] !== '')
  return (
    <div className="pb-8" data-testid="settings-section">
      <PortalSettingsSection title={i18nT('privateCrews.settingsNav.server')} description={i18nT('privateCrews.serverSettings.body')}>
        <SettingsCard>
          <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-[minmax(140px,max-content)_minmax(0,1fr)]">
            {shown.map(k => (
              <div key={k} className="contents">
                <dt className="font-mono text-[12px] text-muted">{k}</dt>
                <dd className="break-all font-mono text-[13px] text-text-strong">{typeof bootstrap[k] === 'string' ? String(bootstrap[k]) : JSON.stringify(bootstrap[k])}</dd>
              </div>
            ))}
          </dl>
        </SettingsCard>
        <p className="mt-2 px-4 text-[12px] text-muted">{i18nT('privateCrews.serverSettings.restart_hint')}</p>
      </PortalSettingsSection>
    </div>
  )
}

export function JsonSection({ id, title }: { id: string; title: string }) {
  const editor = useSectionEditor(id)
  const [text, setText] = useState('')
  const [invalid, setInvalid] = useState(false)
  const saved = editor.view?.settings
  useEffect(() => { if (saved) { setText(JSON.stringify(saved, null, 2)); setInvalid(false) } }, [saved, editor.generation])
  return (
    <SectionFrame editor={editor} title={title} description={i18nT('privateCrews.jsonSettings.body')}>
      <SettingsCard>
        <SettingsField label={i18nT('privateCrews.jsonSettings.label')} description={i18nT('privateCrews.jsonSettings.hint')} controlId={`pcs-json-${id}`}>
          <textarea
            id={`pcs-json-${id}`}
            spellCheck={false}
            aria-label={i18nT('privateCrews.jsonSettings.label')}
            rows={16}
            value={text}
            onChange={e => {
              setText(e.target.value)
              try {
                const parsed: unknown = JSON.parse(e.target.value)
                const ok = !!parsed && typeof parsed === 'object' && !Array.isArray(parsed)
                setInvalid(!ok)
                if (ok) editor.update(d => { for (const k of Object.keys(d)) delete d[k]; Object.assign(d, parsed) })
              } catch {
                setInvalid(true)
              }
            }}
            className="w-full rounded-md border border-border bg-bg-elevated px-3 py-2 font-mono text-[13px] text-text focus-ring"
          />
        </SettingsField>
        {/* No hand-off: the editor holds the unsaved document. */}
        {invalid && <ErrorNotice impact="partial" message={i18nT('privateCrews.jsonSettings.invalid')} noHandoffReason="unsaved JSON draft" />}
      </SettingsCard>
    </SectionFrame>
  )
}
