import { afterEach, describe, expect, it } from 'vitest'
import { brandingFromInfo, safeLogoUrl } from './branding'
import type { ServerInfo } from './types'

const INFO: ServerInfo = {
  api_version: 1,
  product_name: 'Acme Crews',
  accent_color: '#1a7f37',
  logo_url: 'https://cdn.example.com/logo.png',
  short_name: 'Acme',
  lock_theme: false,
  hidden_surfaces: [],
  support_url: 'https://help.example.com',
  show_powered_by: true,
  mascot: false,
  public_url: 'https://crews.example.com',
  providers: [],
  dev_login: false,
  local_login: true,
  setup_required: false,
  hosted_ui: true,
}

describe('portal branding', () => {
  it.each([
    ['/logo.png', '/logo.png'],
    ['https://cdn.example.com/a.png', 'https://cdn.example.com/a.png'],
    ['//evil.example.com/a.png', ''],
    ['http://cdn.example.com/a.png', ''],
    ['javascript:alert(1)', ''],
    ['', ''],
    [null, ''],
  ])('accepts %j as a logo only when same-origin or https', (value, expected) => {
    expect(safeLogoUrl(value)).toBe(expected)
  })

  it('maps the server info onto the dashboard white label, mascot included', () => {
    const branding = brandingFromInfo(INFO, 'Kiro Crew')
    expect(branding.botName).toBe('Acme Crews')
    expect(branding.avatar).toBe('https://cdn.example.com/logo.png')
    expect(branding.whiteLabel?.mascot).toBe(false)
    expect(branding.whiteLabel?.supportUrl).toBe('https://help.example.com')
    expect(brandingFromInfo({ ...INFO, mascot: true }, 'Kiro Crew').whiteLabel?.mascot).toBe(true)
    expect(brandingFromInfo({ ...INFO, logo_url: null, mascot: true }, 'K').avatar).toBe('/logo.png')
    expect(brandingFromInfo({ ...INFO, logo_url: null, mascot: false }, 'K').avatar).toBe('')
    const before = brandingFromInfo(undefined, 'Kiro Crew')
    expect(before.botName).toBe('Kiro Crew')
    expect(before.whiteLabel?.mascot).toBe(true)
    expect(before.avatar).toBe('/logo.png')
  })

  afterEach(() => { document.head.querySelectorAll('meta[data-test]').forEach(m => m.remove()) })

  it('draws the page metas before the server info answers', () => {
    for (const [name, content] of [['kirocrew-mascot', 'off'], ['kirocrew-logo', 'https://cdn.example.com/l.png']]) {
      const m = document.createElement('meta')
      m.name = name
      m.content = content
      m.dataset.test = '1'
      document.head.appendChild(m)
    }
    const before = brandingFromInfo(undefined, 'Acme')
    expect(before.whiteLabel?.mascot).toBe(false)
    expect(before.avatar).toBe('https://cdn.example.com/l.png')
  })
})
