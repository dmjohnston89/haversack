import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Seed from './Seed'

function cat(id: number, name: string, over: Record<string, unknown> = {}) {
  return {
    id,
    kind: 'category',
    key: name.toLowerCase(),
    name,
    role: 'set',
    parent_id: null,
    status: 'proposed',
    merged_into_id: null,
    applied_id: null,
    folders: [`Sets/${name}`],
    folder_count: 1,
    files: 10,
    spellings: [],
    examples: [],
    source: null,
    keywords: [],
    pick: null,
    ...over,
  }
}

function folder(id: number, key: string, over: Record<string, unknown> = {}) {
  return {
    ...cat(id, key.split('/').pop() as string, { key, role: null, folders: [], folder_count: 0, files: 4, pick: null }),
    kind: 'folder',
    mapped_to: null,
    remap: null,
    ...over,
  }
}

function creator(id: number, name: string, over: Record<string, unknown> = {}) {
  return {
    id,
    kind: 'creator',
    key: name.toLowerCase(),
    name,
    role: null,
    parent_id: null,
    status: 'proposed',
    merged_into_id: null,
    applied_id: null,
    folders: [],
    folder_count: 3,
    files: 12,
    spellings: [name],
    examples: [`${name} - 2021-03 - March`],
    source: 'folder',
    keywords: [],
    pick: null,
    ...over,
  }
}

const PROPOSALS = [
  cat(1, 'Monsters', { files: 100 }),
  cat(2, 'Aberrations', { parent_id: 1, role: 'group', files: 40 }),
  cat(3, 'Nothic', { parent_id: 2, role: 'creature', files: 8 }),
  cat(4, 'Behir', { parent_id: 1, role: 'creature', files: 6, status: 'confirmed', keywords: ['behir', 'wyrm'], folder_count: 1 }),
  folder(20, 'Monsters/Behir', { parent_id: 4, mapped_to: 4, pick: 'monsters/behir' }),
  folder(21, 'Misc/Odd Thing', { files: 3 }),
  cat(5, 'Minis'),
  cat(6, 'Old Thing', { status: 'dropped' }),
  cat(7, 'Behemoth', { parent_id: 1, role: 'creature', status: 'merged', merged_into_id: 4 }),
  folder(22, 'Old/Stuff', { parent_id: 6, remap: 'Old Thing', files: 2 }),
  folder(23, 'Monsters/Behemoth', { parent_id: 7, mapped_to: 4 }),
  creator(10, 'Creator A'),
  creator(11, 'Line B', { status: 'confirmed', source: 'existing' }),
  creator(12, 'Creator Z', { status: 'merged', merged_into_id: 10 }),
]

interface Call {
  method: string
  path: string
  body: unknown
}
let calls: Call[] = []

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mockApi() {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string) => {
      const req = typeof input === 'string' ? new Request(new URL(input, 'http://localhost')) : input
      const url = new URL(req.url, 'http://localhost')
      const text = req.method === 'GET' ? '' : await req.clone().text()
      calls.push({ method: req.method, path: url.pathname, body: text ? JSON.parse(text) : null })
      const p = url.pathname
      if (p === '/api/seed/proposals') {
        const kind = url.searchParams.get('kind')
        return json(PROPOSALS.filter((r) => r.kind === kind))
      }
      if (p.startsWith('/api/seed/proposals/') && req.method === 'PATCH') {
        const id = Number(p.split('/').pop())
        return json({ ...PROPOSALS.find((r) => r.id === id), ...(calls[calls.length - 1].body as object) })
      }
      if (p === '/api/seed/scan') return json({ categories: { new: 2, kept: 5 }, creators: { new: 1, kept: 3 }, folders: { mapped: 5, unsorted: 2 } })
      if (p === '/api/seed/apply')
        return json({
          categories: { created: 4, updated: 2 },
          creators: { created: 3, linked: 1, aliases: 7 },
          withdrawn: { categories: 1, aliases: 0, rules: 0 },
        })
      return new Response('not found', { status: 404 })
    }),
  )
}

function wrap() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Seed />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const patches = () => calls.filter((c) => c.method === 'PATCH')
const edit = async (row: HTMLElement, name: string) => userEvent.click(within(row).getByRole('button', { name: `Edit ${name}` }))

describe('Seed page', () => {
  beforeEach(mockApi)
  afterEach(() => vi.unstubAllGlobals())

  it('shows where a nested category sits and collapses a branch', async () => {
    wrap()
    const nothic = await screen.findByTestId('cat-Nothic')
    expect(within(nothic).queryByText('in Monsters › Aberrations')).toBeNull()
    await edit(nothic, 'Nothic')
    expect(within(nothic).getByText('in Monsters › Aberrations')).toBeInTheDocument()
    expect(within(screen.getByTestId('cat-Monsters')).getByText('2 inside')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Collapse Monsters' }))
    expect(screen.queryByTestId('cat-Aberrations')).toBeNull()
    expect(screen.queryByTestId('cat-Nothic')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Expand Monsters' }))
    expect(screen.getByTestId('cat-Nothic')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Collapse all' }))
    expect(screen.queryByTestId('cat-Behir')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Expand all' }))
    expect(screen.getByTestId('cat-Nothic')).toBeInTheDocument()
  })

  it('renders the category tree indented by depth and the creator rows', async () => {
    wrap()
    const depth = async (name: string) => (await screen.findByTestId(`cat-${name}`)).getAttribute('data-depth')
    expect(await depth('Monsters')).toBe('0')
    expect(await depth('Aberrations')).toBe('1')
    expect(await depth('Nothic')).toBe('2')
    expect(await depth('Behir')).toBe('1')
    expect(await depth('Minis')).toBe('0')
    expect(within(screen.getByTestId('cat-Aberrations')).getByText('group')).toBeInTheDocument()
    expect(within(screen.getByTestId('cat-Nothic')).getByText('8 files')).toBeInTheDocument()
    const a = await screen.findByTestId('creator-Creator A')
    expect(within(a).getByText('3 folders · 12 files')).toBeInTheDocument()
    expect(within(a).getByText(/Creator A - 2021-03 - March/)).toBeInTheDocument()
    expect(within(screen.getByTestId('creator-Line B')).getByText('existing')).toBeInTheDocument()
    expect(screen.getByText('Categories (4 proposed · 1 confirmed)')).toBeInTheDocument()
    expect(screen.getByText('Creators (1 proposed · 1 confirmed)')).toBeInTheDocument()
  })

  it('confirms a row, and unticks back to proposed', async () => {
    wrap()
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Confirm Nothic' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/3', body: { status: 'confirmed' } })
    await userEvent.click(screen.getByRole('checkbox', { name: 'Confirm Behir' }))
    await waitFor(() => expect(patches()).toHaveLength(2))
    expect(patches()[1]).toMatchObject({ path: '/api/seed/proposals/4', body: { status: 'proposed' } })
  })

  it('renames inline', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Nothic')
    await edit(row, 'Nothic')
    await userEvent.click(within(row).getByRole('button', { name: 'Rename' }))
    const input = within(row).getByRole('textbox', { name: 'New name' })
    await userEvent.clear(input)
    await userEvent.type(input, 'Nothic Mage{Enter}')
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/3', body: { name: 'Nothic Mage' } })
  })

  it('merges into another entry of the same kind', async () => {
    wrap()
    const row = await screen.findByTestId('creator-Creator A')
    const select = within(row).getByRole('combobox', { name: 'Merge Creator A into' })
    expect(within(select).queryByRole('option', { name: 'Creator A' })).toBeNull()
    await userEvent.selectOptions(select, 'Line B')
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/10', body: { merged_into_id: 11 } })
  })

  it('moves a category, changes its role, and adds an alias', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Behir')
    await edit(row, 'Behir')
    await userEvent.selectOptions(within(row).getByRole('combobox', { name: 'Move Behir under' }), 'Minis')
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0].body).toEqual({ parent_id: 5 })
    await userEvent.click(within(row).getByRole('button', { name: 'Make group' }))
    await waitFor(() => expect(patches()).toHaveLength(2))
    expect(patches()[1].body).toEqual({ role: 'group' })
    const c = screen.getByTestId('creator-Creator A')
    await userEvent.click(within(c).getByRole('button', { name: 'Add alias' }))
    await userEvent.type(within(c).getByRole('textbox', { name: 'New alias' }), 'Creator Ay{Enter}')
    await waitFor(() => expect(patches()).toHaveLength(3))
    expect(patches()[2]).toMatchObject({ path: '/api/seed/proposals/10', body: { add_spelling: 'Creator Ay' } })
  })

  it('drops a row', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Minis')
    await edit(row, 'Minis')
    await userEvent.click(within(row).getByRole('button', { name: 'Drop' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/5', body: { status: 'dropped' } })
  })

  it('applies confirmed entries and shows the counts', async () => {
    wrap()
    await screen.findByTestId('cat-Minis')
    await userEvent.click(screen.getByRole('button', { name: 'Apply confirmed' }))
    const toast = await screen.findByRole('status')
    expect(toast).toHaveTextContent('4 categories created, 2 updated')
    expect(toast).toHaveTextContent('3 creators created, 1 linked, 7 aliases')
    expect(toast).toHaveTextContent('1 withdrawn')
    expect(calls.filter((c) => c.method === 'POST' && c.path === '/api/seed/apply')).toHaveLength(1)
  })

  it('re-scans', async () => {
    wrap()
    await screen.findByTestId('cat-Minis')
    await userEvent.click(screen.getByRole('button', { name: 'Re-scan' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Categories: 2 new, 5 kept')
    expect(calls.some((c) => c.method === 'POST' && c.path === '/api/seed/scan')).toBe(true)
  })

  it('confirms every proposed row shown', async () => {
    wrap()
    await screen.findByTestId('cat-Minis')
    await userEvent.click(screen.getByRole('button', { name: 'Confirm all shown' }))
    await waitFor(() => expect(patches()).toHaveLength(5))
    expect(patches().map((c) => c.path).sort()).toEqual(
      [1, 10, 2, 3, 5].map((i) => `/api/seed/proposals/${i}`).sort(),
    )
    expect(patches().every((c) => (c.body as { status: string }).status === 'confirmed')).toBe(true)
  })

  it('restores a dropped or merged row to proposed', async () => {
    wrap()
    await screen.findByTestId('cat-Minis')
    await userEvent.click(screen.getByRole('checkbox', { name: 'Show dropped' }))
    await userEvent.click(within(screen.getByTestId('cat-Old Thing')).getByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/6', body: { status: 'proposed' } })
    await userEvent.click(within(screen.getByTestId('creator-Creator Z')).getByRole('button', { name: 'Restore' }))
    await waitFor(() => expect(patches()).toHaveLength(2))
    expect(patches()[1]).toMatchObject({ path: '/api/seed/proposals/12', body: { status: 'proposed' } })
  })

  it('hides dropped and merged rows until Show dropped is ticked', async () => {
    wrap()
    await screen.findByTestId('cat-Minis')
    expect(screen.queryByTestId('cat-Old Thing')).toBeNull()
    expect(screen.queryByTestId('creator-Creator Z')).toBeNull()
    await userEvent.click(screen.getByRole('checkbox', { name: 'Show dropped' }))
    expect(screen.getByTestId('cat-Old Thing')).toBeInTheDocument()
    expect(screen.getByTestId('creator-Creator Z')).toBeInTheDocument()
  })

  it('shows keywords and the folder count, and expands the mapped folders', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Behir')
    expect(within(row).queryByText('wyrm')).toBeNull()
    await edit(row, 'Behir')
    expect(within(row).getByText('wyrm')).toBeInTheDocument()
    const toggle = await within(row).findByRole('button', { name: '2 folders' })
    expect(within(row).queryByText('Monsters/Behir')).toBeNull()
    await userEvent.click(toggle)
    expect(within(row).getByText('Monsters/Behir')).toBeInTheDocument()
  })

  it('lists unmapped folders under Unsorted and maps one with a patch', async () => {
    wrap()
    const region = await screen.findByRole('region', { name: 'Unsorted' })
    expect(within(region).getByText('Misc/Odd Thing')).toBeInTheDocument()
    expect(within(region).getByText('3 files')).toBeInTheDocument()
    expect(within(region).queryByText('Monsters/Behir')).toBeNull()
    const odd = within(region).getByTestId('folder-Misc/Odd Thing')
    await userEvent.click(within(odd).getByRole('button', { name: 'Map to…' }))
    await userEvent.click(within(odd).getByRole('checkbox', { name: 'Monsters › Aberrations' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/21', body: { parent_id: 2 } })
  })

  it('re-maps a mapped folder from the expanded list', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Behir')
    await userEvent.click(await within(row).findByRole('button', { name: '2 folders' }))
    const behir = within(row).getByTestId('folder-Monsters/Behir')
    await userEvent.click(within(behir).getByRole('button', { name: 'Map to…' }))
    await userEvent.click(within(behir).getByRole('checkbox', { name: 'Minis' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/20', body: { parent_id: 5 } })
  })

  it('lists folders of a dropped category under Unsorted as needing a re-map', async () => {
    wrap()
    const region = await screen.findByRole('region', { name: 'Unsorted' })
    expect(within(region).getByRole('heading', { name: 'Unsorted (2)' })).toBeInTheDocument()
    const item = within(region).getByTestId('folder-Old/Stuff')
    expect(within(item).getByText('needs re-map (was Old Thing)')).toBeInTheDocument()
    expect(within(within(region).getByTestId('folder-Misc/Odd Thing')).queryByText(/needs re-map/)).toBeNull()
    await userEvent.click(within(item).getByRole('button', { name: 'Map to…' }))
    await userEvent.click(within(item).getByRole('checkbox', { name: 'Minis' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/22', body: { parent_id: 5 } })
  })

  it('shows the folders of a merged category under its merge target', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Behir')
    await userEvent.click(await within(row).findByRole('button', { name: '2 folders' }))
    expect(within(row).getByText('Monsters/Behemoth')).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Unsorted' })).queryByText('Monsters/Behemoth')).toBeNull()
  })

  it('adds and removes a keyword', async () => {
    wrap()
    const row = await screen.findByTestId('cat-Behir')
    await edit(row, 'Behir')
    await userEvent.click(within(row).getByRole('button', { name: 'Keywords…' }))
    await userEvent.type(within(row).getByRole('textbox', { name: 'New keyword' }), 'worm{Enter}')
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/4', body: { add_keyword: 'worm' } })
    await userEvent.click(within(row).getByRole('button', { name: 'Remove keyword wyrm' }))
    await waitFor(() => expect(patches()).toHaveLength(2))
    expect(patches()[1]).toMatchObject({ path: '/api/seed/proposals/4', body: { remove_keyword: 'wyrm' } })
  })

  it('finds a folder anywhere and shows where it maps', async () => {
    wrap()
    await screen.findByTestId('cat-Behir')
    await userEvent.type(screen.getByRole('searchbox', { name: 'Find a folder or category' }), 'behir')
    const results = screen.getByRole('region', { name: 'Search results' })
    const hit = within(results).getByTestId('folder-Monsters/Behir')
    expect(within(hit).getByText('→ Monsters › Behir')).toBeInTheDocument()
    expect(within(results).getByText('Monsters › Behir')).toBeInTheDocument()
    await userEvent.click(within(hit).getByRole('button', { name: 'Map to…' }))
    await userEvent.click(within(hit).getByRole('checkbox', { name: 'Minis' }))
    await waitFor(() => expect(patches()).toHaveLength(1))
    expect(patches()[0]).toMatchObject({ path: '/api/seed/proposals/20', body: { parent_id: 5 } })
  })
})
