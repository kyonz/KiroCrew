/**
 * The integrator snippet the Settings > Embedding "Try it" minter produces:
 * HTML text handed to a host page, never shown as words. No catalog import,
 * no JSX, no DOM access: data in, markup string out, which is what lets
 * `eslint.i18n.config.js` exempt this path.
 */
import type { EmbedComponentId } from './catalog'

/** The path the gateway serves the SDK's browser build at. */
export const EMBED_SDK_PATH = '/embed-sdk/kirocrew-embed.js'

/** Escape *value* for a double-quoted HTML attribute. */
function attr(value: string): string {
  return value.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

/**
 * A pasteable host page fragment: the SDK script from this gateway and one
 * `<kiro-crew-embed>` carrying a freshly minted token. The token is short-lived
 * and scoped to *origin*, which is why this is a trial, not an integration:
 * a real host mints server-side with a host key and uses `token-url`.
 */
export function embedSnippet({ gatewayOrigin, component, token }: {
  gatewayOrigin: string
  component: EmbedComponentId
  token: string
}): string {
  return [
    `<script src="${attr(gatewayOrigin + EMBED_SDK_PATH)}"></script>`,
    `<kiro-crew-embed base-url="${attr(gatewayOrigin)}" component="${attr(component)}" token="${attr(token)}" style="display:block;height:640px"></kiro-crew-embed>`,
  ].join('\n')
}
