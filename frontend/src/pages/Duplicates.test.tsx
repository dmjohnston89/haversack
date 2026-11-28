import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Duplicates from './Duplicates'

const summary = {
  groups: 2,
  files: 5,
  extra_copies: 3,
  wasted_bytes: 3221225472,
  by_root_combo: [],
  leftover_only_extra_copies: 1,
  unhashed_candidates: 4,
}

const group = {
  file_id: 1,
  hash: 'ab12',
  size: 1048576,
  ext: 'stl',
  kind: 'mesh',
  wasted_bytes: 1048576,
  locations: [
    { location_id: 10, root: 'nas', rel_path: 'Dragons/ancient_dragon.stl', is_leftover: false, is_primary: true, priority: 50 },
    { location_id: 11, root: 'downloads', rel_path: '_cleanup/ancient_dragon (1).stl', is_leftover: true, is_primary: false, priority: 30 },
  ],
}

const routes: Record<string, unknown> = {
  '/api/dupes/summary': summary,
  '/api/dupes/groups': { total: 1, items: [group] },
  '/api/dupes/folder-pairs': [],
  '/api/roots': [],
}

function mockFetch(overrides: Record<string, unknown> = {}) {
  const table = { ...routes, ...overrides }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string) => {
      const url = new URL(typeof input === 'string' ? input : input.url, 'http://localhost')
      const body = table[url.pathname]
      if (body === undefined) return new Response('not found', { status: 404 })
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }),
  )
}

function renderPage(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Duplicates />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('Duplicates page', () => {
  beforeEach(() => mockFetch())
  afterEach(() => vi.unstubAllGlobals())

  it('shows wasted space, the primary file row, and locations with badges on expand', async () => {
    renderPage()

    expect(await screen.findByText('3.0 GB')).toBeInTheDocument()
    const row = await screen.findByRole('row', { name: /ancient_dragon\.stl/ })

    expect(screen.queryByText('downloads:_cleanup/ancient_dragon (1).stl')).not.toBeInTheDocument()
    await userEvent.click(row)

    expect(await screen.findByText('nas:Dragons/ancient_dragon.stl')).toBeInTheDocument()
    expect(screen.getByText('downloads:_cleanup/ancient_dragon (1).stl')).toBeInTheDocument()
    expect(screen.getAllByText('Leftover')).toHaveLength(1)
    expect(screen.getAllByText('Primary')).toHaveLength(1)
  })

  it('shows the empty state when there are no duplicates', async () => {
    mockFetch({ '/api/dupes/groups': { total: 0, items: [] } })
    renderPage()
    expect(await screen.findByText('No duplicates found yet — run a scan from Sources.')).toBeInTheDocument()
  })

  it('maps the folder pair select to pair_a/pair_b and offers the CSV link', async () => {
    mockFetch({ '/api/dupes/folder-pairs': [{ a: 'nas:Dragons', b: 'downloads:Dragons', groups: 3, wasted_bytes: 2048 }] })
    renderPage()
    const select = await screen.findByLabelText('Folder pair')
    await waitFor(() => expect(within(select).getAllByRole('option').length).toBe(2))
    await userEvent.selectOptions(select, 'nas:Dragons|downloads:Dragons')
    await waitFor(() => {
      const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => (c[0] as Request).url)
      expect(calls.some((u) => u.includes('pair_a=nas%3ADragons') && u.includes('pair_b=downloads%3ADragons'))).toBe(true)
    })
    expect(screen.getByRole('link', { name: 'Download CSV' })).toHaveAttribute('href', '/api/dupes/export.csv')
  })

  it('falls back to sorting by wasted space for an unknown ?sort value', async () => {
    renderPage('/?sort=bogus')
    await screen.findByRole('row', { name: /ancient_dragon\.stl/ })
    const calls = (fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) => (c[0] as Request).url)
    const groupCalls = calls.filter((u) => u.includes('/api/dupes/groups'))
    expect(groupCalls.length).toBeGreaterThan(0)
    expect(groupCalls.every((u) => u.includes('sort=wasted') && !u.includes('bogus'))).toBe(true)
  })
})
