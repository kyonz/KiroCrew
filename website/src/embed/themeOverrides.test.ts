import { afterEach, describe, expect, it } from 'vitest'
import { checkThemeTokens, EmbedThemeOverrides, isAllowedTokenValue } from './themeOverrides'

describe('checkThemeTokens', () => {
  it('accepts allowlisted variables with plain values', () => {
    expect(checkThemeTokens({ '--bg': '#101820', '--accent': 'rgb(10, 20, 30)' })).toEqual({
      accepted: { '--bg': '#101820', '--accent': 'rgb(10, 20, 30)' },
      rejected: [],
    })
  })

  it('refuses the whole request when one token is bad', () => {
    expect(checkThemeTokens({ '--bg': '#000', '--font-body': 'serif' })).toEqual({ accepted: {}, rejected: ['--font-body'] })
    expect(checkThemeTokens({ '--bg': '#000', '--text': 'red; color: blue' })).toEqual({ accepted: {}, rejected: ['--text'] })
  })

  it.each([null, 'x', ['--bg'], 7])('refuses a non-object %s', tokens => {
    expect(checkThemeTokens(tokens).rejected).toEqual(['*'])
  })

  it.each([
    'url(https://evil.example/x.png)', 'URL( x )', 'red;', 'a{b}', '<style>', 'a\\62', 'expression(alert(1))',
    'x'.repeat(65), '', '   ', '"quoted"',
  ])('refuses the value %s', value => {
    expect(isAllowedTokenValue(value)).toBe(false)
  })
})

describe('EmbedThemeOverrides', () => {
  const root = document.documentElement
  let overrides: EmbedThemeOverrides | null = null
  afterEach(() => {
    overrides?.clear()
    overrides = null
  })

  it('paints tokens inline, replaces them and removes them all on clear', () => {
    overrides = new EmbedThemeOverrides(root)
    overrides.setTokens({ '--bg': '#111111', '--text': '#eeeeee' })
    expect(root.style.getPropertyValue('--bg')).toBe('#111111')
    overrides.setTokens({ '--text': '#dddddd' })
    expect(root.style.getPropertyValue('--bg')).toBe('')
    expect(root.style.getPropertyValue('--text')).toBe('#dddddd')
    overrides.clear()
    expect(root.style.getPropertyValue('--text')).toBe('')
    expect(overrides.appliedTokens()).toEqual([])
  })

  it('leaves inline properties it did not set alone', () => {
    root.style.setProperty('--mc-win-caption-reserve', '120px')
    overrides = new EmbedThemeOverrides(root)
    overrides.setTokens({ '--bg': '#111111' })
    overrides.clear()
    expect(root.style.getPropertyValue('--mc-win-caption-reserve')).toBe('120px')
    root.style.removeProperty('--mc-win-caption-reserve')
  })
})
