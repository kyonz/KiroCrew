import { afterEach, describe, expect, it } from 'vitest'
import { contrastRatio, relativeLuminance } from '../lib/iconContrast'
import {
  BRAND_ACCENT_META,
  BRAND_ACCENT_MIN_CONTRAST,
  BRAND_ACCENT_STYLE_ID,
  applyBrandAccent,
  applyBrandAccentFromMeta,
  brandAccentCss,
  brandAccentText,
  deriveBrandAccent,
  type BrandAccentMode,
} from './brandAccent'

const BG: Record<BrandAccentMode, string> = { dark: '#12141a', light: '#fafafa' }

function lum(hex: string): number {
  const n = parseInt(hex.slice(1), 16)
  return relativeLuminance((n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff)
}
const contrast = (a: string, b: string) => contrastRatio(lum(a), lum(b))

const SAMPLES = ['#0055aa', '#000000', '#ffffff', '#ffd400', '#7c3aed', '#00d492', '#123456', '#ff0000', '#808080']

afterEach(() => {
  document.getElementById(BRAND_ACCENT_STYLE_ID)?.remove()
  document.head.querySelectorAll(`meta[name="${BRAND_ACCENT_META}"]`).forEach(m => m.remove())
  delete document.documentElement.dataset.mode
  delete document.documentElement.dataset.theme
  document.documentElement.removeAttribute('style')
})

describe('deriveBrandAccent', () => {
  it.each(SAMPLES.flatMap(c => (['dark', 'light'] as const).map(m => [c, m] as const)))(
    '%s in %s mode reaches 3:1 on the mode background',
    (color, mode) => {
      const fam = deriveBrandAccent(color, mode)!
      expect(contrast(fam['--accent'], BG[mode])).toBeGreaterThanOrEqual(BRAND_ACCENT_MIN_CONTRAST)
      expect(fam['--ring']).toBe(fam['--accent'])
    },
  )

  it('keeps a colour that already reaches the floor exactly', () => {
    expect(deriveBrandAccent('#0055AA', 'light')!['--accent']).toBe('#0055aa')
  })

  it('lightens for dark mode and darkens for light mode', () => {
    const dark = deriveBrandAccent('#0055aa', 'dark')!['--accent']
    const light = deriveBrandAccent('#ffd400', 'light')!['--accent']
    expect(lum(dark)).toBeGreaterThan(lum('#0055aa'))
    expect(lum(light)).toBeLessThan(lum('#ffd400'))
  })

  it.each(SAMPLES)('picks the foreground that contrasts more with %s', color => {
    for (const mode of ['dark', 'light'] as const) {
      const fam = deriveBrandAccent(color, mode)!
      const other = fam['--accent-fg'] === '#000000' ? '#ffffff' : '#000000'
      expect(['#000000', '#ffffff']).toContain(fam['--accent-fg'])
      expect(contrast(fam['--accent'], fam['--accent-fg'])).toBeGreaterThanOrEqual(contrast(fam['--accent'], other))
    }
  })

  it('uses the stock palettes’ alphas for subtle and glow, and concrete values only', () => {
    const dark = deriveBrandAccent('#0055aa', 'dark')!
    const light = deriveBrandAccent('#0055aa', 'light')!
    expect(dark['--accent-subtle']).toBe('rgba(0,85,170,0.2)')
    expect(dark['--accent-glow']).toBe('rgba(0,85,170,0.35)')
    expect(light['--accent-subtle']).toBe('rgba(0,85,170,0.12)')
    expect(light['--accent-glow']).toBe('rgba(0,85,170,0.18)')
    expect(dark['--accent-hover']).toMatch(/^#[0-9a-f]{6}$/)
    expect(dark['--accent-hover']).not.toBe(dark['--accent'])
    expect(brandAccentCss('#0055aa')).not.toContain('color-mix')
  })

  it('is deterministic', () => {
    expect(brandAccentCss('#7c3aed')).toBe(brandAccentCss('#7c3aed'))
  })

  it.each(['', 'red', '#12345', '#1234567', '#gggggg', 'url(x)', null, 7])('derives nothing from %j', bad => {
    expect(deriveBrandAccent(bad, 'dark')).toBeNull()
    expect(brandAccentCss(bad)).toBeNull()
  })
})

describe('applyBrandAccent', () => {
  const accent = () => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()

  it('adds one style element, updates it in place, and removes it when unset', () => {
    expect(applyBrandAccent('#0055aa')).toBe(true)
    const el = document.getElementById(BRAND_ACCENT_STYLE_ID)
    expect(el?.tagName).toBe('STYLE')
    expect(applyBrandAccent('#7c3aed')).toBe(true)
    expect(document.querySelectorAll(`#${BRAND_ACCENT_STYLE_ID}`)).toHaveLength(1)
    expect(document.getElementById(BRAND_ACCENT_STYLE_ID)).toBe(el)
    expect(el?.textContent).toContain(deriveBrandAccent('#7c3aed', 'dark')!['--accent'])
    expect(applyBrandAccent('')).toBe(false)
    expect(document.getElementById(BRAND_ACCENT_STYLE_ID)).toBeNull()
    applyBrandAccent('#0055aa')
    expect(applyBrandAccent('not a colour')).toBe(false)
    expect(document.getElementById(BRAND_ACCENT_STYLE_ID)).toBeNull()
  })

  it('paints each mode its own accent and outranks a theme palette', () => {
    const palette = document.createElement('style')
    palette.textContent = ':root,[data-theme="dark"]{--accent:#00d492}[data-theme="light"]{--accent:#047558}'
    document.head.appendChild(palette)
    try {
      applyBrandAccent('#0055aa')
      document.documentElement.dataset.theme = 'dark'
      // Before the theme has set a mode, the dark rule holds, as the stock shell does.
      expect(accent()).toBe(deriveBrandAccent('#0055aa', 'dark')!['--accent'])
      document.documentElement.dataset.mode = 'dark'
      expect(accent()).toBe(deriveBrandAccent('#0055aa', 'dark')!['--accent'])
      document.documentElement.dataset.theme = 'light'
      document.documentElement.dataset.mode = 'light'
      expect(accent()).toBe(deriveBrandAccent('#0055aa', 'light')!['--accent'])
    } finally {
      palette.remove()
    }
  })

  it('steps aside while the High Contrast theme is painted', () => {
    const palette = document.createElement('style')
    palette.textContent = '[data-theme="highcontrast-dark"]{--accent:#ffff00}'
    document.head.appendChild(palette)
    try {
      applyBrandAccent('#0055aa')
      document.documentElement.dataset.theme = 'highcontrast-dark'
      document.documentElement.dataset.mode = 'dark'
      expect(accent()).toBe('#ffff00')
      expect(brandAccentCss('#0055aa')).toContain(':not([data-theme^="highcontrast-"])')
    } finally {
      palette.remove()
    }
  })

  it('loses to an embedding host’s inline token on <html>', () => {
    applyBrandAccent('#0055aa')
    document.documentElement.dataset.mode = 'dark'
    document.documentElement.style.setProperty('--accent', '#ff00ff')
    expect(accent()).toBe('#ff00ff')
  })
})

describe('applyBrandAccentFromMeta', () => {
  function meta(content: string) {
    const m = document.createElement('meta')
    m.name = BRAND_ACCENT_META
    m.content = content
    document.head.appendChild(m)
  }

  it('paints the served shell’s colour', () => {
    meta('#0055aa')
    expect(applyBrandAccentFromMeta()).toBe(true)
    expect(document.getElementById(BRAND_ACCENT_STYLE_ID)).not.toBeNull()
  })

  it('does nothing without a meta or with a malformed one', () => {
    expect(applyBrandAccentFromMeta()).toBe(false)
    meta('red;}html{filter:invert(1)')
    expect(applyBrandAccentFromMeta()).toBe(false)
    expect(document.getElementById(BRAND_ACCENT_STYLE_ID)).toBeNull()
  })
})

describe('brandAccentCss nav tokens', () => {
  it('paints the active nav row and accent text from the brand colour, readable in each mode', () => {
    const css = brandAccentCss('#0F766E')!
    const [dark, light] = css.split('\n')
    expect(dark).toContain('--nav-active-bg:rgba(15,118,110,0.22)')
    expect(light).toContain('--nav-active-bg:rgba(15,118,110,0.14)')
    expect(dark).toMatch(/--accent-text:#[0-9a-f]{6}/)
    expect(dark).not.toContain('color-mix')
  })

  it('lightens accent text for dark mode and keeps a dark brand for light mode', () => {
    expect(brandAccentText('#0f766e', 'light')).toBe('#0f766e')
    const dark = brandAccentText('#0f766e', 'dark')
    expect(dark).not.toBe('#0f766e')
    expect(Number.parseInt(dark.slice(1, 3), 16)).toBeGreaterThan(0x0f)
  })
})
