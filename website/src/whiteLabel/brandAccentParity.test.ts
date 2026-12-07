// The Private Shared Crews portal's web components derive a brand colour's
// accent family from their own copy of brandAccentCore.js
// (src/kiro_crew/private_crews/portal/static/brand-accent.js), which runs there
// unbuilt. This pins that copy to the dashboard's derivation: the same family,
// value for value, for every colour below and in both modes.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import { contrastRatio, relativeLuminance } from '../lib/iconContrast'
import { deriveBrandAccent, rgbContrast } from './brandAccent'
import * as portalCopy from '../../../src/kiro_crew/private_crews/portal/static/brand-accent.js'
import { brandAccentCss as portalBrandCss } from '../../../src/kiro_crew/private_crews/portal/static/brand.js'

type Core = typeof import('./brandAccentCore')

const PORTAL_COPY = path.resolve(__dirname, '../../../src/kiro_crew/private_crews/portal/static/brand-accent.js')
const CORE = path.resolve(__dirname, 'brandAccentCore.js')

const portal = portalCopy as Core

/** A spread of colours: greys, primaries, the stock purple, and a coarse RGB grid. */
const COLOURS = [
  '#000000', '#ffffff', '#808080', '#12141a', '#fafafa', '#8e48ff', '#7c3aed',
  '#ff0000', '#00ff00', '#0000ff', '#ffd400', '#00d492', '#0055aa', '#123456', '#1a7f37', '#f5f5a0',
  ...Array.from({ length: 6 * 6 * 6 }, (_, i) => {
    const step = (n: number) => (n * 51).toString(16).padStart(2, '0')
    return `#${step(Math.floor(i / 36))}${step(Math.floor(i / 6) % 6)}${step(i % 6)}`
  }),
]

describe('the portal copy of the brand accent core', () => {
  it('is the dashboard core byte for byte', () => {
    expect(readFileSync(PORTAL_COPY, 'utf8')).toBe(readFileSync(CORE, 'utf8'))
  })

  it.each(['dark', 'light'] as const)('derives the dashboard family for every colour in %s mode', (mode) => {
    for (const colour of COLOURS) {
      expect(portal.deriveBrandAccent(colour, mode), colour).toEqual(deriveBrandAccent(colour, mode))
    }
  })

  it('refuses the same values the dashboard refuses', () => {
    for (const value of ['red', '#abc', '#12345g', '', null, 42, ' #0055AA ']) {
      expect(portal.deriveBrandAccent(value, 'dark')).toEqual(deriveBrandAccent(value, 'dark'))
    }
  })

  it('measures contrast as lib/iconContrast does', () => {
    for (const colour of COLOURS) {
      const n = parseInt(colour.slice(1), 16)
      const rgb = [(n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff] as const
      const expected = contrastRatio(relativeLuminance(...rgb), relativeLuminance(0x12, 0x14, 0x1a))
      expect(rgbContrast(rgb, [0x12, 0x14, 0x1a])).toBeCloseTo(expected, 12)
    }
  })

  it('reaches the portal elements as the family it derives, per mode', () => {
    const css: string = portalBrandCss('#1a7f37')
    const [light, dark] = css.split('@media (prefers-color-scheme: dark)')
    for (const [half, mode] of [[light, 'light'], [dark, 'dark']] as const) {
      for (const [name, value] of Object.entries(deriveBrandAccent('#1a7f37', mode)!)) {
        expect(half).toContain(`--_brand-${name.slice(2)}: ${value};`)
      }
    }
    expect(portalBrandCss('red')).toBe('')
  })
})
