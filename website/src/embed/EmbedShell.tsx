/**
 * The `/embed/*` frame: one catalogue component, optionally under the session
 * tab strip, with no dashboard chrome.
 *
 * Two kinds of host load it. The IntelliJ plugin and the desktop app load it
 * with no embed token; for them this is exactly the frame it always was
 * (`KiroCrewNavBridge`, the tab strip, the chat, sessions and settings routes).
 * A third-party console loads it with a token minted for its origin; then
 * `GET /api/embed/context` answers `embedded: true` and the frame also opens the
 * `kirocrew-embed/1` host channel and refuses any component the token does not
 * name.
 *
 * Query params read once at load (later in-frame navigation drops them):
 * `chrome=0` hides the tab strip, `theme=light|dark` paints a mode.
 */
import { Suspense, lazy, useRef, useState, type ReactNode } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import ChatPage from '../pages/ChatPage'
import ErrorBoundary from '../components/ErrorBoundary'
import ErrorNotice from '../components/ErrorNotice'
import KiroCrewNavBridge from '../components/KiroCrewNavBridge'
import EmbedTabStrip from '../components/EmbedTabStrip'
import { ContentSkeleton } from '../components/ui'
import { CorePopoutPage, corePopoutPage } from '../pages/corePopoutPages'
import { lazyPage } from '../shell/routes'
import { i18nT } from '../i18n/t'
import {
  EMBED_CATALOG, embedCatalogEntry, embedComponentAllowed, embedComponentForPath, embedPath,
  type EmbedComponentId,
} from './catalog'
import { activeEmbedContext, useEmbedContext } from './context'
import EmbedHostBridge from './EmbedHostBridge'
import type { EmbedThemeMode } from './themeOverrides'

const SelectionActionLayer = lazy(() => import('../selectionActions/SelectionActionLayer'))
const EmbedSettingsPage = lazyPage(() => import('../pages/EmbedSettingsPage'))

/** What the frame's URL asked for when it loaded. */
export interface EmbedLaunch {
  chrome: boolean
  mode: EmbedThemeMode | null
  component: EmbedComponentId | null
}

export function readEmbedLaunch(pathname: string, search: string): EmbedLaunch {
  const qs = new URLSearchParams(search)
  const theme = qs.get('theme')
  return {
    chrome: qs.get('chrome') !== '0',
    mode: theme === 'light' || theme === 'dark' ? theme : null,
    component: embedComponentForPath(pathname)?.id ?? null,
  }
}

function componentElement(id: EmbedComponentId): ReactNode {
  switch (id) {
    case 'chat': return <ChatPage embedded embedMode="chat" />
    case 'sessions': return <ChatPage embedded embedMode="sessions" />
    case 'settings': return <EmbedSettingsPage />
    case 'projects': return <CorePopoutPage entry={corePopoutPage('/projects')!} />
    case 'channels': return <CorePopoutPage entry={corePopoutPage('/channels')!} />
  }
}

/** The notice a token-scoped frame shows for a component it may not show. */
export function EmbedComponentRefused({ id }: { id: EmbedComponentId }) {
  return (
    <div className="h-full flex items-center justify-center p-6" data-testid="embed-component-refused">
      <div className="max-w-[480px] w-full">
        <ErrorNotice
          title={i18nT('embed.refused.title')}
          message={i18nT('embed.refused.message', { component: i18nT(embedCatalogEntry(id).labelKey) })}
          noHandoffReason="The token the host minted decides this; nothing in this frame can change it."
        />
      </div>
    </div>
  )
}

export default function EmbedShell() {
  const location = useLocation()
  const [launch] = useState(() => readEmbedLaunch(location.pathname, location.search))
  const rootRef = useRef<HTMLDivElement>(null)
  const contextQuery = useEmbedContext()
  const context = activeEmbedContext(contextQuery.data)
  // A token-scoped frame waits for its scope before drawing a component, so a
  // refused one never flashes. A failed read is an un-embedded frame.
  if (contextQuery.isPending) return <div className="h-screen supports-[height:100dvh]:h-dvh w-screen bg-bg"><ContentSkeleton /></div>

  const allowed = context?.components ?? []
  const may = (id: EmbedComponentId) => !context || embedComponentAllowed(id, allowed)
  const firstAllowed = EMBED_CATALOG.find(e => may(e.id))?.id ?? 'sessions'
  const refusedAtLoad = launch.component && !may(launch.component) ? launch.component : null
  const showTabStrip = launch.chrome && embedCatalogEntry(launch.component ?? 'sessions').tabStrip
    && may('chat') && may('sessions')

  return (
    <div ref={rootRef} className="h-screen supports-[height:100dvh]:h-dvh w-screen overflow-hidden bg-bg flex flex-col" data-testid="embed-shell">
      <KiroCrewNavBridge />
      {context && (
        <EmbedHostBridge context={context} rootRef={rootRef} initialMode={launch.mode} refusedComponent={refusedAtLoad} />
      )}
      <Suspense fallback={null}><SelectionActionLayer /></Suspense>
      {showTabStrip && <EmbedTabStrip />}
      <div className="flex-1 min-h-0">
        <Routes>
          {EMBED_CATALOG.map(entry => (
            <Route
              key={entry.id}
              path={entry.route}
              element={(
                <ErrorBoundary>
                  {may(entry.id)
                    ? <Suspense fallback={<ContentSkeleton />}>{componentElement(entry.id)}</Suspense>
                    : <EmbedComponentRefused id={entry.id} />}
                </ErrorBoundary>
              )}
            />
          ))}
          <Route path="*" element={<Navigate to={embedPath(may('sessions') ? 'sessions' : firstAllowed)} replace />} />
        </Routes>
      </div>
    </div>
  )
}
