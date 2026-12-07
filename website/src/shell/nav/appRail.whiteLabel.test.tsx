/**
 * The white label's hidden surfaces (`dashboard.white_label.hidden_surfaces`)
 * leave the rail through its one derivation (`useAppRailOrder`), which feeds
 * the desktop rail, the phone rail and the Apps group alike; a direct visit to
 * one redirects home (`useHiddenSurfaceRoute`).
 */
import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { cleanup, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Navigate, Route, Routes } from 'react-router-dom'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { BrandingProvider } from '../../hooks/useBranding'
import { useAppRailOrder } from './appRail'
import { useHiddenSurfaceRoute } from '../../whiteLabel/useHiddenSurfaceRoute'

const ids = (rows: { id: string }[]) => rows.map(r => r.id)
let hidden: string[]
let qc: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={qc}><BrandingProvider>{children}</BrandingProvider></QueryClientProvider>
}

beforeEach(() => {
  localStorage.clear()
  hidden = []
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  server.use(http.get('*/api/dashboard/branding', () => HttpResponse.json({
    bot_name: '', avatar: '/logo.png', white_label: { active: false, hidden_surfaces: hidden },
  })))
})
afterEach(() => { cleanup(); qc.clear() })

describe('hidden surfaces on the rail', () => {
  it('drops a hidden surface from every rail list', async () => {
    hidden = ['schedule', 'projects', 'capabilities']
    const { result } = renderHook(() => useAppRailOrder([], undefined), { wrapper })
    await waitFor(() => expect(ids(result.current.advertisedNavItems)).not.toContain('schedule'))
    expect(ids(result.current.advertisedNavItems)).not.toContain('capabilities')
    expect(ids(result.current.sortedAppGroup)).not.toContain('projects')
  })

  it('keeps Sessions and Settings whatever the list says', async () => {
    hidden = ['chat', 'settings', 'schedule']
    const { result } = renderHook(() => useAppRailOrder([], undefined), { wrapper })
    await waitFor(() => expect(ids(result.current.advertisedNavItems)).not.toContain('schedule'))
    expect(ids(result.current.advertisedNavItems)).toEqual(expect.arrayContaining(['chat', 'settings']))
  })

  it('shows everything on a stock dashboard', async () => {
    const { result } = renderHook(() => useAppRailOrder([], undefined), { wrapper })
    await waitFor(() => expect(qc.getQueryData(['branding'])).toBeTruthy())
    expect(ids(result.current.advertisedNavItems)).toEqual(expect.arrayContaining(['schedule', 'capabilities']))
  })
})

/** The shell's redirect, as `MainRoutes` in App.tsx applies it. */
function Routed() {
  if (useHiddenSurfaceRoute()) return <Navigate to="/" replace />
  return (
    <Routes>
      <Route path="/" element={<div>home</div>} />
      <Route path="/schedule" element={<div>schedule page</div>} />
      <Route path="/projects/*" element={<div>projects page</div>} />
    </Routes>
  )
}

describe('a direct visit to a hidden surface', () => {
  it('opens home instead, for the route and anything under it', async () => {
    hidden = ['projects']
    render(<MemoryRouter initialEntries={['/projects/abc']}><Routed /></MemoryRouter>, { wrapper })
    expect(await screen.findByText('home')).toBeTruthy()
  })

  it('leaves a visible surface alone', async () => {
    hidden = ['projects']
    render(<MemoryRouter initialEntries={['/schedule']}><Routed /></MemoryRouter>, { wrapper })
    await waitFor(() => expect(qc.getQueryData(['branding'])).toBeTruthy())
    expect(screen.getByText('schedule page')).toBeTruthy()
  })
})
