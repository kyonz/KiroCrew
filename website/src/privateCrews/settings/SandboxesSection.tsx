/**
 * Settings > Sandboxes: the profiles a Crew can run on (a registered runner,
 * a Kubernetes cluster, or E2B), their size and image, and which is default.
 */
import { useEffect, useState } from 'react'
import { Boxes, Pencil, Plus, Trash2, X } from 'lucide-react'
import Modal from '../../components/Modal'
import SegmentedControl from '../../components/SegmentedControl'
import SimpleSelect from '../../components/SimpleSelect'
import { useConfirm } from '../../components/ConfirmDialog'
import { SettingsCard, SettingsField, SettingsGroupHeader } from '../../components/settings'
import { Badge, Btn, Checkbox, EmptyState, IconButton, Input } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import type { StoredSecret } from '../types'
import { Advanced, CardHead, CARD_TITLE_ROW, GroupHeaderRow, ListField, NumberField, SecretDocField, SectionFrame, TextField } from './fields'
import { type Doc, ID_PATTERN, clone, isStored, obj, secretValue, str, useSectionEditor } from './useSectionEditor'

type Backend = 'runner' | 'kubernetes' | 'e2b'
const BACKENDS: Backend[] = ['runner', 'kubernetes', 'e2b']
const BACKEND_LABEL: Record<Backend, string> = {
  runner: 'privateCrews.sandboxes.backend_runner',
  kubernetes: 'privateCrews.sandboxes.backend_kubernetes',
  e2b: 'privateCrews.sandboxes.backend_e2b',
}

function backendOf(p: Doc): Backend {
  const b = str(p.backend)
  return (BACKENDS as string[]).includes(b) ? (b as Backend) : 'runner'
}

interface EnvRow { name: string; value: unknown; typed: string; secret: boolean }

/** Environment variables for the Crew: name, value, and whether the value is a stored secret. */
export function EnvEditor({ env, secrets, onChange }: { env: Doc; secrets: Record<string, StoredSecret>; onChange: (env: Doc) => void }) {
  const [rows, setRows] = useState<EnvRow[]>(() => Object.entries(env).map(([name, value]) => ({
    name,
    value,
    typed: typeof value === 'string' && !isStored(value) ? value : '',
    secret: isStored(value) || (typeof value === 'object' && value !== null),
  })))
  const commit = (next: EnvRow[]) => {
    setRows(next)
    const out: Doc = {}
    for (const r of next) if (r.name.trim()) out[r.name.trim()] = r.value
    onChange(out)
  }
  const edit = (i: number, change: Partial<EnvRow>) => commit(rows.map((r, j) => {
    if (j !== i) return r
    const row = { ...r, ...change }
    if (change.typed !== undefined || change.secret !== undefined) {
      row.value = row.typed ? (row.secret ? secretValue(row.typed) : row.typed) : (isStored(r.value) && row.secret ? r.value : '')
    }
    return row
  }))
  return (
    <div className="flex flex-col gap-2" role="group" aria-label={i18nT('privateCrews.sandboxes.env')}>
      {rows.map((r, i) => {
        const stored = isStored(r.value) ? secrets[r.value.slice(6)] : undefined
        return (
          <div key={i} className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
            <Input className="font-mono sm:w-44" value={r.name} aria-label={i18nT('privateCrews.sandboxes.env_name')} placeholder={i18nT('privateCrews.sandboxes.env_name')} onChange={e => edit(i, { name: e.target.value })} />
            <Input
              className="min-w-0 flex-1 font-mono"
              type={r.secret ? 'password' : 'text'}
              autoComplete="off"
              value={r.typed}
              aria-label={i18nT('privateCrews.sandboxes.env_value')}
              placeholder={isStored(r.value) ? (stored?.hint ? `••••${stored.hint}` : '••••') : i18nT('privateCrews.sandboxes.env_value')}
              onChange={e => edit(i, { typed: e.target.value })}
            />
            <label className="flex shrink-0 items-center gap-1.5 text-[12px] text-muted">
              <Checkbox checked={r.secret} onChange={e => edit(i, { secret: e.target.checked })} />
              {i18nT('privateCrews.sandboxes.env_secret')}
            </label>
            <IconButton aria-label={i18nT('privateCrews.sandboxes.env_remove')} onClick={() => commit(rows.filter((_, j) => j !== i))} className="mc-touch-hit"><X size={14} /></IconButton>
          </div>
        )
      })}
      <div>
        <Btn onClick={() => setRows([...rows, { name: '', value: '', typed: '', secret: false }])}>
          <Plus className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.sandboxes.env_add')}
        </Btn>
      </div>
    </div>
  )
}

function ProfileDialog({ initial, editingId, takenIds, secrets, onClose, onApply }: {
  initial: Doc | null
  editingId: string | null
  takenIds: string[]
  secrets: Record<string, StoredSecret>
  onClose: () => void
  onApply: (p: Doc) => void
}) {
  const [draft, setDraft] = useState<Doc>({})
  const [errors, setErrors] = useState<Record<string, string>>({})
  useEffect(() => { if (initial) { setDraft(clone(initial)); setErrors({}) } }, [initial])
  const edit = (fn: (d: Doc) => void) => setDraft(d => { const n = clone(d); fn(n); return n })
  const backend = backendOf(draft)
  const settings = obj(draft[backend])
  const editSettings = (fn: (d: Doc) => void) => edit(d => { const s = obj(d[backend]); fn(s); d[backend] = s })
  const id = str(draft.id)
  // A process-isolated runner runs the Crew straight on the runner's host:
  // there is no image to pull, so the field is not asked for.
  const processIsolated = backend === 'runner' && str(settings.isolation) === 'process'
  const needsImage = backend !== 'e2b' && !processIsolated
  const apply = () => {
    const found: Record<string, string> = {}
    if (!id) found.id = i18nT('privateCrews.settings.field_required')
    else if (!ID_PATTERN.test(id)) found.id = i18nT('privateCrews.settings.id_invalid')
    else if (takenIds.includes(id)) found.id = i18nT('privateCrews.settings.id_taken')
    if (needsImage && !str(draft.image).trim()) found.image = i18nT('privateCrews.settings.field_required')
    setErrors(found)
    if (Object.keys(found).length) return
    const out = clone(draft)
    for (const b of BACKENDS) if (b !== backend) delete out[b]
    if (out[backend] && !Object.keys(obj(out[backend])).length) delete out[backend]
    onApply(out)
  }
  return (
    <Modal
      open={!!initial}
      onClose={onClose}
      guardAccidentalDismiss
      maxWidth={640}
      title={editingId ? i18nT('privateCrews.sandboxes.edit_title', { name: str(draft.name) || id }) : i18nT('privateCrews.sandboxes.add_title')}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('privateCrews.common.cancel')}</Btn>
          <Btn primary onClick={apply} data-testid="profile-apply">{editingId ? i18nT('privateCrews.settings.apply') : i18nT('privateCrews.sandboxes.add')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-1" data-testid="profile-dialog">
        <p className="mb-2 text-[13px] text-muted">{i18nT('privateCrews.settings.dialog_hint')}</p>
        <div className="grid items-start gap-x-4 sm:grid-cols-2">
          <TextField doc={draft} field="id" onEdit={edit} disabled={!!editingId} required error={errors.id} label={i18nT('privateCrews.settings.field_id')} description={editingId ? i18nT('privateCrews.settings.id_fixed') : i18nT('privateCrews.sandboxes.id_hint')} />
          <TextField doc={draft} field="name" onEdit={edit} label={i18nT('privateCrews.settings.field_name')} />
        </div>
        <SettingsField label={i18nT('privateCrews.sandboxes.backend')}>
          <SegmentedControl<Backend>
            layoutId="pcs-profile-backend"
            collapse={false}
            value={backend}
            onChange={v => edit(d => { d.backend = v })}
            ariaLabel={i18nT('privateCrews.sandboxes.backend')}
            segments={BACKENDS.map(b => ({ key: b, label: i18nT(BACKEND_LABEL[b]) }))}
          />
        </SettingsField>
        {needsImage && <TextField doc={draft} field="image" onEdit={edit} required error={errors.image} label={i18nT('privateCrews.sandboxes.image')} description={i18nT('privateCrews.sandboxes.image_hint')} />}
        {backend === 'runner' && (
          <>
            <SettingsField label={i18nT('privateCrews.sandboxes.isolation')}>
              <SegmentedControl<'container' | 'process'>
                layoutId="pcs-profile-isolation"
                collapse={false}
                value={str(settings.isolation) === 'process' ? 'process' : 'container'}
                onChange={v => editSettings(s => { s.isolation = v })}
                ariaLabel={i18nT('privateCrews.sandboxes.isolation')}
                segments={[
                  { key: 'container', label: i18nT('privateCrews.sandboxes.isolation_container') },
                  { key: 'process', label: i18nT('privateCrews.sandboxes.isolation_process') },
                ]}
              />
            </SettingsField>
            <ListField doc={settings} field="labels" onEdit={editSettings} lower label={i18nT('privateCrews.sandboxes.labels')} description={i18nT('privateCrews.sandboxes.labels_hint')} />
          </>
        )}
        {backend === 'kubernetes' && (
          <div className="grid items-start gap-x-4 sm:grid-cols-2">
            <TextField doc={settings} field="namespace" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.namespace')} />
            <TextField doc={settings} field="api_url" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.api_url')} description={i18nT('privateCrews.sandboxes.in_cluster')} />
            <TextField doc={settings} field="kubeconfig" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.kubeconfig')} />
            <TextField doc={settings} field="context" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.context')} />
            <TextField doc={settings} field="storage_class" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.storage_class')} />
            <TextField doc={settings} field="image_pull_secret" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.image_pull_secret')} />
            <NumberField doc={settings} field="max_run_seconds" onEdit={editSettings} min={0} max={2592000} label={i18nT('privateCrews.sandboxes.max_run')} description={i18nT('privateCrews.sandboxes.max_run_hint')} />
          </div>
        )}
        {backend === 'e2b' && (
          <>
            <div className="grid items-start gap-x-4 sm:grid-cols-2">
              <TextField doc={settings} field="template" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.template')} />
              <TextField doc={settings} field="api_url" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.api_url')} />
              <NumberField doc={settings} field="timeout_seconds" onEdit={editSettings} min={300} max={86400} label={i18nT('privateCrews.sandboxes.timeout')} />
              <TextField doc={settings} field="domain" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.domain')} />
            </div>
            <SecretDocField doc={settings} field="api_key" onEdit={editSettings} label={i18nT('privateCrews.sandboxes.api_key')} secrets={secrets} />
          </>
        )}
        <SettingsGroupHeader size="sm" title={i18nT('privateCrews.sandboxes.size')} />
        <div className="grid items-start gap-x-4 sm:grid-cols-2">
          <TextField doc={draft} field="cpu" onEdit={edit} label={i18nT('privateCrews.sandboxes.cpu')} />
          <TextField doc={draft} field="memory" onEdit={edit} label={i18nT('privateCrews.sandboxes.memory')} />
          <TextField doc={draft} field="disk" onEdit={edit} label={i18nT('privateCrews.sandboxes.disk')} />
          <NumberField doc={draft} field="idle_stop_minutes" onEdit={edit} min={0} max={10080} label={i18nT('privateCrews.sandboxes.idle')} description={i18nT('privateCrews.sandboxes.idle_hint')} />
        </div>
        <Advanced>
          <SettingsField label={i18nT('privateCrews.sandboxes.env')} description={i18nT('privateCrews.sandboxes.env_hint')}>
            <EnvEditor env={obj(draft.env)} secrets={secrets} onChange={env => edit(d => { if (Object.keys(env).length) d.env = env; else delete d.env })} />
          </SettingsField>
        </Advanced>
      </div>
    </Modal>
  )
}

export function SandboxesSection() {
  const editor = useSectionEditor('sandboxes')
  const { doc, update, view } = editor
  const { confirm, confirmDialog } = useConfirm()
  const [dialog, setDialog] = useState<{ initial: Doc; index: number | null } | null>(null)
  const profiles = (Array.isArray(doc.profiles) ? doc.profiles : []).map(obj)
  const ids = profiles.map(p => str(p.id))
  const def = str(doc.default_profile) || ids[0] || ''
  const remove = async (i: number) => {
    const p = profiles[i]
    const ok = await confirm({
      title: i18nT('privateCrews.sandboxes.remove_title', { name: str(p.name) || str(p.id) }),
      body: i18nT('privateCrews.sandboxes.remove_body'),
      confirmLabel: i18nT('privateCrews.settings.remove'),
    })
    if (ok) update(d => {
      d.profiles = profiles.filter((_, j) => j !== i)
      if (str(d.default_profile) === str(p.id)) delete d.default_profile
    })
  }
  return (
    <SectionFrame editor={editor} title={i18nT('privateCrews.settingsNav.sandboxes')} description={i18nT('privateCrews.sandboxes.body')}>
      <GroupHeaderRow
        title={i18nT('privateCrews.sandboxes.profiles')}
        action={(
          <Btn primary onClick={() => setDialog({ initial: { id: '', backend: 'runner' }, index: null })} data-testid="add-profile">
            <Plus className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.sandboxes.add')}
          </Btn>
        )}
      />
      {profiles.length === 0 ? (
        <EmptyState icon={<Boxes size={26} />} title={i18nT('privateCrews.sandboxes.empty_title')} subtitle={i18nT('privateCrews.sandboxes.empty_body')} />
      ) : profiles.map((p, i) => {
        const id = str(p.id)
        const size = [str(p.cpu) && i18nT('privateCrews.sandboxes.cpu_value', { n: str(p.cpu) }), str(p.memory), str(p.disk)].filter(Boolean).join(' · ')
        return (
          <SettingsCard key={id || i} index={i}>
            <CardHead
              title={<span className={CARD_TITLE_ROW}>{str(p.name) || id}<Badge variant="muted">{i18nT(BACKEND_LABEL[backendOf(p)])}</Badge>{id === def && <Badge variant="aim">{i18nT('privateCrews.sandboxes.is_default')}</Badge>}</span>}
              subtitle={[str(p.image), size].filter(Boolean).join(' · ') || id}
            >
              <IconButton aria-label={i18nT('privateCrews.settings.edit_named', { name: str(p.name) || id })} onClick={() => setDialog({ initial: p, index: i })}><Pencil size={14} /></IconButton>
              <IconButton aria-label={i18nT('privateCrews.settings.remove_named', { name: str(p.name) || id })} onClick={() => { void remove(i) }}><Trash2 size={14} /></IconButton>
            </CardHead>
          </SettingsCard>
        )
      })}
      {profiles.length > 1 && (
        <SettingsCard>
          <SettingsField label={i18nT('privateCrews.sandboxes.default')} description={i18nT('privateCrews.sandboxes.default_hint')}>
            <SimpleSelect
              aria-label={i18nT('privateCrews.sandboxes.default')}
              options={ids}
              optionLabels={profiles.map(p => str(p.name) || str(p.id))}
              value={def}
              onChange={v => update(d => { d.default_profile = v })}
            />
          </SettingsField>
        </SettingsCard>
      )}
      <ProfileDialog
        initial={dialog?.initial ?? null}
        editingId={dialog && dialog.index !== null ? str(dialog.initial.id) : null}
        takenIds={ids.filter((_, i) => i !== dialog?.index)}
        secrets={view?.secrets ?? {}}
        onClose={() => setDialog(null)}
        onApply={p => {
          const index = dialog?.index ?? null
          update(d => {
            const next = profiles.slice()
            if (index === null) next.push(p)
            else next[index] = p
            d.profiles = next
          })
          setDialog(null)
        }}
      />
      {confirmDialog}
    </SectionFrame>
  )
}
