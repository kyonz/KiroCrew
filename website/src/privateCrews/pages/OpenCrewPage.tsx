/**
 * `/crews/<id>/open?path=`: the link a Crew's "Copy link" hands out, and the
 * tab the Crews page's Open opens. Whoever follows it gets their own one-time
 * sign-in to the Crew. The server starts a stopped Crew on the way; this page
 * holds the portal's ghost loader, in the portal's theme, until the Crew
 * answers, and only then hands the tab over, so nobody waits on the Crew's
 * own boot shell.
 */
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, RotateCw } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { GhostLoader } from '../GhostLoader'
import { errorText } from '../queries'
import { ROUTES } from '../routes'
import { isUp, openCrewInBrowser } from '../crews/crewModel'

const WAIT_POLL_MS = 1_500

type Phase = 'asking' | 'waiting' | 'opening'

export function OpenCrewPage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const path = params.get('path') ?? ''
  const navigate = useNavigate()
  const [phase, setPhase] = useState<Phase>('asking')
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const crew = useQuery({
    queryKey: ['pcs', 'crew', id],
    queryFn: () => portalApi.getCrew(id),
    retry: false,
    refetchInterval: phase === 'waiting' ? WAIT_POLL_MS : false,
  })
  const opened = useRef(false)

  // First ask: the server starts a stopped Crew and answers with its state.
  useEffect(() => {
    if (!id) return
    let gone = false
    opened.current = false
    setPhase('asking')
    setError('')
    portalApi.openCrew(id, path)
      .then(answer => { if (!gone) setPhase(answer.crew && isUp(answer.crew) ? 'opening' : 'waiting') })
      .catch(err => { if (!gone) setError(errorText(err, i18nT('privateCrews.open.failed'))) })
    return () => { gone = true }
  }, [id, path, attempt])

  // Waiting: the Crew came up, or it failed.
  useEffect(() => {
    if (phase !== 'waiting' || !crew.data) return
    if (isUp(crew.data)) setPhase('opening')
    else if (crew.data.state === 'failed') setError(crew.data.state_detail || i18nT('privateCrews.open.crew_failed', { name: crew.data.name }))
  }, [phase, crew.data])

  // Up: a fresh one-time link, and the tab goes there.
  useEffect(() => {
    if (phase !== 'opening' || opened.current) return
    opened.current = true
    openCrewInBrowser({ id }, { path, sameTab: true }).catch(err => setError(errorText(err, i18nT('privateCrews.open.failed'))))
  }, [phase, id, path])

  const name = crew.data?.name
  return (
    <div className="flex min-h-0 flex-1 items-center justify-center p-6" data-testid="open-crew" data-phase={phase}>
      {error ? (
        <div className="flex w-full max-w-md flex-col gap-3">
          {/* No hand-off: the portal has no agent of its own to ask. */}
          <ErrorNotice
            title={i18nT('privateCrews.open.failed')}
            message={error}
            noHandoffReason="the portal runs no agent"
            actions={<Btn onClick={() => setAttempt(a => a + 1)}><RotateCw className="lucide-inline" aria-hidden="true" />{i18nT('privateCrews.common.retry')}</Btn>}
          />
          <Btn onClick={() => navigate(ROUTES.crews)} className="self-start">
            <ArrowLeft className="lucide-inline" aria-hidden="true" />
            {i18nT('privateCrews.open.back')}
          </Btn>
        </div>
      ) : (
        <GhostLoader
          label={name ? i18nT('privateCrews.open.title', { name }) : i18nT('privateCrews.open.title_generic')}
          detail={phase === 'waiting' ? i18nT('privateCrews.open.starting') : i18nT('privateCrews.open.signing_in')}
        />
      )}
    </div>
  )
}
