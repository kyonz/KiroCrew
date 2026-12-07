import { describe, expect, it } from 'vitest'
import { ROUTES, legacyHashRoute, openCrewPath, settingsPath } from './routes'

describe('portal routes', () => {
  it('builds the open and settings addresses with their parts encoded', () => {
    expect(openCrewPath('c 1')).toBe('/crews/c%201/open')
    expect(openCrewPath('c1', '/chat?x=1')).toBe('/crews/c1/open?path=%2Fchat%3Fx%3D1')
    expect(settingsPath()).toBe(ROUTES.settings)
    expect(settingsPath('sign_in')).toBe('/admin/settings/sign_in')
  })

  it.each([
    ['#/crews', ROUTES.crews],
    ['#/', ROUTES.crews],
    ['#/tokens', ROUTES.keys],
    ['#/admin/members/', ROUTES.members],
    ['#/admin/runners', ROUTES.runners],
    ['#/admin/audit', ROUTES.audit],
    ['#/admin/settings', ROUTES.settings],
    ['#/admin/settings/branding', '/admin/settings/branding'],
    ['#/set-password?token=abc', '/set-password?token=abc'],
    ['#/open/c1?path=%2Fchat', '/crews/c1/open?path=%2Fchat'],
  ])('moves the legacy address %s onto %s', (hash, path) => {
    expect(legacyHashRoute(hash)).toBe(path)
  })

  it.each(['', '#', '#section', '#/unknown'])('leaves %j alone', hash => {
    expect(legacyHashRoute(hash)).toBeNull()
  })
})
