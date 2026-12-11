import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import type { RunnersOverview } from '../../api/client'

import { RunnerPoolsCard } from './RunnerPoolsCard'

const overview: RunnersOverview = {
  enabled: true,
  person: 'p_me',
  pools: [{
    id: 'fast', name: 'Fast', description: '', max_per_person: 1, members: [], capacity: 3, load: 2,
    runners: [
      { profile: 'a', capacity: 2, weight: 1, provider: 'coder', available: true, load: 2 },
      { profile: 'b', capacity: 1, weight: 1, provider: 'sprites', available: true, load: 0 },
    ],
  }],
  profiles: [{
    id: 'team', name: 'Team', description: '', owner: '', when_full: 'fail', wait_secs: 0,
    rules: [{ pool: 'fast', strategy: 'least_loaded', spill_at: 100 }],
  }],
  default_profile: '',
  environments: [{ id: 'a', provider: 'coder' }, { id: 'b', provider: 'sprites' }],
  leases: [{ session_key: 'dashboard:x', pool: 'fast', runner: 'a', person: 'p_alice', profile: 'team', holders: 1, acquired_at: 1, host: 'h' }],
}
let qc: QueryClient
let savedPools: unknown

function renderCard(data: RunnersOverview) {
  server.use(
    http.get('*/api/runners', () => HttpResponse.json(data)),
    http.put('*/api/runners/pools', async ({ request }) => {
      savedPools = await request.json()
      return HttpResponse.json(data)
    }),
    http.post('*/api/runners/plan', () => HttpResponse.json({
      placed: true, pool: 'fast', runner: 'b', rule: 0,
      steps: [{ rule: 0, pool: 'fast', outcome: 'placed', runner: 'b', load: 2, capacity: 3 }],
    })),
  )
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<QueryClientProvider client={qc}><RunnerPoolsCard /></QueryClientProvider>)
}

beforeEach(() => { savedPools = undefined })
afterEach(() => { cleanup(); qc.clear() })

describe('RunnerPoolsCard', () => {
  it('shows each pool with its live load and the active leases', async () => {
    renderCard(overview)
    const pool = await screen.findByTestId('runner-pool')
    expect(within(pool).getAllByTestId('runner-row')).toHaveLength(2)
    expect(within(pool).getByText('2 of 3 in use')).toBeTruthy()
    expect(screen.getByTestId('runner-leases').textContent).toContain('a in fast, for p_alice')
  })

  it('saves the pools without the live fields', async () => {
    renderCard(overview)
    fireEvent.click(await screen.findByText('Save pools'))
    await waitFor(() => expect(savedPools).toBeDefined())
    const body = savedPools as { pools: Array<{ runners: object[] }>; default_profile: string }
    expect(body.pools[0].runners[0]).toEqual({ profile: 'a', capacity: 2, weight: 1 })
    expect(body.default_profile).toBe('')
  })

  it('previews where the next chat would be placed', async () => {
    renderCard(overview)
    fireEvent.click(await screen.findByText('Preview placement'))
    expect((await screen.findByTestId('runner-plan')).textContent).toContain('Rule 1: placed on b in fast')
  })

  it('says the feature is off while Session Environments are off', async () => {
    renderCard({ enabled: false })
    expect(await screen.findByText('Runner pools need Session Environments turned on for this gateway.')).toBeTruthy()
  })
})
