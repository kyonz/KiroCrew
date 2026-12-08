import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { BrandingPanel } from './BrandingPanel'
import type { WhiteLabelConfig, WhiteLabelSettings } from '../../whiteLabel/settingsTypes'
import { deriveBrandAccent } from '../../whiteLabel/brandAccent'
import { draftPatch, draftProblems, refusedField, assetProblem } from './brandingDraft'

const STOCK: WhiteLabelConfig = {
  product_name: '',
  short_name: '',
  logo: '',
  favicon: '',
  theme_color: '',
  brand_accent: true,
  lock_theme: false,
  hidden_surfaces: [],
  support_url: '',
  show_powered_by: true,
}

let stored: WhiteLabelSettings
let puts: unknown[]
let uploads: { kind: string; type: string | null }[]
let deletes: string[]
let ownerOk: boolean
let qc: QueryClient

function mount() {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={qc}><BrandingPanel /></QueryClientProvider>)
}

beforeEach(() => {
  stored = { config: { ...STOCK }, assets: { logo: null, favicon: null } }
  puts = []
  uploads = []
  deletes = []
  ownerOk = true
  server.use(
    http.get('*/api/auth/me', () => HttpResponse.json({ owner_ok: ownerOk })),
    http.get('*/api/dashboard/branding', () => HttpResponse.json({ bot_name: '', avatar: '/logo.png' })),
    http.get('*/api/white-label', () => HttpResponse.json(stored)),
    http.put('*/api/white-label', async ({ request }) => {
      const body = await request.json() as Partial<WhiteLabelConfig>
      puts.push(body)
      if (body.product_name === 'Refused') {
        return HttpResponse.json({ error: 'product_name is reserved', field: 'product_name' }, { status: 400 })
      }
      stored = { ...stored, config: { ...stored.config, ...body } }
      return HttpResponse.json(stored)
    }),
    http.put('*/api/white-label/assets/:kind', ({ request, params }) => {
      const kind = String(params.kind)
      uploads.push({ kind, type: request.headers.get('Content-Type') })
      stored = { ...stored, assets: { ...stored.assets, [kind]: { url: `/api/white-label/assets/${kind}?v=1`, bytes: 2048, content_type: 'image/png' } } }
      return HttpResponse.json(stored)
    }),
    http.delete('*/api/white-label/assets/:kind', ({ params }) => {
      const kind = String(params.kind)
      deletes.push(kind)
      stored = { ...stored, assets: { ...stored.assets, [kind]: null } }
      return HttpResponse.json(stored)
    }),
  )
})
afterEach(() => { cleanup(); qc?.clear() })

const field = (name: string) => screen.getByLabelText(name) as HTMLInputElement

describe('BrandingPanel', () => {
  it('leaves the gaps between sections to SettingsSection', async () => {
    // A flex gap on the panel added 16px between each heading, its line and
    // its box, twice what every other Settings tab draws.
    mount()
    const panel = await screen.findByTestId('branding-panel')
    expect(panel.className).not.toMatch(/\bgap-/)
    expect(panel).not.toHaveClass('flex')
  })

  it('tells a teammate the tab is the owner’s and reads nothing', async () => {
    ownerOk = false
    let read = false
    server.use(http.get('*/api/white-label', () => { read = true; return HttpResponse.json(stored) }))
    mount()
    expect(await screen.findByTestId('branding-owner-only')).toBeTruthy()
    expect(read).toBe(false)
  })

  it('saves only the changed text fields with one Save, then refetches the branding', async () => {
    mount()
    const name = await screen.findByLabelText('Product name')
    const save = screen.getByRole('button', { name: 'Save' })
    expect((save as HTMLButtonElement).disabled).toBe(true)
    fireEvent.change(name, { target: { value: '  Acme Agent ' } })
    fireEvent.change(field('Brand color'), { target: { value: '#0055aa' } })
    expect(screen.getByTestId('branding-color-swatch')).toBeTruthy()
    qc.setQueryData(['branding'], { bot_name: '', avatar: '/logo.png' })
    fireEvent.click(save)
    await waitFor(() => expect(puts).toEqual([{ product_name: 'Acme Agent', theme_color: '#0055aa' }]))
    expect(await screen.findByText('Saved')).toBeTruthy()
    expect(field('Product name').value).toBe('Acme Agent')
    // The shell's branding read is invalidated, so the rail follows.
    expect(qc.getQueryState(['branding'])?.isInvalidated).toBe(true)
  })

  it('refuses a malformed field in place, without a request', async () => {
    mount()
    fireEvent.change(await screen.findByLabelText('Support link'), { target: { value: 'http://help.example.test' } })
    expect(screen.getByTestId('branding-support_url-problem').textContent).toContain('https://')
    expect(field('Support link').getAttribute('aria-invalid')).toBe('true')
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
    expect(puts).toEqual([])
  })

  it("shows the gateway's refusal under the field it names", async () => {
    mount()
    fireEvent.change(await screen.findByLabelText('Product name'), { target: { value: 'Refused' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect((await screen.findByTestId('branding-product_name-problem')).textContent).toContain('product_name is reserved')
    expect(field('Product name').getAttribute('aria-invalid')).toBe('true')
    // Typing again clears the refusal.
    fireEvent.change(field('Product name'), { target: { value: 'Acme' } })
    expect(screen.queryByTestId('branding-product_name-problem')).toBeNull()
  })

  it('writes the lock and credit switches at once', async () => {
    mount()
    fireEvent.click(await screen.findByRole('switch', { name: 'Lock the theme' }))
    await waitFor(() => expect(puts).toEqual([{ lock_theme: true }]))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Lock the theme' }).getAttribute('aria-checked')).toBe('true'))
    fireEvent.click(screen.getByRole('switch', { name: 'Credit Kiro Crew' }))
    await waitFor(() => expect(puts).toContainEqual({ show_powered_by: false }))
  })

  it('writes the brand accent switch, which starts on', async () => {
    mount()
    const sw = await screen.findByRole('switch', { name: 'Use the brand color as the accent' })
    expect(sw.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(sw)
    await waitFor(() => expect(puts).toEqual([{ brand_accent: false }]))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Use the brand color as the accent' }).getAttribute('aria-checked')).toBe('false'))
  })

  it('previews the accent derived from the unsaved colour while the brand accent is on', async () => {
    mount()
    fireEvent.change(await screen.findByLabelText('Brand color'), { target: { value: '#0055aa' } })
    const sample = screen.getByTestId('branding-preview-accent')
    expect(sample.dataset.accent).toBe(deriveBrandAccent('#0055aa', 'dark')!['--accent'])
    expect(sample.textContent).toBe('Button')
  })

  it('previews the theme accent while the brand accent is off', async () => {
    stored = { ...stored, config: { ...stored.config, theme_color: '#0055aa', brand_accent: false } }
    mount()
    const sample = await screen.findByTestId('branding-preview-accent')
    expect(sample.dataset.accent).toBe('')
    expect(sample.style.background).toBe('var(--accent)')
  })

  it('lists the hideable pages from the surface registry and writes the list', async () => {
    stored = { ...stored, config: { ...stored.config, hidden_surfaces: ['some-app'] } }
    mount()
    const list = await screen.findByTestId('branding-hidden-surfaces')
    // Sessions and Settings can never be hidden, so they are not offered.
    expect(within(list).queryByText('Sessions')).toBeNull()
    expect(within(list).queryByText('Settings')).toBeNull()
    const schedule = within(list).getByLabelText('Schedule') as HTMLInputElement
    expect(schedule.checked).toBe(false)
    fireEvent.click(schedule)
    // A saved id the registry does not know (an app's) is kept.
    await waitFor(() => expect(puts).toEqual([{ hidden_surfaces: ['some-app', 'schedule'] }]))
    await waitFor(() => expect((within(list).getByLabelText('Schedule') as HTMLInputElement).checked).toBe(true))
    fireEvent.click(within(list).getByLabelText('Schedule'))
    await waitFor(() => expect(puts).toContainEqual({ hidden_surfaces: ['some-app'] }))
  })

  it('uploads a logo as the raw body, previews it, and removes it', async () => {
    mount()
    const input = await screen.findByTestId('branding-asset-logo-input') as HTMLInputElement
    const file = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], 'logo.png', { type: 'image/png' })
    fireEvent.change(input, { target: { files: [file] } })
    await waitFor(() => expect(uploads).toEqual([{ kind: 'logo', type: 'image/png' }]))
    const preview = await screen.findByAltText('Current Logo') as HTMLImageElement
    expect(preview.getAttribute('src')).toBe('/api/white-label/assets/logo?v=1')
    fireEvent.click(screen.getByRole('button', { name: 'Remove Logo' }))
    await waitFor(() => expect(deletes).toEqual(['logo']))
    await waitFor(() => expect(screen.queryByAltText('Current Logo')).toBeNull())
  })

  it('refuses an SVG or an oversized image before uploading', async () => {
    mount()
    const input = await screen.findByTestId('branding-asset-favicon-input') as HTMLInputElement
    fireEvent.change(input, { target: { files: [new File(['<svg/>'], 'x.svg', { type: 'image/svg+xml' })] } })
    expect(screen.getByTestId('branding-asset-favicon-problem').textContent).toContain('PNG, JPEG, WebP or ICO')
    expect(uploads).toEqual([])
  })

  it('previews the unsaved name and colour', async () => {
    mount()
    fireEvent.change(await screen.findByLabelText('Product name'), { target: { value: 'Acme Agent' } })
    fireEvent.change(field('Brand color'), { target: { value: '#0055aa' } })
    expect(screen.getByTestId('branding-preview-name').textContent).toBe('Acme Agent')
    expect(screen.getByTestId('branding-preview-tab-title').textContent).toBe('Acme Agent')
    expect(screen.getByTestId('branding-preview-toolbar').style.background).toBeTruthy()
  })

  it('shows the organization-managed fields read-only under a notice', async () => {
    stored = { ...stored, config: { ...stored.config, managed_fields: ['product_name', 'logo', 'lock_theme', 'brand_accent', 'hidden_surfaces'] } }
    mount()
    expect((await screen.findByTestId('branding-managed')).textContent).toContain('Your organization manages')
    expect(field('Product name').disabled).toBe(true)
    expect(field('Support link').disabled).toBe(false)
    expect(screen.getByRole('switch', { name: 'Lock the theme' }).getAttribute('aria-disabled')).toBe('true')
    expect(screen.getByRole('switch', { name: 'Use the brand color as the accent' }).getAttribute('aria-disabled')).toBe('true')
    expect(screen.getByRole('switch', { name: 'Credit Kiro Crew' }).getAttribute('aria-disabled')).toBeNull()
    const list = screen.getByTestId('branding-hidden-surfaces')
    expect((within(list).getByLabelText('Schedule') as HTMLInputElement).disabled).toBe(true)
    expect(screen.getAllByTitle('Managed by your organization').length).toBeGreaterThan(0)
  })

  it('shows no managed notice when the organization manages nothing', async () => {
    mount()
    await screen.findByLabelText('Product name')
    expect(screen.queryByTestId('branding-managed')).toBeNull()
    expect(field('Product name').disabled).toBe(false)
  })

  it('says when the settings cannot be read', async () => {
    server.use(http.get('*/api/white-label', () => HttpResponse.json({ error: 'boom' }, { status: 500 })))
    mount()
    expect(await screen.findByTestId('branding-load-error')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy()
  })
})

describe('brandingDraft', () => {
  const draft = { product_name: '', short_name: '', support_url: '', theme_color: '' }

  it('mirrors the gateway limits', () => {
    expect(draftProblems({ ...draft, product_name: 'x'.repeat(41) })).toEqual({ product_name: 'too_long' })
    expect(draftProblems({ ...draft, product_name: 'x'.repeat(40) })).toEqual({})
    expect(draftProblems({ ...draft, short_name: 'x'.repeat(17) })).toEqual({ short_name: 'too_long' })
    expect(draftProblems({ ...draft, product_name: 'a\nb' })).toEqual({ product_name: 'control_chars' })
    expect(draftProblems({ ...draft, theme_color: '#05a' })).toEqual({ theme_color: 'theme_color_invalid' })
    expect(draftProblems({ ...draft, support_url: 'javascript:alert(1)' })).toEqual({ support_url: 'support_url_invalid' })
  })

  it('patches only what changed, trimmed', () => {
    expect(draftPatch({ ...draft, product_name: ' Acme ' }, STOCK)).toEqual({ product_name: 'Acme' })
    expect(draftPatch(draft, STOCK)).toEqual({})
  })

  it('reads the refused field from the gateway body', () => {
    expect(refusedField('{"error":"x","field":"support_url"}')).toBe('support_url')
    expect(refusedField('{"error":"x","field":"logo"}')).toBeNull()
    expect(refusedField('not json')).toBeNull()
  })

  it('checks size and type before an upload', () => {
    expect(assetProblem({ size: 1024 * 1024 + 1, type: 'image/png' })).toBe('asset_too_large')
    expect(assetProblem({ size: 10, type: 'image/svg+xml' })).toBe('asset_wrong_type')
    expect(assetProblem({ size: 10, type: '' })).toBeNull()
    expect(assetProblem({ size: 10, type: 'image/x-icon' })).toBeNull()
  })
})
