/**
 * The Crews page's dialogs on the dashboard's `Modal`: create a Crew, rename
 * one, and choose whose Kiro key it runs with.
 */
import { useEffect, useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { User, Users } from 'lucide-react'
import Modal from '../../components/Modal'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import SegmentedControl from '../../components/SegmentedControl'
import SimpleSelect from '../../components/SimpleSelect'
import { Btn, FormSkeleton, Input } from '../../components/ui'
import { SettingsField } from '../../components/settings'
import { i18nT } from '../../i18n/t'
import { fmtList } from '../../i18n/format'
import { acpBackendName } from '../../api/acpBackend'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import type { Crew, CrewKind, RunAsChoice, RunAsKind } from '../types'

/** The agent harnesses a choice signs in, named as the dashboard names them; `''` for none. */
export function harnessNames(choice: RunAsChoice | undefined): string {
  const ids = choice?.harnesses ?? []
  return ids.length ? fmtList(ids.map(id => acpBackendName({ id }))) : ''
}

/** The run-as choices of one kind, as SimpleSelect's parallel arrays. A service
 *  account's subline says which harnesses its keys sign in, after its description. */
function runAsOptions(kind: RunAsKind | undefined) {
  const choices: RunAsChoice[] = kind?.choices ?? []
  return {
    choices,
    values: choices.map(c => c.value),
    labels: choices.map(c => (c.mode === 'owner' ? i18nT('privateCrews.runAs.owner_key') : c.name)),
    sublines: choices.map(c => {
      const names = harnessNames(c)
      const harnesses = names ? i18nT('privateCrews.runAs.harnesses', { names }) : ''
      return [c.description, harnesses].filter(Boolean).join(' · ') || undefined
    }),
  }
}

/** Which harnesses the selected service account runs with no sign-in, or nothing. */
function HarnessesNotice({ choice }: { choice: RunAsChoice | undefined }) {
  const names = harnessNames(choice)
  if (!choice || choice.mode !== 'service' || !names) return null
  return (
    <StatusNotice
      tone="info"
      testId="run-as-harnesses"
      message={i18nT('privateCrews.runAs.harnesses_notice', { account: choice.name, names })}
    />
  )
}

export function CreateCrewDialog({ open, onClose, onCreated, canTeam = true }: {
  open: boolean
  onClose: () => void
  onCreated: (crew: Crew) => void
  canTeam?: boolean
}) {
  const profiles = useQuery({ queryKey: QK.profiles, queryFn: portalApi.profiles, enabled: open })
  const runAs = useQuery({ queryKey: QK.runAs, queryFn: portalApi.runAsChoices, enabled: open })
  const [name, setName] = useState('')
  const [kind, setKind] = useState<CrewKind>('personal')
  const [profile, setProfile] = useState('')
  const [runAsValue, setRunAsValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const kindChoices = runAs.data?.kinds[kind]
  const options = runAsOptions(kindChoices)

  useEffect(() => {
    if (open) { setName(''); setKind('personal'); setError('') }
  }, [open])
  useEffect(() => { setRunAsValue(kindChoices?.default ?? '') }, [kindChoices])
  useEffect(() => { if (profiles.data) setProfile(p => p || profiles.data.defaultProfile) }, [profiles.data])

  const ownerKeyMissing = runAs.data && !runAs.data.kiro_key.set
    && kindChoices?.choices.find(c => c.value === runAsValue)?.mode === 'owner'

  const submit = async (e?: FormEvent) => {
    e?.preventDefault()
    if (!name.trim()) return
    setBusy(true)
    setError('')
    try {
      const crew = await portalApi.createCrew({ name: name.trim(), kind, profile_id: profile || undefined, run_as: runAsValue || undefined })
      onCreated(crew)
    } catch (err) {
      setError(errorText(err, i18nT('privateCrews.create.failed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={i18nT('privateCrews.create.title')}
      maxWidth={520}
      guardAccidentalDismiss={name.trim() !== ''}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('privateCrews.common.cancel')}</Btn>
          <Btn primary busy={busy} disabled={busy || !name.trim()} onClick={() => { void submit() }} data-testid="create-crew-submit">
            {i18nT('privateCrews.create.submit')}
          </Btn>
        </>
      )}
    >
      <form className="flex flex-col gap-3" onSubmit={e => { void submit(e) }} data-testid="create-crew">
        {/* No hand-off: the dialog holds the Crew the person is still filling in. */}
        <ErrorNotice message={error} noHandoffReason="unsaved create-crew form" />
        <SettingsField label={i18nT('privateCrews.create.name')} controlId="pcs-crew-name">
          <Input id="pcs-crew-name" value={name} onChange={e => setName(e.target.value)} placeholder={i18nT('privateCrews.create.name_placeholder')} autoFocus maxLength={80} />
        </SettingsField>
        {canTeam && (
          <SettingsField label={i18nT('privateCrews.create.kind')} description={kind === 'team' ? i18nT('privateCrews.create.kind_team_hint') : i18nT('privateCrews.create.kind_personal_hint')}>
            <SegmentedControl<CrewKind>
              layoutId="pcs-crew-kind"
              collapse={false}
              value={kind}
              onChange={setKind}
              ariaLabel={i18nT('privateCrews.create.kind')}
              segments={[
                { key: 'personal', label: i18nT('privateCrews.crew.kind_personal'), icon: <User size={13} /> },
                { key: 'team', label: i18nT('privateCrews.crew.kind_team'), icon: <Users size={13} /> },
              ]}
            />
          </SettingsField>
        )}
        {profiles.isPending || runAs.isPending ? <FormSkeleton rows={['field', 'field']} /> : (
          <>
            {(profiles.data?.profiles.length ?? 0) > 1 && (
              <SettingsField label={i18nT('privateCrews.create.sandbox')} description={i18nT('privateCrews.create.sandbox_hint')}>
                <SimpleSelect
                  aria-label={i18nT('privateCrews.create.sandbox')}
                  options={profiles.data!.profiles.map(p => p.id)}
                  optionLabels={profiles.data!.profiles.map(p => p.name || p.id)}
                  optionSublines={profiles.data!.profiles.map(p => p.backend)}
                  value={profile}
                  onChange={setProfile}
                />
              </SettingsField>
            )}
            {options.values.length > 1 && (
              <SettingsField label={i18nT('privateCrews.runAs.label')} description={i18nT('privateCrews.runAs.hint')}>
                <SimpleSelect
                  aria-label={i18nT('privateCrews.runAs.label')}
                  options={options.values}
                  optionLabels={options.labels}
                  optionSublines={options.sublines}
                  value={runAsValue}
                  onChange={setRunAsValue}
                />
              </SettingsField>
            )}
            {ownerKeyMissing && <StatusNotice message={i18nT('privateCrews.runAs.no_key_yet')} />}
            <HarnessesNotice choice={options.choices.find(c => c.value === runAsValue)} />
            {kind === 'team' && <StatusNotice tone="info" message={i18nT('privateCrews.runAs.team_usage')} />}
          </>
        )}
      </form>
    </Modal>
  )
}

export function RenameCrewDialog({ crew, onClose, onSaved }: { crew: Crew | null; onClose: () => void; onSaved: (crew: Crew) => void }) {
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (crew) { setName(crew.name); setError('') } }, [crew])
  const submit = async (e?: FormEvent) => {
    e?.preventDefault()
    if (!crew || !name.trim()) return
    setBusy(true)
    try {
      onSaved(await portalApi.renameCrew(crew.id, name.trim()))
    } catch (err) {
      setError(errorText(err, i18nT('privateCrews.rename.failed')))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal
      open={!!crew}
      onClose={onClose}
      title={i18nT('privateCrews.rename.title')}
      maxWidth={440}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('privateCrews.common.cancel')}</Btn>
          <Btn primary busy={busy} disabled={busy || !name.trim() || name.trim() === crew?.name} onClick={() => { void submit() }}>{i18nT('privateCrews.common.save')}</Btn>
        </>
      )}
    >
      <form onSubmit={e => { void submit(e) }} className="flex flex-col gap-3">
        {/* No hand-off: the dialog holds the name being typed. */}
        <ErrorNotice message={error} noHandoffReason="unsaved rename" />
        <Input aria-label={i18nT('privateCrews.create.name')} value={name} onChange={e => setName(e.target.value)} autoFocus maxLength={80} />
      </form>
    </Modal>
  )
}

export function RunAsDialog({ crew, onClose, onSaved }: {
  crew: Crew | null
  onClose: () => void
  onSaved: (crew: Crew, restartNeeded: boolean) => void
}) {
  const runAs = useQuery({ queryKey: QK.runAs, queryFn: portalApi.runAsChoices, enabled: !!crew })
  const [value, setValue] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => { if (crew) { setValue(crew.run_as); setError('') } }, [crew])
  const options = runAsOptions(crew ? runAs.data?.kinds[crew.kind] : undefined)
  const submit = async () => {
    if (!crew) return
    setBusy(true)
    try {
      const { crew: saved, restartNeeded } = await portalApi.setCrewRunAs(crew.id, value)
      onSaved(saved, restartNeeded)
    } catch (err) {
      setError(errorText(err, i18nT('privateCrews.runAs.failed')))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal
      open={!!crew}
      onClose={onClose}
      title={i18nT('privateCrews.runAs.title', { name: crew?.name ?? '' })}
      maxWidth={480}
      footer={(
        <>
          <Btn onClick={onClose}>{i18nT('privateCrews.common.cancel')}</Btn>
          <Btn primary busy={busy} disabled={busy || !value || value === crew?.run_as} onClick={() => { void submit() }}>{i18nT('privateCrews.common.save')}</Btn>
        </>
      )}
    >
      <div className="flex flex-col gap-3">
        {/* No hand-off: the dialog holds an unsaved choice. */}
        <ErrorNotice message={error} noHandoffReason="unsaved run-as choice" />
        <p className="text-[13px] text-muted">{i18nT('privateCrews.runAs.hint')}</p>
        {runAs.isPending ? <FormSkeleton rows={['field']} /> : (
          <SimpleSelect
            aria-label={i18nT('privateCrews.runAs.label')}
            options={options.values}
            optionLabels={options.labels}
            optionSublines={options.sublines}
            value={value}
            onChange={setValue}
          />
        )}
        <HarnessesNotice choice={options.choices.find(c => c.value === value)} />
        {crew && crew.state !== 'stopped' && <StatusNotice tone="info" message={i18nT('privateCrews.runAs.restart_note')} />}
      </div>
    </Modal>
  )
}
