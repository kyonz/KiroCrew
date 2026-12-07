/**
 * Settings (administrators only): the server's live settings, one section per
 * tab, in the dashboard's own Settings layout (`SidePanelLayout`, path tabs
 * under `/admin/settings/<section>`, grouped cards).
 */
import { useMemo, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Boxes, FileJson, Gauge, KeyRound, Palette, Server, ShieldCheck, Users } from 'lucide-react'
import SidePanelLayout, { type SidePanelTab } from '../../components/SidePanelLayout'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, CardFrameContext, ContentSkeleton } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { ROUTES } from '../routes'
import { RunAsSection } from './RunAsSection'
import { SandboxesSection } from './SandboxesSection'
import { SignInSection } from './SignInSection'
import { BrandingSection, JsonSection, LimitsSection, ServerSection } from './SimpleSections'
import { UsersSection } from './UsersSection'
import { SectionArtContext } from './fields'
import { ART, type Art } from '../art'

const SERVER = 'server'

interface Known { label: string; icon: ReactNode; tile: string; art: Art; render: () => ReactNode }

function known(): Record<string, Known> {
  return {
    sign_in: { art: ART.signIn, label: i18nT('privateCrews.settingsNav.sign_in'), icon: <ShieldCheck size={16} />, tile: 'var(--tile-blue)', render: () => <SignInSection /> },
    users: { art: ART.users, label: i18nT('privateCrews.settingsNav.users'), icon: <Users size={16} />, tile: 'var(--tile-green)', render: () => <UsersSection /> },
    branding: { art: ART.branding, label: i18nT('privateCrews.settingsNav.branding'), icon: <Palette size={16} />, tile: 'var(--tile-pink)', render: () => <BrandingSection /> },
    sandboxes: { art: ART.sandboxes, label: i18nT('privateCrews.settingsNav.sandboxes'), icon: <Boxes size={16} />, tile: 'var(--tile-teal)', render: () => <SandboxesSection /> },
    run_as: { art: ART.runAs, label: i18nT('privateCrews.settingsNav.run_as'), icon: <KeyRound size={16} />, tile: 'var(--tile-orange)', render: () => <RunAsSection /> },
    limits: { art: ART.limits, label: i18nT('privateCrews.settingsNav.limits'), icon: <Gauge size={16} />, tile: 'var(--tile-purple)', render: () => <LimitsSection /> },
  }
}

/** A section id the portal has no form for, made readable. */
function readable(id: string): string {
  return id.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())
}

export function SettingsPage() {
  const list = useQuery({ queryKey: QK.settings, queryFn: portalApi.settingsSections })
  const sections = useMemo(() => known(), [])
  const ids = (list.data?.sections ?? []).map(s => s.id)
  const artOf = (tab: string) => (tab === SERVER
    ? { art: ART.server, icon: <Server /> }
    : sections[tab] ? { art: sections[tab].art, icon: sections[tab].icon } : { art: ART.settings, icon: <FileJson /> })
  const tabs: SidePanelTab[] = [
    ...ids.map(id => {
      const k = sections[id]
      return k
        ? { key: id, label: k.label, icon: k.icon, tile: k.tile, ownHeader: true }
        : { key: id, label: readable(id), icon: <FileJson size={16} />, tile: 'var(--tile-gray)', ownHeader: true }
    }),
    { key: SERVER, label: i18nT('privateCrews.settingsNav.server'), icon: <Server size={16} />, tile: 'var(--tile-gray)', dividerBefore: true, ownHeader: true },
  ]

  if (list.isPending) return <div className="p-4 md:p-6"><ContentSkeleton rows={6} /></div>
  if (list.isError) {
    return (
      <div className="p-6">
        <ErrorNotice
          message={errorText(list.error, i18nT('privateCrews.settings.load_failed'))}
          noHandoffReason="the portal runs no agent"
          actions={<Btn onClick={() => { void list.refetch() }}>{i18nT('privateCrews.common.retry')}</Btn>}
        />
      </div>
    )
  }
  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="settings-page">
      <SidePanelLayout title={i18nT('privateCrews.nav.settings')} tabs={tabs} basePath={ROUTES.settings} rememberKey="pcs-settings">
        {tab => (
          <CardFrameContext.Provider value="grouped">
            <SectionArtContext.Provider value={artOf(tab)}>
            {tab === SERVER
              ? <ServerSection bootstrap={list.data.bootstrap} />
              : sections[tab]
                ? <div key={tab}>{sections[tab].render()}</div>
                : <JsonSection key={tab} id={tab} title={readable(tab)} />}
            </SectionArtContext.Provider>
          </CardFrameContext.Provider>
        )}
      </SidePanelLayout>
    </div>
  )
}
