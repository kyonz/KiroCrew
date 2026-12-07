import { useBranding } from '../hooks/useBranding'
import { STOCK_WHITE_LABEL, type WhiteLabel } from './whiteLabel'

/**
 * The white label in effect. Reads `useBranding().whiteLabel`, and the stock
 * white label where a branding value carries none (a host or a test that
 * supplies its own branding object), so a reader never has to guard.
 */
export function useWhiteLabel(): WhiteLabel {
  return useBranding().whiteLabel ?? STOCK_WHITE_LABEL
}
