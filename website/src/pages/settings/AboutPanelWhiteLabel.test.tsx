import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { AboutWhiteLabelLine } from './AboutPanelWhiteLabel'
import { BrandingProvider, useBranding } from '../../hooks/useBranding'
import { STOCK_WHITE_LABEL, type WhiteLabel } from '../../whiteLabel/whiteLabel'

const wl = (over: Partial<WhiteLabel>): WhiteLabel => ({ ...STOCK_WHITE_LABEL, ...over })

afterEach(cleanup)

describe('About: the white label line', () => {
  it('renders nothing on a stock dashboard', () => {
    const { container } = render(<AboutWhiteLabelLine whiteLabel={STOCK_WHITE_LABEL} />)
    expect(container.innerHTML).toBe('')
  })

  it('credits the upstream while a custom name is set', () => {
    render(<AboutWhiteLabelLine whiteLabel={wl({ productName: 'Acme Agent' })} />)
    expect(screen.getByTestId('about-powered-by').textContent).toBe('Powered by Kiro Crew')
  })

  it('drops the credit when the operator turns it off, or the name is the upstream one', () => {
    render(<AboutWhiteLabelLine whiteLabel={wl({ productName: 'Acme Agent', showPoweredBy: false })} />)
    expect(screen.queryByTestId('about-powered-by')).toBeNull()
    cleanup()
    render(<AboutWhiteLabelLine whiteLabel={wl({ productName: 'Kiro Crew' })} />)
    expect(screen.queryByTestId('about-powered-by')).toBeNull()
  })

  it('links the support URL in a new tab', () => {
    render(<AboutWhiteLabelLine whiteLabel={wl({ supportUrl: 'https://help.example.test/' })} />)
    const link = screen.getByRole('link', { name: 'Get support' })
    expect(link.getAttribute('href')).toBe('https://help.example.test/')
    expect(link.getAttribute('target')).toBe('_blank')
    expect(link.getAttribute('rel')).toContain('noopener')
  })
})

describe('useBranding and the white label', () => {
  function Probe() {
    const b = useBranding()
    return <div data-testid="probe">{`${b.botName}|${b.avatar}|${b.whiteLabel.supportUrl}`}</div>
  }

  it('names the dashboard and shows its logo from the white label when bot_name and avatar are unset', async () => {
    server.use(http.get('*/api/dashboard/branding', () => HttpResponse.json({
      bot_name: '', avatar: '/logo.png',
      white_label: { active: true, product_name: 'Acme Agent', logo_url: '/api/white-label/assets/logo?v=abc', support_url: 'https://help.example.test/' },
    })))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><BrandingProvider><Probe /></BrandingProvider></QueryClientProvider>)
    await waitFor(() => expect(screen.getByTestId('probe').textContent)
      .toBe('Acme Agent|/api/white-label/assets/logo?v=abc|https://help.example.test/'))
  })

  it('keeps a configured bot name and avatar over the white label', async () => {
    server.use(http.get('*/api/dashboard/branding', () => HttpResponse.json({
      bot_name: 'Pebble', avatar: '/api/avatar.png',
      white_label: { active: true, product_name: 'Acme Agent', logo_url: '/api/white-label/assets/logo?v=abc' },
    })))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><BrandingProvider><Probe /></BrandingProvider></QueryClientProvider>)
    await waitFor(() => expect(screen.getByTestId('probe').textContent).toBe('Pebble|/api/avatar.png|'))
  })

  it('is the stock branding under the product name before the read lands', () => {
    render(<Probe />)
    expect(screen.getByTestId('probe').textContent).toBe('Kiro Crew|/logo.png|')
  })
})
