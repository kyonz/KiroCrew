import { LifeBuoy } from 'lucide-react'
import { UPSTREAM_PRODUCT_NAME } from '../../i18n'
import { i18nT } from '../../i18n/t'
import type { WhiteLabel } from '../../whiteLabel/whiteLabel'

/**
 * The white label's line in the About hero: the upstream credit while a custom
 * product name is shown (`show_powered_by`), and the operator's support link.
 * Renders nothing on a stock dashboard.
 *
 * The credit names the upstream project literally (`UPSTREAM_PRODUCT_NAME`):
 * it attributes the software, so it must not follow the product name.
 */
export function AboutWhiteLabelLine({ whiteLabel }: { whiteLabel: WhiteLabel }) {
  const renamed = whiteLabel.productName !== '' && whiteLabel.productName !== UPSTREAM_PRODUCT_NAME
  const credit = renamed && whiteLabel.showPoweredBy
  if (!credit && !whiteLabel.supportUrl) return null
  return (
    <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] text-muted" data-testid="about-white-label">
      {credit && (
        <span data-testid="about-powered-by">{i18nT('whiteLabel.powered_by', { upstream: UPSTREAM_PRODUCT_NAME })}</span>
      )}
      {whiteLabel.supportUrl && (
        <a
          href={whiteLabel.supportUrl}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-accent hover:underline"
          data-testid="about-support-link"
        >
          <LifeBuoy className="lucide-inline" aria-hidden />
          {i18nT('whiteLabel.support_link')}
        </a>
      )}
    </div>
  )
}
