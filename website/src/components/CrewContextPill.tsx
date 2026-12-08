/**
 * The Crew pill: which Crew this dashboard is, at the top left of the top bar's
 * "Run a command" field, and a menu to move to another Crew of a Private Shared
 * Crews server.
 *
 * It shows only when there is somewhere to go (`hooks/useCrewContext`):
 *
 * - **Inside a hosted Crew** (a Crew a private server hosts, opened through its
 *   relay): the pill names this Crew, with its type's mark (a lock for a Private
 *   Crew, a group for a Shared one), the server's name and the person's role
 *   (Owner or Teammate). Its menu is `HostedCrewsGroup`: the person's Crews on
 *   that server from the relay's own list, this one checked, and the portal's
 *   Crews page. Choosing one leaves this Crew for it in the same tab (or the same
 *   window of the desktop app).
 * - **On this computer's own Crew, connected to private servers**: the pill reads
 *   "This Crew" with the house. Its menu has "This Crew", checked, then one group
 *   per server that answered its Crews (`PrivateServerCrewsGroup`). Choosing one
 *   opens it beside this Crew: a new tab in a browser, a window of the app in the
 *   desktop app (`openPrivateCrew`), so the pill keeps reading "This Crew".
 *
 * Nowhere else: a dashboard with no private server, a signed-out or unreachable
 * server's dashboard (Settings > Remote Crew says why), a teammate's view of the
 * owner's dashboard and an embedded pane draw no pill.
 *
 * Two forms: `bar` sits inside the desktop top bar's search field and names the
 * server and the role when the field has room (a container query), and `phone`
 * sits in the phone header's leading cell, keeps the mark and the name, and has
 * a 44px touch target from an invisible overhang (`shell-chrome.css`).
 */
import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Home, Lock, Users } from 'lucide-react'
import type { CrewContext } from '../hooks/useCrewContext'
import { PRIVATE_SERVER_CREWS_KEY } from '../hooks/usePrivateServers'
import { useBranding } from '../hooks/useBranding'
import { HostedCrewsGroup, hostedRoleText, hostedWhereText } from './HostedCrewsGroup'
import { PrivateServerCrewsGroup } from './PrivateServerCrewsGroup'
import { useLabelTip } from './InstantTip'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger,
} from './ui/dropdown-menu'

function LocalGroup({ close }: { close: () => void }) {
  const { t } = useTranslation()
  const { instanceLabel } = useBranding()
  return (
    <div role="group" aria-label={t('components.crewPill.this_crew')} data-testid="crew-pill-local-group">
      <DropdownMenuLabel>{t('components.crewPill.this_crew')}</DropdownMenuLabel>
      <DropdownMenuItem
        role="menuitemradio"
        aria-checked
        data-testid="crew-pill-local-row"
        onSelect={close}
      >
        <Home className="lucide-inline shrink-0" aria-hidden />
        <span className="flex flex-col min-w-0 flex-1">
          <span className="truncate">{instanceLabel || t('components.crewPill.this_crew')}</span>
          <span className="truncate text-[12px] text-muted">{t('components.crewPill.this_computer')}</span>
        </span>
        <Check className="lucide-inline shrink-0 text-accent" aria-hidden />
      </DropdownMenuItem>
    </div>
  )
}

export default function CrewContextPill({ ctx, form }: { ctx: CrewContext; form: 'bar' | 'phone' }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const hosted = ctx.kind === 'hosted' ? ctx.list : null
  const where = hosted ? hostedWhereText(hosted) : t('components.crewPill.local_where')
  const name = hosted ? hosted.current.name : t('components.crewPill.this_crew')
  const Glyph = hosted ? (hosted.current.kind === 'team' ? Users : Lock) : Home
  const tip = useLabelTip(where)
  const close = () => setOpen(false)
  const ref = useRef<HTMLButtonElement>(null)
  // The bar form lies over the left end of the search trigger; the trigger's
  // label starts after the width reported here (`--tb-pill-w`, shell-chrome.css).
  useLayoutEffect(() => {
    const el = ref.current
    const group = form === 'bar' ? el?.closest<HTMLElement>('.tb-search-group') : null
    if (!el || !group) return
    const report = () => group.style.setProperty('--tb-pill-w', `${Math.ceil(el.getBoundingClientRect().width)}px`)
    report()
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(report)
    ro?.observe(el)
    return () => {
      ro?.disconnect()
      group.style.removeProperty('--tb-pill-w')
    }
  }, [form])
  return (
    <DropdownMenu
      open={open}
      onOpenChange={next => {
        setOpen(next)
        // The list shows what was read last; opening the menu reads it again.
        if (!next) return
        if (ctx.kind === 'hosted') ctx.refetch()
        else void queryClient.invalidateQueries({ queryKey: PRIVATE_SERVER_CREWS_KEY })
      }}
    >
      <DropdownMenuTrigger asChild>
        <button
          ref={ref}
          type="button"
          data-testid="crew-pill"
          data-form={form}
          data-kind={ctx.kind}
          aria-label={where}
          {...tip.handlers}
          className={
            'tb-crew-pill relative flex items-center gap-1.5 h-6 px-2 min-w-0 rounded-[10px] border-none cursor-pointer '
            + 'text-[12px] font-semibold whitespace-nowrap bg-accent-subtle text-accent hover:brightness-95 focus-ring '
            + (form === 'bar' ? 'max-w-full shrink' : 'shrink')
          }
        >
          {open ? null : tip.bubble}
          <Glyph className="lucide-inline shrink-0" aria-hidden data-testid="crew-pill-glyph" data-kind={hosted?.current.kind ?? 'local'} />
          <span className="tb-crew-pill-name truncate min-w-0">{name}</span>
          {hosted && (
            <>
              <span className="tb-crew-pill-server truncate min-w-0 font-normal text-muted" data-testid="crew-pill-server">
                {hosted.server.name}
              </span>
              <span className="tb-crew-pill-role shrink-0 font-medium text-[11px] text-muted" data-testid="crew-pill-role">
                {hostedRoleText(hosted.current)}
              </span>
            </>
          )}
          <ChevronDown className="lucide-inline shrink-0 opacity-70" aria-hidden />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        sideOffset={6}
        className="w-[min(360px,calc(100vw-16px))] max-h-[min(70vh,560px)] overflow-y-auto"
        data-testid="crew-pill-menu"
        aria-label={t('components.crewPill.menu_label')}
      >
        {hosted ? (
          <HostedCrewsGroup list={hosted} close={close} />
        ) : (
          <>
            <LocalGroup close={close} />
            {ctx.kind === 'local' && ctx.groups.map(group => (
              <PrivateServerCrewsGroup key={group.server.id} group={group} close={close} />
            ))}
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
