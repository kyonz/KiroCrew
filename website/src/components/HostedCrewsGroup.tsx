/**
 * The Crew switcher inside a Crew a Private Shared Crews server hosts.
 *
 * The bar's own chip names this Crew, with its type's mark (a lock for a
 * personal Crew, a group for a Shared one), and beside it the server and the
 * person's role in it, so a person always sees which Crew of which organization
 * they are in and whether it is theirs. Its hint and accessible name say it in
 * a sentence; a phone's bar drops the server and the role and keeps the mark
 * and the name, and the menu's checked row still names the owner or the role. The menu lists the
 * person's Crews on the same server (`useHostedCrews`, answered by the server's
 * relay for this browser), this one checked, each with its state, and ends with
 * a link to every Crew on the server's own portal. Choosing another Crew leaves
 * this one through the relay's open (`openHostedCrew`), which starts a stopped
 * Crew and lands in it.
 *
 * The rows are the Remote Crews rows (`RemoteCrewMenuRow`), the states the
 * portal's own words (`privateCrewState`), so the same Crew reads the same in
 * the portal, in Settings > Remote Crew and here.
 */
import { useMemo, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Check, ExternalLink, Lock, Users } from 'lucide-react'
import type { HostedCrew, HostedCrews } from '../api/client'
import { openHostedCrew } from '../hooks/useHostedCrews'
import { safeHttpUrl } from '../lib/safeUrl'
import { i18nT } from '../i18n/t'
import { joinSentences } from '../i18n/format'
import { privateCrewState } from './privateCrewState'
import InstanceTabBar, { type SwitcherEntry } from './InstanceTabBar'
import { RemoteCrewMenuRow, crewTypeOf } from './remoteCrewMenuRow'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from './ui/dropdown-menu'
import { Badge } from './ui'

/** The person's role in *crew*, in words. */
export function hostedRoleText(crew: Pick<HostedCrew, 'role'>): string {
  return crew.role === 'owner'
    ? i18nT('components.hostedCrews.role_owner')
    : i18nT('components.hostedCrews.role_teammate')
}

/** The sentence the chip's hint and accessible name carry. */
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

/** After the chip's name: the server, which a narrow bar drops first
 *  (`tb-drop-crew-name`), and the role, which a phone's bar drops with it
 *  (`shell-chrome.css`): the chip's accessible name still says both. */
function ChipSuffix({ list }: { list: HostedCrews }): ReactNode {
  return (
    <>
      <span className="tb-drop-crew-name tb-hosted-server truncate max-w-[160px] font-normal text-muted" data-testid="hosted-crew-server">
        {list.server.name}
      </span>
      <Badge
        variant={list.current.role === 'owner' ? 'aim' : 'muted'}
        className="shrink-0 font-sans font-medium text-[11px] px-1.5 py-0"
        data-testid="hosted-crew-role"
      >
        {hostedRoleText(list.current)}
      </Badge>
    </>
  )
}

/** The top bar's Crew switcher on a hosted Crew. */
export function HostedCrewSwitcher({ list, variant, compact = false, onMenuOpen }: {
  list: HostedCrews
  variant: 'strip' | 'inline'
  compact?: boolean
  onMenuOpen?: () => void
}) {
  const crew = list.current
  const where = hostedWhereText(list)
  const Glyph = crew.kind === 'team' ? Users : Lock
  const local = useMemo<Partial<Omit<SwitcherEntry, 'id'>>>(() => ({
    name: crew.name,
    detail: list.server.name,
    title: where,
    glyph: <Glyph className="lucide-inline shrink-0" aria-hidden data-testid="hosted-crew-glyph" data-kind={crew.kind} />,
    chipSuffix: <ChipSuffix list={list} />,
    // The menu lists this Crew among the others, checked, so it has no row of its own.
    menuHidden: true,
  }), [crew.name, crew.kind, list, where, Glyph])
  return (
    <InstanceTabBar
      variant={variant}
      compact={compact}
      local={local}
      menuActions={false}
      onMenuOpen={onMenuOpen}
      extraGroups={close => <HostedCrewsGroup list={list} close={close} />}
    />
  )
}
