/**
 * Settings > Run as: whose Kiro key a Crew runs with. Its owner's own key, or
 * a service account the organization holds a key for, per kind of Crew, and
 * which is the default for a new one. A service account may also hold another
 * agent harness's key (an Anthropic API key for Claude Code), which is how that
 * harness reaches a team Crew: the owner's own sign-in never does.
 */
import { useEffect, useState } from 'react'
import { KeyRound, Pencil, Plus, Trash2 } from 'lucide-react'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import SimpleSelect from '../../components/SimpleSelect'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsCard, SettingsField, SettingsGroupHeader, SettingsToggle } from '../../components/settings'
import { Badge, Btn, EmptyState, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { CrewKind, StoredSecret } from '../types'
import { CardHead, CARD_TITLE_ROW, GroupHeaderRow, ListField, SecretDocField, SectionFrame, TextField } from './fields'
import { type Doc, ID_PATTERN, clone, isStored, list, obj, str, useSectionEditor } from './useSectionEditor'

const KINDS: CrewKind[] = ['personal', 'team']
const KIND_LABEL: Record<CrewKind, string> = {
  personal: 'privateCrews.crew.kind_personal',
  team: 'privateCrews.crew.kind_team',
}
export const KEY_VAR = 'KIRO_API_KEY'
/** Claude Code's key (`ANTHROPIC_API_KEY`, its `server_credential_env` on the gateway). */
export const ANTHROPIC_KEY_VAR = 'ANTHROPIC_API_KEY'

/** The harness keys a service account holds, each a write-only field and a card line. */
const CREDENTIALS: { env: string; label: () => string; hint: () => string; set: (hint: string) => string }[] = [
  {
    env: KEY_VAR,
    label: () => i18nT('privateCrews.runAsSettings.api_key'),
    hint: () => i18nT('privateCrews.runAsSettings.api_key_hint'),
    set: hint => i18nT('privateCrews.runAsSettings.kiro_key_set', { hint }),
  },
  {
    env: ANTHROPIC_KEY_VAR,
    label: () => i18nT('privateCrews.runAsSettings.anthropic_key'),
    hint: () => i18nT('privateCrews.runAsSettings.anthropic_key_hint'),
    set: hint => i18nT('privateCrews.runAsSettings.anthropic_key_set', { hint }),
  },
]
const CREDENTIAL_VARS = CREDENTIALS.map(c => c.env)

/** One card line per key the account holds ("Kiro key ••••abcd · Anthropic key ••••wxyz"). */
function keysLine(env: Doc, secrets: Record<string, StoredSecret>): string {
  const parts = CREDENTIALS.flatMap(({ env: name, set }) => {
    const value = env[name]
    if (!value) return []
    if (typeof value === 'string' && !isStored(value)) return [`${name}: ${value}`]
    const stored = isStored(value) ? secrets[value.slice(6)] : undefined
    return [set(`••••${stored?.hint ?? ''}`)]
  })
  return parts.length ? parts.join(' · ') : i18nT('privateCrews.runAsSettings.key_missing')
}

const kindsOf = (v: unknown): CrewKind[] => (Array.isArray(v) ? KINDS.filter(k => v.includes(k)) : KINDS)

function KindToggles({ value, onChange }: { value: CrewKind[]; onChange: (kinds: CrewKind[]) => void }) {
  return (
    <>
      {KINDS.map(k => (
        <SettingsToggle
          key={k}
          label={i18nT(KIND_LABEL[k])}
          checked={value.includes(k)}
          onChange={on => onChange(KINDS.filter(x => (x === k ? on : value.includes(x))))}
        />
      ))}
    </>
  )
}

function AccountDialog({ initial, editingId, takenIds, secrets, onClose, onApply }: {
  initial: Doc | null
  editingId: string | null
  takenIds: string[]
  secrets: Record<string, StoredSecret>
  onClose: () => void
  onApply: (a: Doc) => void
}) {
  const [draft, setDraft] = useState<Doc>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  useEffect(() => { if (initial) { setDraft(clone(initial)); setErrors({}) } }, [initial])
  const edit = (fn: (d: Doc) => void) => setDraft(d => { const n = clone(d); fn(n); return n })
  const env = obj(draft.env)
  const editEnv = (fn: (e: Doc) => void) => edit(d => { const e = obj(d.env); fn(e); if (Object.keys(e).length) d.env = e; else delete d.env })
  const others = Object.keys(env).filter(k => !CREDENTIAL_VARS.includes(k))
  const id = str(draft.id)
  const apply = () => {
    const found: Record<string, string> = {}
    if (!id) found.id = i18nT('privateCrews.settings.field_required')
    else if (!ID_PATTERN.test(id)) found.id = i18nT('privateCrews.settings.id_invalid')
    else if (takenIds.includes(id)) found.id = i18nT('privateCrews.settings.id_taken')
    if (kindsOf(draft.kinds).length === 0) found.kinds = i18nT('privateCrews.runAsSettings.kinds_required')
    setErrors(found)
    if (Object.keys(found).length) return
    const out = clone(draft)
    if (kindsOf(out.kinds).length === KINDS.length) delete out.kinds
    onApply(out)
  }
  return (
    <Modal
      open={!!initial}
      onClose={onClose}
      guardAccidentalDismiss
      maxWidth={560}
      title={editingId ? i18nT('privateCrews.runAsSettings.edit_title', { name: str(draft.name) || id }) : i18nT('privateCrews.runAsSettings.add_title')}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('privateCrews.common.cancel')}</Btn>
          <Btn primary onClick={apply} data-testid="account-apply">{editingId ? i18nT('privateCrews.settings.apply') : i18nT('privateCrews.runAsSettings.add')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-1" data-testid="service-account-dialog">
        <div className="grid items-start gap-x-4 sm:grid-cols-2">
          <TextField doc={draft} field="id" onEdit={edit} required error={errors.id} disabled={!!editingId} label={i18nT('privateCrews.settings.field_id')} description={editingId ? i18nT('privateCrews.settings.id_fixed') : i18nT('privateCrews.runAsSettings.id_hint')} />
          <TextField doc={draft} field="name" onEdit={edit} label={i18nT('privateCrews.settings.field_name')} />
        </div>
        <TextField doc={draft} field="description" onEdit={edit} label={i18nT('privateCrews.runAsSettings.description')} description={i18nT('privateCrews.runAsSettings.description_hint')} />
        {CREDENTIALS.map(c => (
          <SecretDocField key={c.env} doc={env} field={c.env} onEdit={editEnv} label={c.label()} description={c.hint()} secrets={secrets} />
        ))}
        {others.length > 0 && <p className="text-[12px] text-muted">{i18nT('privateCrews.runAsSettings.other_env', { names: others.join(', ') })}</p>}
        <SettingsGroupHeader size="sm" title={i18nT('privateCrews.runAsSettings.kinds')} />
        <KindToggles value={kindsOf(draft.kinds)} onChange={k => edit(d => { d.kinds = k })} />
        {/* No hand-off: the dialog holds the account being configured. */}
        <ErrorNotice variant="inline" message={errors.kinds ?? null} testId="field-error" noHandoffReason="unsaved service account draft" />
        <ListField doc={draft} field="groups" onEdit={edit} label={i18nT('privateCrews.runAsSettings.groups')} description={i18nT('privateCrews.runAsSettings.groups_hint')} />
      </div>
    </Modal>
  )
}

/** Leave out what equals the defaults, so a saved section reads like a hand-written one. */
export function runAsOutgoing(doc: Doc): Doc {
  const out = clone(doc)
  const owner = obj(out.owner)
  if (Array.isArray(owner.kinds) && kindsOf(owner.kinds).length === KINDS.length) delete owner.kinds
  if (Object.keys(owner).length) out.owner = owner; else delete out.owner
  if (!Object.keys(obj(out.defaults)).length) delete out.defaults
  if (!(Array.isArray(out.service_accounts) && out.service_accounts.length)) delete out.service_accounts
  return out
}

export function RunAsSection() {
  const editor = useSectionEditor('run_as')
  const { doc, update, view } = editor
  const { confirm, confirmDialog } = useConfirm()
  const [dialog, setDialog] = useState<{ initial: Doc; index: number | null } | null>(null)
  const accounts = (Array.isArray(doc.service_accounts) ? doc.service_accounts : []).map(obj)
  const ownerKinds = kindsOf(obj(doc.owner).kinds)
  const defaults = obj(doc.defaults)
  const secrets = view?.secrets ?? {}

  const optionsFor = (kind: CrewKind) => {
    const values: string[] = []
    const labels: string[] = []
    if (ownerKinds.includes(kind)) { values.push('owner'); labels.push(i18nT('privateCrews.runAs.owner_key')) }
    for (const a of accounts) {
      if (kindsOf(a.kinds).includes(kind) && list(a.groups).length === 0) { values.push(`service:${str(a.id)}`); labels.push(str(a.name) || str(a.id)) }
    }
    return { values, labels }
  }
  const remove = async (i: number) => {
    const a = accounts[i]
    const ok = await confirm({
      title: i18nT('privateCrews.runAsSettings.remove_title', { name: str(a.name) || str(a.id) }),
      body: i18nT('privateCrews.runAsSettings.remove_body'),
      confirmLabel: i18nT('privateCrews.settings.remove'),
    })
    if (ok) update(d => { d.service_accounts = accounts.filter((_, j) => j !== i) })
  }

  return (
    <SectionFrame editor={editor} outgoing={runAsOutgoing} title={i18nT('privateCrews.settingsNav.run_as')} description={i18nT('privateCrews.runAsSettings.body')}>
      <SettingsGroupHeader title={i18nT('privateCrews.runAsSettings.owner_title')} description={i18nT('privateCrews.runAsSettings.owner_hint')} />
      <SettingsCard>
        <KindToggles value={ownerKinds} onChange={k => update(d => { const o = obj(d.owner); o.kinds = k; d.owner = o })} />
      </SettingsCard>
      <GroupHeaderRow
        title={i18nT('privateCrews.runAsSettings.accounts')}
        description={i18nT('privateCrews.runAsSettings.accounts_hint')}
        action={(
          <Btn primary onClick={() => setDialog({ initial: { id: '', name: '' }, index: null })} data-testid="add-service-account">
            <Plus className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.runAsSettings.add')}
          </Btn>
        )}
      />
      {accounts.length === 0 ? (
        <EmptyState icon={<KeyRound size={26} />} title={i18nT('privateCrews.runAsSettings.empty_title')} subtitle={i18nT('privateCrews.runAsSettings.empty_body')} />
      ) : accounts.map((a, i) => {
        const id = str(a.id)
        return (
          <SettingsCard key={id || i} index={i}>
            <CardHead
              title={(
                <span className={CARD_TITLE_ROW}>
                  {str(a.name) || id}
                  {kindsOf(a.kinds).map(k => <Badge key={k} variant="muted">{i18nT(KIND_LABEL[k])}</Badge>)}
                  {list(a.groups).map(g => <Badge key={g} variant="aim">{g}</Badge>)}
                </span>
              )}
              subtitle={keysLine(obj(a.env), secrets)}
            >
              <IconButton aria-label={i18nT('privateCrews.settings.edit_named', { name: str(a.name) || id })} onClick={() => setDialog({ initial: a, index: i })}><Pencil size={14} /></IconButton>
              <IconButton aria-label={i18nT('privateCrews.settings.remove_named', { name: str(a.name) || id })} onClick={() => { void remove(i) }}><Trash2 size={14} /></IconButton>
            </CardHead>
            {str(a.description) && <div className="text-[12px] text-muted">{str(a.description)}</div>}
          </SettingsCard>
        )
      })}
      <SettingsGroupHeader title={i18nT('privateCrews.runAsSettings.defaults_title')} description={i18nT('privateCrews.runAsSettings.defaults_hint')} />
      <SettingsCard>
        {KINDS.map(kind => {
          const { values, labels } = optionsFor(kind)
          return (
            <SettingsField key={kind} label={i18nT(KIND_LABEL[kind])} layout="inline-auto">
              <SimpleSelect
                aria-label={i18nT(KIND_LABEL[kind])}
                options={values}
                optionLabels={labels}
                value={str(defaults[kind]) || values[0] || ''}
                triggerFallback={i18nT('privateCrews.runAsSettings.no_default')}
                onChange={v => update(d => { const def = obj(d.defaults); def[kind] = v; d.defaults = def })}
              />
            </SettingsField>
          )
        })}
      </SettingsCard>
      <AccountDialog
        initial={dialog?.initial ?? null}
        editingId={dialog && dialog.index !== null ? str(dialog.initial.id) : null}
        takenIds={accounts.filter((_, i) => i !== dialog?.index).map(a => str(a.id))}
        secrets={secrets}
        onClose={() => setDialog(null)}
        onApply={a => {
          const index = dialog?.index ?? null
          update(d => {
            const next = accounts.slice()
            if (index === null) next.push(a)
            else next[index] = a
            d.service_accounts = next
          })
          setDialog(null)
        }}
      />
      {confirmDialog}
    </SectionFrame>
  )
}
