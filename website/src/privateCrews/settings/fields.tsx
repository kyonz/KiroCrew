/**
 * The settings sections' building blocks, on the dashboard's own Settings
 * primitives (`SettingsSection`, `SettingsCard`, `SettingsInput`,
 * `SettingsToggle`, `SecretField`): the frame with its source badge and save
 * bar, and the fields that edit a section's JSON document.
 */
import { useEffect, useState, type ReactNode } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { RotateCcw } from 'lucide-react'
import { CopyCommand } from '../../components/agentHarness/CopyCommand'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { SecretField } from '../../components/SecretField'
import { useConfirm } from '../../components/ConfirmDialog'
import { SETTINGS_CONTENT_MAX_W, SettingsField, SettingsInput, SettingsSection } from '../../components/settings'
import { Badge, Btn, FormSkeleton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { notify } from '../notify'
import { errorText } from '../queries'
import { ago, when } from '../time'
import type { StoredSecret } from '../types'
import { type Doc, type SectionEditor, isStored, list, secretValue, setOrDelete, str } from './useSectionEditor'

function SourceBadge({ editor }: { editor: SectionEditor }) {
  const view = editor.view
  if (!view) return null
  const label = view.source === 'saved'
    ? i18nT('privateCrews.settings.source_saved')
    : view.source === 'file' ? i18nT('privateCrews.settings.source_file') : i18nT('privateCrews.settings.source_default')
  return (
    <Badge variant={view.source === 'saved' ? 'ok' : view.source === 'file' ? 'aim' : 'muted'} title={view.updated_at ? when(view.updated_at) : undefined} data-testid="settings-source">
      {label}
    </Badge>
  )
}

/**
 * A section: heading, where its values come from, its form, and the save bar.
 * `outgoing` tidies the draft before it is sent; `extraDirty` counts edits the
 * draft does not hold yet.
 */
export function SectionFrame({ editor, title, description, children, outgoing, readOnly = false }: {
  editor: SectionEditor
  title: string
  description: string
  children: ReactNode
  outgoing?: (doc: Doc) => Doc
  readOnly?: boolean
}) {
  const { confirm, confirmDialog } = useConfirm()
  const view = editor.view
  const save = async () => {
    if (await editor.save(outgoing ? outgoing(editor.doc) : editor.doc)) notify(i18nT('privateCrews.settings.saved'))
  }
  const revert = async () => {
    const ok = await confirm({
      title: i18nT('privateCrews.settings.revert_title'),
      body: view?.file_sets ? i18nT('privateCrews.settings.revert_body_file') : i18nT('privateCrews.settings.revert_body_default'),
      confirmLabel: i18nT('privateCrews.settings.revert_confirm'),
    })
    if (ok && await editor.revert()) notify(i18nT('privateCrews.settings.reverted'))
  }
  return (
    <div data-testid="settings-section" className="pb-24">
      <SettingsSection title={title} description={description} badge={<SourceBadge editor={editor} />}>
        {editor.isPending ? <FormSkeleton rows={['field', 'field', 'toggle', 'field']} /> : editor.loadError && !view ? (
          <ErrorNotice
            message={errorText(editor.loadError, i18nT('privateCrews.settings.load_failed'))}
            askAgent
            actions={<Btn onClick={editor.refetch}>{i18nT('privateCrews.common.retry')}</Btn>}
          />
        ) : (
          // Keyed on the save: fields that hold local state (a secret's typed
          // value, a list's text) start over from what the server answered.
          <div className="flex flex-col gap-4" key={`${view?.updated_at ?? 0}:${view?.source ?? ''}:${editor.generation}`}>
            {view?.source === 'saved' && view.file_sets && <StatusNotice tone="info" message={i18nT('privateCrews.settings.file_also_sets')} />}
            {children}
          </div>
        )}
      </SettingsSection>
      {view && !readOnly && (
        <div className={`sticky bottom-3 z-10 mt-4 px-4 ${SETTINGS_CONTENT_MAX_W}`}>
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card/95 px-4 py-2.5 shadow-lg backdrop-blur-xs">
            <span className="min-w-0 flex-1 text-[12px] text-muted">
              {editor.dirty
                ? i18nT('privateCrews.settings.unsaved')
                : view.updated_at ? i18nT('privateCrews.settings.saved_when', { when: ago(view.updated_at) }) : i18nT('privateCrews.settings.applies_now')}
            </span>
            {/* No hand-off: the form above holds unsaved settings. */}
            <ErrorNotice variant="inline" message={editor.saveError ? errorText(editor.saveError, i18nT('privateCrews.settings.save_failed')) : null} noHandoffReason="unsaved settings draft" />
            {view.source === 'saved' && !editor.dirty && (
              <Btn onClick={() => { void revert() }} busy={editor.reverting} className="!border-transparent">
                <RotateCcw className="lucide-inline" aria-hidden="true" />
                {view.file_sets ? i18nT('privateCrews.settings.revert_file') : i18nT('privateCrews.settings.revert_default')}
              </Btn>
            )}
            {editor.dirty && <Btn onClick={editor.reset}>{i18nT('privateCrews.settings.discard')}</Btn>}
            <Btn primary disabled={!editor.dirty || editor.saving} busy={editor.saving} onClick={() => { void save() }} data-testid="settings-save">
              {i18nT('privateCrews.common.save')}
            </Btn>
          </div>
        </div>
      )}
      {confirmDialog}
    </div>
  )
}

/** A text value of the document, removed when emptied. */
export function TextField({ doc, field, onEdit, label, description, multiline, disabled }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  multiline?: boolean
  disabled?: boolean
}) {
  return (
    <SettingsInput
      label={label}
      description={description}
      value={str(doc[field])}
      multiline={multiline}
      disabled={disabled}
      onChange={v => onEdit(d => setOrDelete(d, field, v))}
    />
  )
}

/** A whole number of the document, kept within `min`..`max`. */
export function NumberField({ doc, field, onEdit, label, description, min, max }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  min: number
  max: number
}) {
  const value = typeof doc[field] === 'number' ? String(doc[field]) : ''
  return (
    <SettingsInput
      label={label}
      description={description}
      type="number"
      min={min}
      max={max}
      value={value}
      onChange={v => onEdit(d => {
        const n = Number.parseInt(v, 10)
        setOrDelete(d, field, Number.isFinite(n) ? Math.max(min, Math.min(max, n)) : undefined)
      })}
    />
  )
}

/**
 * A list of strings typed comma-separated. The text is kept while typing (a
 * trailing comma must survive a keystroke) and parsed into the document.
 */
export function ListField({ doc, field, onEdit, label, description, lower = false }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  lower?: boolean
}) {
  const joined = list(doc[field]).join(', ')
  const [text, setText] = useState(joined)
  useEffect(() => {
    // Adopt an outside change (load, discard), never re-format what is being typed.
    setText(current => (parse(current, lower).join(', ') === joined ? current : joined))
  }, [joined, lower])
  return (
    <SettingsInput
      label={label}
      description={description}
      value={text}
      onChange={v => {
        setText(v)
        onEdit(d => setOrDelete(d, field, parse(v, lower)))
      }}
    />
  )
}

function parse(text: string, lower: boolean): string[] {
  return text.split(',').map(s => (lower ? s.trim().toLowerCase() : s.trim())).filter(Boolean)
}

/**
 * A write-only secret of the document. A stored one (`vault:<name>`) shows
 * masked with its hint; typing replaces it (`{set}`), removing deletes it.
 */
export function SecretDocField({ doc, field, onEdit, label, description, secrets }: {
  doc: Doc
  field: string
  onEdit: (fn: (d: Doc) => void) => void
  label: string
  description?: string
  secrets: Record<string, StoredSecret>
}) {
  const current = doc[field]
  const [original] = useState(current)
  const [typed, setTyped] = useState(() => (typeof current === 'string' && !isStored(current) ? current : ''))
  const [cleared, setCleared] = useState(false)
  const stored = isStored(original) ? secrets[original.slice(6)] : undefined
  return (
    <SecretField
      label={label}
      description={description ?? i18nT('privateCrews.settings.secret_hint')}
      isSet={isStored(original)}
      preview={stored?.hint ? `••••${stored.hint}` : '••••••••'}
      value={typed}
      onChange={v => {
        setTyped(v)
        onEdit(d => setOrDelete(d, field, secretValue(v) ?? (isStored(original) ? original : undefined)))
      }}
      cleared={cleared}
      onClearedChange={c => {
        setCleared(c)
        onEdit(d => setOrDelete(d, field, c ? undefined : original))
      }}
    />
  )
}

/** An address to register somewhere else, click to copy. */
export function CopyUrl({ label, url }: { label: string; url: string }) {
  if (!url) return null
  return (
    <SettingsField label={label}>
      <CopyCommand><code>{url}</code></CopyCommand>
    </SettingsField>
  )
}

/** A card's own heading row: title, a line under it, and controls on the right. */
export function CardHead({ title, subtitle, children }: { title: ReactNode; subtitle?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex items-start gap-3">
      <div className="min-w-0 flex-1">
        <div className="truncate text-[14px] font-semibold text-text-strong">{title}</div>
        {subtitle && <div className="mt-0.5 truncate text-[12px] text-muted">{subtitle}</div>}
      </div>
      {children && <div className="flex shrink-0 items-center gap-1">{children}</div>}
    </div>
  )
}

/** Disclosure for the rarely changed fields of a card. */
export function Advanced({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false)
  return (
    <div>
      <Btn className="!border-transparent !bg-transparent !px-0 text-muted hover:!text-text" aria-expanded={open} onClick={() => setOpen(o => !o)}>
        {open ? i18nT('privateCrews.settings.advanced_hide') : i18nT('privateCrews.settings.advanced_show')}
      </Btn>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }} className="overflow-hidden">
            <div className="flex flex-col gap-1 pt-1">{children}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
