/**
 * The runtime product name: the gateway's `<meta name="kirocrew-product-name">`
 * applied before `initI18n()`, under an edition's compiled name.
 *
 * Each case loads a fresh copy of the i18n module over an i18next that has not
 * been initialized yet, because the shared one was initialized by the vitest
 * setup file and both setters refuse to act after init.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

async function freshI18n() {
  vi.resetModules()
  vi.doMock('i18next', () => {
    const instance = { isInitialized: false, use: () => instance, init: () => Promise.resolve(), t: (k: string) => k, options: {} }
    return { default: instance }
  })
  const i18n = await import('../i18n')
  const runtime = await import('./runtimeProductName')
  return { ...i18n, ...runtime }
}

function docWithMeta(content: string | null): Pick<Document, 'querySelector'> {
  const doc = document.implementation.createHTMLDocument('t')
  if (content !== null) {
    const meta = doc.createElement('meta')
    meta.name = 'kirocrew-product-name'
    meta.content = content
    doc.head.appendChild(meta)
  }
  return doc
}

afterEach(() => {
  vi.doUnmock('i18next')
  vi.resetModules()
})

describe('runtime product name', () => {
  it('reads the meta the gateway injects', async () => {
    const { readRuntimeProductName } = await freshI18n()
    expect(readRuntimeProductName(docWithMeta('  Acme Agent  '))).toBe('Acme Agent')
    expect(readRuntimeProductName(docWithMeta(null))).toBe('')
  })

  it('applies the meta over the stock name', async () => {
    const { applyRuntimeProductName, getProductName, UPSTREAM_PRODUCT_NAME } = await freshI18n()
    expect(applyRuntimeProductName(docWithMeta('Acme Agent'))).toBe(true)
    expect(getProductName()).toBe('Acme Agent')
    // The upstream credit never follows the product name.
    expect(UPSTREAM_PRODUCT_NAME).toBe('Kiro Crew')
  })

  it('leaves the stock name for a missing or blank meta', async () => {
    const { applyRuntimeProductName, getProductName } = await freshI18n()
    expect(applyRuntimeProductName(docWithMeta(null))).toBe(false)
    expect(applyRuntimeProductName(docWithMeta('   '))).toBe(false)
    expect(getProductName()).toBe('Kiro Crew')
  })

  it("steps aside for an edition's compiled name", async () => {
    const { applyRuntimeProductName, getProductName, setProductName } = await freshI18n()
    setProductName('Edition Crew')
    expect(applyRuntimeProductName(docWithMeta('Acme Agent'))).toBe(false)
    expect(getProductName()).toBe('Edition Crew')
  })

  it('lets an edition name set after the runtime one win', async () => {
    const { applyRuntimeProductName, getProductName, setProductName } = await freshI18n()
    applyRuntimeProductName(docWithMeta('Acme Agent'))
    setProductName('Edition Crew')
    expect(getProductName()).toBe('Edition Crew')
  })

  it('refuses quietly once i18n is initialized', async () => {
    vi.resetModules()
    const { setRuntimeProductName, getProductName } = await import('../i18n')
    // The setup file initialized the real instance: runtime data must not throw.
    expect(setRuntimeProductName('Acme Agent')).toBe(false)
    expect(getProductName()).toBe('Kiro Crew')
  })
})
