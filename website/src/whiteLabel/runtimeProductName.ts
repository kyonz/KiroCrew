/**
 * The white label's product name, applied before the first render.
 *
 * A white-labelled gateway injects `<meta name="kirocrew-product-name">` into
 * the served `index.html`. This module reads it and hands it to
 * `setRuntimeProductName()` at import time, so `{{productName}}` renders the
 * operator's name from the first paint.
 *
 * `main.tsx` imports it right after `./extensions`: an edition's compiled
 * `setProductName()` runs first and wins (the runtime setter steps aside), and
 * both land before `initI18n()`. Precedence: edition > runtime meta > stock.
 */
import { setRuntimeProductName } from '../i18n'

export const PRODUCT_NAME_META = 'kirocrew-product-name'

/** The product name the page's meta carries, or "" when there is none. */
export function readRuntimeProductName(doc: Pick<Document, 'querySelector'> = document): string {
  const meta = doc.querySelector<HTMLMetaElement>(`meta[name="${PRODUCT_NAME_META}"]`)
  return meta?.content?.trim() ?? ''
}

/** Apply the meta's product name; `true` when it took effect. */
export function applyRuntimeProductName(doc: Pick<Document, 'querySelector'> = document): boolean {
  const name = readRuntimeProductName(doc)
  return name ? setRuntimeProductName(name) : false
}

if (typeof document !== 'undefined') applyRuntimeProductName()
