/**
 * The brand accent follows the branding read (`BrandingProvider`): painted when
 * the theme colour is set and the accent is on, removed otherwise, and left as
 * the served shell's meta painted it until the read lands.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const branding = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({ api: { branding } }))

import { BrandingProvider } from '../hooks/useBranding'
import { BRAND_ACCENT_STYLE_ID, applyBrandAccent, deriveBrandAccent } from './brandAccent'

let client: QueryClient

function mount() {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <BrandingProvider><span /></BrandingProvider>
    </QueryClientProvider>,
  )
}

const style = () => document.getElementById(BRAND_ACCENT_STYLE_ID)

beforeEach(() => { branding.mockReset() })
afterEach(() => {
  cleanup()
  client?.clear()
  style()?.remove()
})

describe('BrandingProvider brand accent', () => {
  it('paints the theme colour as the accent and repaints after a change', async () => {
    branding.mockResolvedValue({ white_label: { theme_color: '#0055aa', brand_accent: true } })
    mount()
    await waitFor(() => expect(style()?.textContent).toContain(deriveBrandAccent('#0055aa', 'light')!['--accent']))
    branding.mockResolvedValue({ white_label: { theme_color: '#7c3aed', brand_accent: true } })
    await client.invalidateQueries({ queryKey: ['branding'] })
    await waitFor(() => expect(style()?.textContent).toContain(deriveBrandAccent('#7c3aed', 'light')!['--accent']))
  })

  it('removes the accent the shell painted when the read says it is off', async () => {
    applyBrandAccent('#0055aa')
    branding.mockResolvedValue({ white_label: { theme_color: '#0055aa', brand_accent: false } })
    mount()
    await waitFor(() => expect(branding).toHaveBeenCalled())
    await waitFor(() => expect(style()).toBeNull())
  })

  it('removes it when no theme colour is set', async () => {
    applyBrandAccent('#0055aa')
    branding.mockResolvedValue({ white_label: { theme_color: '' } })
    mount()
    await waitFor(() => expect(style()).toBeNull())
  })

  it('leaves the shell’s accent alone while the read is pending', () => {
    applyBrandAccent('#0055aa')
    branding.mockReturnValue(new Promise(() => {}))
    mount()
    expect(style()).not.toBeNull()
  })
})
