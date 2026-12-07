/** An address the portal has no screen for. */
import { useNavigate } from 'react-router-dom'
import { Compass } from 'lucide-react'
import { Btn, EmptyState } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { ROUTES } from '../routes'

export function NotFoundPage() {
  const navigate = useNavigate()
  return (
    <div className="flex min-h-0 flex-1 items-center justify-center p-6" data-testid="not-found">
      <EmptyState
        icon={<Compass size={28} />}
        title={i18nT('privateCrews.notFound.title')}
        subtitle={i18nT('privateCrews.notFound.body')}
        action={<Btn primary onClick={() => navigate(ROUTES.crews)}>{i18nT('privateCrews.open.back')}</Btn>}
      />
    </div>
  )
}
