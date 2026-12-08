/**
 * The Crew pill's menu inside a Crew a Private Shared Crews server hosts
 * (`CrewContextPill`): the person's Crews on the same server (`useHostedCrews`,
 * answered by the server's relay for this browser), this one checked, each with
 * its state, ending with a link to every Crew on the server's own portal.
 * Choosing another Crew leaves this one through the relay's open
 * (`openHostedCrew`), which starts a stopped Crew and lands in it.
 *
 * The rows are the Remote Crews rows (`RemoteCrewMenuRow`), the states the
 * portal's own words (`privateCrewState`), so the same Crew reads the same in
 * the portal, in Settings > Remote Crew and here.
 */
import { useTranslation } from 'react-i18next'
import { Check, ExternalLink } from 'lucide-react'
import type { HostedCrew, HostedCrews } from '../api/client'
import { openHostedCrew } from '../hooks/useHostedCrews'
import { safeHttpUrl } from '../lib/safeUrl'
import { i18nT } from '../i18n/t'
import { joinSentences } from '../i18n/format'
import { privateCrewState } from './privateCrewState'
import { RemoteCrewMenuRow, crewTypeOf } from './remoteCrewMenuRow'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from './ui/dropdown-menu'

/** The person's role in *crew*, in words. */
export function hostedRoleText(crew: Pick<HostedCrew, 'role'>): string {
  return crew.role === 'owner'
    ? i18nT('components.hostedCrews.role_owner')
    : i18nT('components.hostedCrews.role_teammate')
}

/** The sentence the pill's hint and accessible name carry. */
export function hostedWhereText(list: HostedCrews): string {
  const crew = list.current
  const type = crewTypeOf(crew.kind).label
  return joinSentences([
    i18nT('components.hostedCrews.you_are_in', { name: crew.name, type, server: list.server.name }),
    crew.role === 'owner'
      ? i18nT('components.hostedCrews.you_own_it')
      : i18nT('components.hostedCrews.shared_with_you_by', { name: crew.ownerName || '' }),
  ])
}

/** What a row's second line says after the type: the state, and who shared it. */
function rowStatus(crew: HostedCrew): string {
  const parts = [privateCrewState(crew).label]
  if (crew.role !== 'owner' && crew.ownerName) {
    parts.push(i18nT('components.privateServers.shared_by', { name: crew.ownerName }))
  } else if (crew.role === 'owner' && crew.kind === 'team') {
    // A personal Crew is only ever its owner's, so only a team Crew says whose it is.
    parts.push(hostedRoleText(crew))
  }
  if (!crew.current && (crew.state === 'stopped' || !crew.state)) {
    parts.push(i18nT('components.privateServers.starts_when_opened'))
  }
  return parts.join(' · ')
}

export function HostedCrewsGroup({ list, close }: { list: HostedCrews; close: () => void }) {
  const { t } = useTranslation()
  const portal = list.server.portalUrl ? safeHttpUrl(list.server.portalUrl) : null
  return (
    <div role="group" aria-label={t('components.hostedCrews.group', { server: list.server.name })} data-testid="hosted-crews-group">
      <DropdownMenuLabel>{t('components.hostedCrews.group', { server: list.server.name })}</DropdownMenuLabel>
      {list.crews.map(crew => (
        <RemoteCrewMenuRow
          key={crew.id}
          data-testid="hosted-crew-row"
          data-crew={crew.id}
          {...(crew.current ? { role: 'menuitemradio', 'aria-checked': true } : {})}
          aria-label={crew.current ? crew.name : t('components.relayCrews.open_crew', { name: crew.name })}
          // A Crew on its way down cannot be opened until it stopped.
          offline={crew.state === 'stopping'}
          aria-disabled={crew.state === 'stopping' ? true : undefined}
          onSelect={(e: Event) => {
            if (crew.current || crew.state === 'stopping') {
              if (crew.current) close()
              else e.preventDefault()
              return
            }
            openHostedCrew(crew)
          }}
          name={crew.name}
          kind={crew.kind}
          status={rowStatus(crew)}
          online={crew.connected}
          end={crew.current ? <Check className="lucide-inline shrink-0 text-accent" aria-hidden data-testid="hosted-crew-current" /> : undefined}
        />
      ))}
      {portal && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem
            data-testid="hosted-crews-all"
            className="gap-2 text-[13px]"
            onSelect={() => {
              window.open(portal, '_blank', 'noopener')
              close()
            }}
          >
            <span className="flex-1 min-w-0 truncate">{t('components.hostedCrews.all_crews', { server: list.server.name })}</span>
            <ExternalLink className="lucide-inline shrink-0 text-muted" aria-hidden />
          </DropdownMenuItem>
        </>
      )}
    </div>
  )
}
