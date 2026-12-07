import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { safeGetItem, safeRemoveItem, safeSetItem } from '../utils/safeStorage'
import { getProductName } from '../i18n'
import { readWhiteLabel, STOCK_WHITE_LABEL, type WhiteLabel } from '../whiteLabel/whiteLabel'
import { applyBrandAccent } from '../whiteLabel/brandAccent'

/**
 * `directLocal` and `desktopLauncher` are the two halves of the gate on the
 * OS-desktop file actions (see `useCanReveal` in FilePathMenu): the browser is on
 * the gateway host, and that host can open a file manager right now (the gateway
 * decides that from its own launcher and desktop session). Both default to
 * false, so a gateway that could not be read offers neither action.
 *
 * `instanceLabel` is `dashboard.instance_label`, empty when unset.
 */
export interface Branding {
  botName: string
  instanceLabel: string
  avatar: string
  directLocal: boolean
  desktopLauncher: boolean
  /** `dashboard.remote_editor.editor` and `.host` for the "Open in <editor>"
   *  row in the Markdown panel's ⋯ menu (`MarkdownPanelHeader.tsx`); "" = not set. */
  remoteEditor: string
  remoteEditorHost: string
  /** `dashboard.white_label`; the stock value until the branding read lands. */
  whiteLabel: WhiteLabel
}

/** The stock avatar; the gateway serves the white-label logo here too, so a
 *  white label only swaps it for its own cache-busted URL. */
const STOCK_AVATAR = '/logo.png'

const defaults: Branding = {
  // Resolved per render instead (see `stockBotName`): a module constant would
  // freeze the name before the runtime white label applies.
  botName: '',
  instanceLabel: '',
  avatar: STOCK_AVATAR,
  directLocal: false,
  desktopLauncher: false,
  remoteEditor: '',
  remoteEditorHost: '',
  whiteLabel: STOCK_WHITE_LABEL,
}
const BrandingContext = createContext<Branding>(defaults)

/** The last instance label this origin served, read by index.html to title the
 *  tab before React mounts and used here until the branding fetch lands. */
const INSTANCE_LABEL_KEY = 'mc-instance-label'

function cachedInstanceLabel(): string {
  return safeGetItem(INSTANCE_LABEL_KEY) ?? ''
}

export function BrandingProvider({ children }: { children: ReactNode }) {
  // Runs on the app-wide QueryClient (both production mounts sit inside it).
  // That client's ambient retry policy only retries ONCE for a non-429 error
  // (api/queryClient.ts retryPolicy = failureCount < 1), and with
  // staleTime: Infinity nothing refetches later — so a couple of transient
  // startup failures would strand directLocal false until a page reload. We
  // therefore pin retry: 3 on this query itself, and keep polling while there
  // is still no data, so a gateway that was down at load recovers the real
  // branding without a reload. Once data lands the interval switches off.
  const { data } = useQuery({
    queryKey: ['branding'],
    queryFn: () => api.branding(),
    retry: 3,
    staleTime: Infinity,
    refetchInterval: q => (q.state.data ? false : 30_000),
  })
  const [cachedLabel] = useState(cachedInstanceLabel)
  const instanceLabel = data?.instance_label ?? ''
  useEffect(() => {
    if (!data) return
    if (instanceLabel) safeSetItem(INSTANCE_LABEL_KEY, instanceLabel)
    else safeRemoveItem(INSTANCE_LABEL_KEY)
  }, [data, instanceLabel])
  const whiteLabel = readWhiteLabel(data?.white_label)
  // The brand accent follows the branding read once it lands; before that the
  // served shell's meta painted it (main.tsx), and it is left as it is.
  const brandAccent = data ? (whiteLabel.brandAccent ? whiteLabel.themeColor : '') : null
  useEffect(() => {
    if (brandAccent !== null) applyBrandAccent(brandAccent)
  }, [brandAccent])
  const b: Branding = data
    ? {
        botName: data.bot_name || whiteLabel.productName || getProductName(),
        instanceLabel,
        avatar: (data.avatar && data.avatar !== STOCK_AVATAR ? data.avatar : '') || whiteLabel.logoUrl || STOCK_AVATAR,
        directLocal: !!data.direct_local,
        desktopLauncher: !!data.desktop_launcher,
        remoteEditor: data.remote_editor?.editor ?? '',
        remoteEditorHost: data.remote_editor?.host ?? '',
        whiteLabel,
      }
    : { ...defaults, botName: getProductName(), instanceLabel: cachedLabel }
  return <BrandingContext.Provider value={b}>{children}</BrandingContext.Provider>
}

/**
 * Branding a host already holds, for a surface that is not a gateway's
 * dashboard and so has no `GET /api/dashboard/branding` to read: the Private
 * Shared Crews portal maps its server's `GET /api/v1/info` onto it. Every
 * reader (`useBranding`, `useWhiteLabel`, the rail's brand row) then sees the
 * host's name, logo and white label exactly as a gateway's would.
 */
export function BrandingValueProvider({ value, children }: { value: Partial<Branding>; children: ReactNode }) {
  const b: Branding = { ...defaults, botName: getProductName(), ...value }
  return <BrandingContext.Provider value={b}>{children}</BrandingContext.Provider>
}

/** The branding in effect. Outside a `BrandingProvider` (a test, a pane) it is
 *  the stock branding under the current product name. */
export function useBranding(): Branding {
  const b = useContext(BrandingContext)
  return b.botName ? b : { ...b, botName: getProductName() }
}
