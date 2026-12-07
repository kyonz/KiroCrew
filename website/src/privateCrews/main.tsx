// The Private Shared Crews server's portal: the dashboard's own providers,
// theme, i18n and components, mounted over the private server's REST API
// instead of a gateway's. Built by Vite as the `private-crews` entry
// (private-crews.html) and served at `/` by `kiro_crew.private_crews.portal`.
//
// The white label's product name comes first, from the
// `<meta name="kirocrew-product-name">` the server writes into the page, so
// every `{{productName}}` string renders the organization's name from the
// first paint, exactly as on a white-labelled gateway.
import '../whiteLabel/runtimeProductName'
import { StrictMode, startTransition } from 'react'
import { createRoot } from 'react-dom/client'
import { Provider } from 'react-redux'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import { store } from '../store'
import { ThemeProvider } from '../hooks/useTheme'
import { LanguageProvider } from '../i18n/LanguageProvider'
import { ensureCatalog, i18next, initI18n } from '../i18n/lazy'
import { DEFAULT_LANGUAGE } from '../i18n/languages'
import { AppMotionConfig } from '../AppMotionConfig'
import ErrorBoundary from '../components/ErrorBoundary'
import { NavigationLeaveGuardProvider } from '../components/NavigationLeaveGuard'
import { applyBrandAccentFromMeta } from '../whiteLabel/brandAccent'
import { installScrollReveal } from '../lib/scrollReveal'
import { newPortalQueryClient } from './queryClient'
import { PortalApp } from './PortalApp'
import { legacyHashRoute } from './routes'
import '../index.css'

initI18n()
const catalogReady = ensureCatalog(i18next.language).then(async (loaded) => {
  if (!loaded && i18next.language !== DEFAULT_LANGUAGE) await i18next.changeLanguage(DEFAULT_LANGUAGE)
})

// The portal is a set of pages, not the chat app: pinch-zoom stays on (WCAG
// 1.4.4), so the dashboard's page-zoom suppression is not installed here.
installScrollReveal()
// The organization's accent from the page's meta, before the first paint.
applyBrandAccentFromMeta()

// The portal before this one routed on the hash (`/#/crews`), and a server
// still hands out `/#/set-password?token=...` links: move such an address onto
// the path before the router reads it.
const moved = legacyHashRoute(window.location.hash)
if (moved) window.history.replaceState(null, '', moved)

const queryClient = newPortalQueryClient()

void catalogReady.then(() => {
  const root = createRoot(document.getElementById('root')!)
  startTransition(() => {
    root.render(
      <AppMotionConfig>
        <StrictMode>
          <ErrorBoundary root scope="private-crews-portal">
            <QueryClientProvider client={queryClient}>
              <Provider store={store}>
                <LanguageProvider>
                  <ThemeProvider>
                    <NavigationLeaveGuardProvider>
                      <BrowserRouter>
                        <PortalApp />
                      </BrowserRouter>
                    </NavigationLeaveGuardProvider>
                  </ThemeProvider>
                </LanguageProvider>
              </Provider>
            </QueryClientProvider>
          </ErrorBoundary>
        </StrictMode>
      </AppMotionConfig>,
    )
  })
})
