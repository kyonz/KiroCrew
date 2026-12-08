/**
 * An administrator's next steps on a new server: the card at the top of the
 * Crews page that walks them from a fresh install to a first running Crew.
 *
 * Each step reads the server as it is (sign-in providers, sandbox profiles,
 * runners, Crews), so a step ticks itself once it is done wherever it was done
 * from, and the card leaves for good once every step is done or the
 * administrator dismisses it on this browser.
 */
import { useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import { Check, ChevronRight, X } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { FirstRunConfetti } from '../../components/FirstRunConfetti'
import { Btn, IconButton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, useServerInfo } from '../queries'
import { ROUTES, settingsPath } from '../routes'
import { ART, ArtMark } from '../art'

export const SETUP_DISMISSED_KEY = 'pcs-setup-dismissed'

interface Step { id: string; label: string; hint: string; done: boolean; action: string; go: () => void }

/** The steps still to take, or null while the server's state is loading. */
export function useSetupSteps(crewCount: number, onNewCrew: () => void): Step[] | null {
  const navigate = useNavigate()
  const info = useServerInfo()
  const profiles = useQuery({ queryKey: QK.profiles, queryFn: portalApi.profiles, staleTime: 60_000 })
  const runnerBacked = (profiles.data?.profiles ?? []).some(p => p.backend === 'runner')
  const runners = useQuery({ queryKey: QK.runners, queryFn: portalApi.listRunners, enabled: runnerBacked, staleTime: 15_000 })
  if (!info.data || !profiles.data || (runnerBacked && !runners.data)) return null
  const steps: Step[] = [
    {
      id: 'sign-in',
      label: i18nT('privateCrews.setupSteps.sign_in'),
      hint: i18nT('privateCrews.setupSteps.sign_in_hint'),
      done: info.data.providers.length > 0,
      action: i18nT('privateCrews.setupSteps.sign_in_action'),
      go: () => navigate(settingsPath('sign_in')),
    },
    {
      id: 'sandbox',
      label: i18nT('privateCrews.setupSteps.sandbox'),
      hint: i18nT('privateCrews.setupSteps.sandbox_hint'),
      done: profiles.data.profiles.length > 0,
      action: i18nT('privateCrews.setupSteps.sandbox_action'),
      go: () => navigate(settingsPath('sandboxes')),
    },
  ]
  if (runnerBacked) {
    steps.push({
      id: 'runner',
      label: i18nT('privateCrews.setupSteps.runner'),
      hint: i18nT('privateCrews.setupSteps.runner_hint'),
      done: (runners.data ?? []).some(r => r.online),
      action: i18nT('privateCrews.setupSteps.runner_action'),
      go: () => navigate(ROUTES.runners),
    })
  }
  steps.push({
    id: 'crew',
    label: i18nT('privateCrews.setupSteps.crew'),
    hint: i18nT('privateCrews.setupSteps.crew_hint'),
    done: crewCount > 0,
    action: i18nT('privateCrews.crews.new'),
    go: onNewCrew,
  })
  return steps
}

export function SetupChecklist({ steps, celebrate, onDismiss }: { steps: Step[]; celebrate: boolean; onDismiss: () => void }) {
  const next = steps.find(s => !s.done)
  const done = steps.filter(s => s.done).length
  return (
    <motion.section
      initial={{ opacity: 0, y: -8 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: -8 }}
      className="relative mb-5 rounded-xl border border-accent-subtle bg-card p-4"
      aria-labelledby="pcs-setup-title"
      data-testid="setup-checklist"
    >
      {celebrate && <div className="mb-2 flex justify-center"><FirstRunConfetti /></div>}
      <div className="flex items-start gap-3">
        {!celebrate && <ArtMark art={ART.settings} icon={<Check />} size={44} />}
        <div className="min-w-0 flex-1">
          <h2 id="pcs-setup-title" className="m-0 text-base font-semibold text-text-strong">
            {celebrate ? i18nT('privateCrews.setupSteps.welcome_title') : i18nT('privateCrews.setupSteps.title')}
          </h2>
          <p className="m-0 mt-0.5 text-[13px] text-muted">
            {i18nT('privateCrews.setupSteps.progress', { done, total: steps.length })}
          </p>
        </div>
        <IconButton aria-label={i18nT('privateCrews.common.dismiss')} onClick={onDismiss} data-testid="setup-dismiss" className="mc-touch-hit"><X size={14} /></IconButton>
      </div>
      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-bg-hover" aria-hidden="true">
        <motion.div
          className="h-full rounded-full bg-accent"
          initial={{ width: 0 }}
          animate={{ width: `${(done / steps.length) * 100}%` }}
          transition={{ duration: 0.6, ease: 'easeOut' }}
        />
      </div>
      {/* A step's action sits beside its text where the card has room and under
          it, on the text's edge, where it does not: beside it on a phone it left
          the text a column a word or two wide. Gated on the card, not the screen. */}
      <ol className="@container/steps m-0 mt-3 flex list-none flex-col gap-1 p-0">
        {steps.map((s, i) => (
          <li
            key={s.id}
            className={`grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-3 gap-y-2 rounded-lg px-2 py-2 @[30rem]/steps:grid-cols-[auto_minmax(0,1fr)_auto] ${s === next ? 'bg-accent-subtle' : ''}`}
            data-testid={`setup-step-${s.id}`}
            data-done={s.done ? 'true' : 'false'}
          >
            <span
              aria-hidden="true"
              className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[12px] font-semibold ${
                s.done ? 'bg-ok text-ok-fg' : s === next ? 'bg-accent text-accent-fg' : 'border border-border text-muted'
              }`}
            >
              {s.done ? <Check size={13} /> : i + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className={`text-[13.5px] font-medium ${s.done ? 'text-muted line-through' : 'text-text-strong'}`}>
                {s.label}
                {s.done && <span className="sr-only"> {i18nT('privateCrews.setupSteps.done')}</span>}
              </div>
              {!s.done && <div className="text-[12.5px] text-muted">{s.hint}</div>}
            </div>
            {!s.done && (
              <Btn primary={s === next} onClick={s.go} data-testid={`setup-go-${s.id}`} className="col-start-2 justify-self-start whitespace-nowrap @[30rem]/steps:col-start-3">
                {s.action}
                <ChevronRight className="lucide-inline" aria-hidden="true" />
              </Btn>
            )}
          </li>
        ))}
      </ol>
    </motion.section>
  )
}
