/**
 * Search Everywhere leaves out a page the white label hides
 * (`dashboard.white_label.hidden_surfaces`), and any extra page under it.
 */
import { describe, it, expect, vi } from 'vitest'
import type { NavigateFunction } from 'react-router-dom'

const { surfaces } = vi.hoisted(() => ({
  surfaces: [
    { navId: 'chat', label: 'Sessions', route: '/chat', icon: null },
    { navId: 'schedule', label: 'Schedule', route: '/schedule', icon: null },
    { navId: 'apps', label: 'Explore', route: '/apps', icon: null },
  ],
}))
vi.mock('../../../surfaces/registry', () => ({
  getAdvertisedSurfaces: () => surfaces,
  surfaceLabel: (s: { label: string }) => s.label,
}))

import { createPagesProvider } from './pagesProvider'

const routes = (hidden: string[], query: string) =>
  (createPagesProvider(vi.fn() as unknown as NavigateFunction, () => undefined, () => hidden).search(query) as { subtitle?: string }[])
    .map(r => r.subtitle)

describe('pages provider and the white label', () => {
  it('offers every page while nothing is hidden', () => {
    expect(routes([], 'Schedule')).toContain('/schedule')
  })

  it('leaves a hidden page out, and nothing else', () => {
    expect(routes(['schedule'], 'Schedule')).not.toContain('/schedule')
    expect(routes(['schedule'], 'Sessions')).toContain('/chat')
  })

  it('leaves out an extra page under a hidden one', () => {
    expect(routes(['apps'], 'Library')).not.toContain('/apps/library')
    expect(routes([], 'Library')).toContain('/apps/library')
  })

  it('never hides Sessions', () => {
    expect(routes(['chat'], 'Sessions')).toContain('/chat')
  })
})
