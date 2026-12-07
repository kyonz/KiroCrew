import { describe, expect, it } from 'vitest'
import { hiddenSurfaceForPath, isSurfaceHidden, readWhiteLabel, STOCK_WHITE_LABEL } from './whiteLabel'

describe('readWhiteLabel', () => {
  it('reads an absent or malformed answer as the stock white label', () => {
    expect(readWhiteLabel(undefined)).toBe(STOCK_WHITE_LABEL)
    expect(readWhiteLabel('nope')).toBe(STOCK_WHITE_LABEL)
    expect(readWhiteLabel({})).toEqual(STOCK_WHITE_LABEL)
  })

  it('reads every field the gateway sends', () => {
    expect(readWhiteLabel({
      active: true,
      product_name: '  Acme Agent ',
      short_name: 'Acme',
      logo_url: '/api/white-label/assets/logo?v=abc123',
      favicon_url: '/api/white-label/assets/favicon?v=def456',
      theme_color: '#0055aa',
      brand_accent: false,
      lock_theme: true,
      hidden_surfaces: ['schedule', 'artifacts'],
      support_url: 'https://help.example.test/crew',
      show_powered_by: false,
    })).toEqual({
      active: true,
      productName: 'Acme Agent',
      shortName: 'Acme',
      logoUrl: '/api/white-label/assets/logo?v=abc123',
      faviconUrl: '/api/white-label/assets/favicon?v=def456',
      themeColor: '#0055aa',
      brandAccent: false,
      lockTheme: true,
      hiddenSurfaces: ['schedule', 'artifacts'],
      supportUrl: 'https://help.example.test/crew',
      showPoweredBy: false,
      mascot: true,
    })
  })

  it('drops a support link that is not https, so no link can run script', () => {
    for (const url of ['javascript:alert(1)', 'http://help.example.test', 'help.example.test', '']) {
      expect(readWhiteLabel({ support_url: url }).supportUrl).toBe('')
    }
  })

  it('drops an asset URL on another origin', () => {
    for (const url of ['https://cdn.example.test/logo.png', '//cdn.example.test/logo.png', 'data:image/png;base64,AA']) {
      expect(readWhiteLabel({ logo_url: url, favicon_url: url })).toMatchObject({ logoUrl: '', faviconUrl: '' })
    }
  })

  it('drops a theme colour that is not six-digit hex', () => {
    for (const color of ['red', '#05a', 'url(x)', '#0055aa;']) {
      expect(readWhiteLabel({ theme_color: color }).themeColor).toBe('')
    }
  })

  it('keeps only nav ids of the shape the gateway allows', () => {
    expect(readWhiteLabel({ hidden_surfaces: ['schedule', 'Bad Id', 7, '../x', 'apps'] }).hiddenSurfaces)
      .toEqual(['schedule', 'apps'])
  })

  it('paints the brand accent unless the answer turns it off explicitly', () => {
    expect(readWhiteLabel({}).brandAccent).toBe(true)
    expect(readWhiteLabel({ brand_accent: 'no' }).brandAccent).toBe(true)
    expect(readWhiteLabel({ brand_accent: false }).brandAccent).toBe(false)
  })

  it('credits the upstream unless the answer turns it off explicitly', () => {
    expect(readWhiteLabel({ show_powered_by: 'no' }).showPoweredBy).toBe(true)
    expect(readWhiteLabel({ show_powered_by: false }).showPoweredBy).toBe(false)
  })

  it('keeps the ghost mascot unless the answer turns it off explicitly', () => {
    expect(readWhiteLabel({}).mascot).toBe(true)
    expect(readWhiteLabel({ mascot: 'no' }).mascot).toBe(true)
    expect(readWhiteLabel({ mascot: false }).mascot).toBe(false)
  })
})

describe('hidden surfaces', () => {
  const surfaces = [
    { navId: 'chat', route: '/chat' },
    { navId: 'projects', route: '/projects' },
    { navId: 'settings', route: '/settings' },
    { navId: 'apps', route: '/apps' },
  ]

  it('never hides Sessions or Settings', () => {
    expect(isSurfaceHidden('chat', ['chat'])).toBe(false)
    expect(isSurfaceHidden('settings', ['settings'])).toBe(false)
    expect(isSurfaceHidden('projects', ['projects'])).toBe(true)
  })

  it('matches the route and the paths under it, not a longer sibling', () => {
    expect(hiddenSurfaceForPath('/projects', ['projects'], surfaces)).toBe('projects')
    expect(hiddenSurfaceForPath('/projects/abc/tasks', ['projects'], surfaces)).toBe('projects')
    expect(hiddenSurfaceForPath('/projectsX', ['projects'], surfaces)).toBeNull()
    expect(hiddenSurfaceForPath('/apps/library', ['apps'], surfaces)).toBe('apps')
  })

  it('leaves a non-hideable surface reachable even when listed', () => {
    expect(hiddenSurfaceForPath('/settings/branding', ['settings'], surfaces)).toBeNull()
    expect(hiddenSurfaceForPath('/chat', ['chat'], surfaces)).toBeNull()
  })

  it('hides nothing with an empty list', () => {
    expect(hiddenSurfaceForPath('/projects', [], surfaces)).toBeNull()
  })
})
