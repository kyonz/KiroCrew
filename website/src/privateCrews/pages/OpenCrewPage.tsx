/**
 * `/crews/<id>/open?path=`: the link a Crew's "Copy link" hands out. Whoever
 * follows it gets their own one-time sign-in to the Crew, and this tab goes
 * there; the server starts a stopped Crew on the way.
 */
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { GhostLoader } from '../GhostLoader'
import { errorText } from '../queries'
import { ROUTES } from '../routes'
import { openCrewInBrowser } from '../crews/crewModel'

export function OpenCrewPage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const path = params.get('path') ?? ''
  const navigate = useNavigate()
  const crew = useQuery({ queryKey: ['pcs', 'crew', id], queryFn: () => portalApi.getCrew(id), retry: false })
  const [error, setError] = useState('')
  const started = useRef(false)
  useEffect(() => {
    if (started.current || !id) return
    started.current = true
    openCrewInBrowser({ id }, { path, sameTab: true }).catch(err => setError(errorText(err, i18nT('privateCrews.open.failed'))))
  }, [id, path])

  const name = crew.data?.name
  return (
    <div className="flex min-h-0 flex-1 items-center justify-center p-6" data-testid="open-crew">
      {error ? (
        <div className="flex w-full max-w-md flex-col gap-3">
          <ErrorNotice title={i18nT('privateCrews.open.failed')} message={error} askAgent />
          <Btn onClick={() => navigate(ROUTES.crews)} className="self-start">
            <ArrowLeft className="lucide-inline" aria-hidden="true" />
            {i18nT('privateCrews.open.back')}
          </Btn>
        </div>
      ) : (
        <GhostLoader
          label={name ? i18nT('privateCrews.open.title', { name }) : i18nT('privateCrews.open.title_generic')}
          detail={crew.data && crew.data.state !== 'running' ? i18nT('privateCrews.open.starting') : i18nT('privateCrews.open.signing_in')}
        />
      )}
    </div>
  )
}
