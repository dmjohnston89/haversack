import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../App'
import Inbox from './Inbox'

const chip = (support: string, scale_mm: number | null = null, edition: string | null = 'full') => ({
  support,
  scale_mm,
  edition,
})

function row(id: number, name: string, confidence: number, chips = [chip('unknown')]) {
  return {
    id,
    name,
    status: 'candidate',
    creator: id === 1 ? 'Grimforge' : null,
    files: chips.length,
    variants: chips.length,
    confidence,
    root: 'imp',
    prefix: `Grimforge/${name}`,
    thumbnail_file_id: null,
    variant_chips: chips,
  }
}

const ROWS = [
  row(1, 'Behir', 0.92, [chip('presupported'), chip('unsupported', 32)]),
  row(2, 'Ogre', 0.85),
  row(3, 'Goblin', 0.41),
]

const detail = {
  id: 1,
  name: 'Behir',
  status: 'candidate',
  confidence: 0.92,
  scope_key: 'imp|grimforge|behir',
  root: 'imp',
  creator: null,
  release: null,
  print_type: null,
  purchased: null,
  tags: [],
  notes: null,
  thumbnail_file_id: null,
  pinned_fields: [],
  variants: [
    {
      id: 11,
      support: 'presupported',
      scale_mm: null,
      edition: 'full',
      files: [
        { id: 101, file_id: 201, path: 'imp/Grimforge/Behir/Supported/Behir_Body.stl', part: 'Body', format: 'stl', size: 5000 },
      ],
    },
    {
      id: 12,
      support: 'unsupported',
      scale_mm: 32,
      edition: 'full',
      files: [
        { id: 102, file_id: 202, path: 'imp/Grimforge/Behir/Unsupported/Behir_Body.stl', part: 'Body', format: 'stl', size: 5000 },
      ],
    },
  ],
  suggestions: [
    {
      id: 7,
      field: 'name',
      value: 'Behir',
      confidence: 0.8,
      rule_id: 62,
      explanation: 'Name from folder "Behir" (rule normalize/name-segment)',
      status: 'pending',
    },
  ],
  segments: [
    { raw: 'Grimforge', display: 'Grimforge', key: 'grimforge', kind: 'creator', role: 'creator', rule_ids: [] },
    { raw: 'Behir', display: 'Behir', key: 'behir', kind: 'name', role: 'name', rule_ids: [] },
    { raw: 'Supported', display: 'Supported', key: 'supported', kind: 'noise', role: 'noise', rule_ids: [1] },
  ],
}

interface Call {
  method: string
  path: string
  query: URLSearchParams
  body: unknown
}

let calls: Call[] = []
let addFiles: unknown[] = []

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mockApi(role: 'owner' | 'viewer' = 'owner') {
  calls = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string) => {
      const req = typeof input === 'string' ? new Request(new URL(input, 'http://localhost')) : input
      const url = new URL(req.url, 'http://localhost')
      const text = req.method === 'GET' ? '' : await req.clone().text()
      calls.push({ method: req.method, path: url.pathname, query: url.searchParams, body: text ? JSON.parse(text) : null })
      const p = url.pathname
      if (p === '/api/me') return json({ email: role === 'owner' ? null : 'friend@example.com', role })
      if (p === '/api/roots') return json([])
      if (p === '/api/inbox/add-files') return json(addFiles)
      if (p === '/api/inbox/learn/preview') return json({ affected: 3 })
      if (p === '/api/inbox/learn') return json({ batch_id: 9, rule_id: 77, affected: 3 })
      if (p === '/api/inbox/undo') return json({ batch_id: 5 })
      if (p === '/api/inbox/actions') return json({ batch_id: 4, model_id: null })
      if (p === '/api/inbox/1') return json(detail)
      if (p.startsWith('/api/inbox/')) return json({ ...detail, id: Number(p.split('/').pop()), suggestions: [] })
      if (p === '/api/inbox') {
        const min = Number(url.searchParams.get('min_conf') ?? '0')
        const items = ROWS.filter((r) => r.confidence >= min)
        return json({ total: items.length, page: 1, page_size: 100, items })
      }
      return new Response('not found', { status: 404 })
    }),
  )
}

function wrap(ui: React.ReactNode, path = '/inbox') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  )
}

const posts = (path: string) => calls.filter((c) => c.method === 'POST' && c.path === path)

describe('Inbox page', () => {
  beforeEach(() => {
    addFiles = []
    mockApi()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('renders candidate rows with variant chips and a labelled confidence bar', async () => {
    wrap(<Inbox />)
    const behir = await screen.findByRole('row', { name: /Behir/ })
    expect(within(behir).getByText('presupported')).toBeInTheDocument()
    expect(within(behir).getByText('unsupported 32mm')).toBeInTheDocument()
    expect(within(behir).getByText('92%')).toBeInTheDocument()
    expect(within(screen.getByRole('row', { name: /Ogre/ })).getByText('unknown')).toBeInTheDocument()
    const list = calls.find((c) => c.path === '/api/inbox')
    expect(list?.query.get('status')).toBe('candidate')
  })

  it('accepts the selected rows', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Ogre' }))
    expect(screen.getByText('2 selected')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'accept', ids: [1, 2] })
  })

  it('selects a range with shift-click', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    const user = userEvent.setup()
    await user.keyboard('{Shift>}')
    await user.click(screen.getByRole('checkbox', { name: 'Select Goblin' }))
    await user.keyboard('{/Shift}')
    expect(screen.getByText('3 selected')).toBeInTheDocument()
  })

  it('accepts all candidates at or above a confidence after confirming the count', async () => {
    wrap(<Inbox />)
    await screen.findByRole('row', { name: /Behir/ })
    await userEvent.click(screen.getByRole('button', { name: /Accept all ≥ 80%/ }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Accept 2 candidates with confidence ≥ 80%/)).toBeInTheDocument()
    expect(posts('/api/inbox/actions')).toHaveLength(0)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Accept 2' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'accept', ids: [1, 2] })
    expect(calls.some((c) => c.path === '/api/inbox' && c.query.get('min_conf') === '0.8')).toBe(true)
  })

  it('shows the explanation under the suggested name in the detail panel', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    expect(await within(panel).findByText('Name from folder "Behir" (rule normalize/name-segment)')).toBeInTheDocument()
  })

  it('learns a noise segment after previewing how many candidates it affects', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('button', { name: /Segment Grimforge/ }))
    await userEvent.click(screen.getByRole('menuitem', { name: 'Treat as noise' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByText(/affects 3/)).toBeInTheDocument()
    expect(within(dialog).getByText(/won't split or merge existing candidates/)).toBeInTheDocument()
    const preview = calls.find((c) => c.path === '/api/inbox/learn/preview')
    expect(preview?.query.get('segment_key')).toBe('grimforge')
    expect(preview?.query.get('kind')).toBe('noise')
    expect(posts('/api/inbox/learn')).toHaveLength(0)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Treat as noise' }))
    await waitFor(() => expect(posts('/api/inbox/learn')).toHaveLength(1))
    expect(posts('/api/inbox/learn')[0].body).toEqual({ type: 'segment', segment_key: 'grimforge', kind: 'noise' })
  })

  it('splits the selected variant into a new model', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('checkbox', { name: 'Select variant unsupported 32mm' }))
    await userEvent.click(within(panel).getByRole('button', { name: 'Split into new model' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'split', ids: [1], variant_ids: [12], file_ids: [] })
  })

  it('posts undo', async () => {
    wrap(<Inbox />)
    await screen.findByRole('row', { name: /Behir/ })
    await userEvent.click(screen.getByRole('button', { name: 'Undo last' }))
    await waitFor(() => expect(posts('/api/inbox/undo')).toHaveLength(1))
  })

  it('moves with j/k, toggles with x and accepts with a, but not while typing', async () => {
    wrap(<Inbox />)
    await screen.findByRole('row', { name: /Behir/ })
    const search = screen.getByLabelText('Search names')
    await userEvent.type(search, 'xa')
    expect(posts('/api/inbox/actions')).toHaveLength(0)
    expect(screen.queryByText('1 selected')).not.toBeInTheDocument()
    search.blur()
    await userEvent.keyboard('j')
    await userEvent.keyboard('x')
    expect(screen.getByRole('checkbox', { name: 'Select Ogre' })).toBeChecked()
    await userEvent.keyboard('k')
    await userEvent.keyboard('a')
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'accept', ids: [1] })
  })

  it('offers pending add_files suggestions on accepted models as a banner', async () => {
    addFiles = [{ suggestion_id: 31, model_id: 40, model_name: 'Wyvern', files: 2, explanation: 'same model name' }]
    wrap(<Inbox />)
    const banner = await screen.findByText('Add 2 files to accepted model Wyvern')
    await userEvent.click(within(banner.closest('li') as HTMLElement).getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'accept_add_files', ids: [], suggestion_id: 31 })
  })
})

describe('Inbox nav', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('is shown to the owner', async () => {
    mockApi('owner')
    wrap(<App />, '/')
    expect(await screen.findByRole('link', { name: 'Inbox' })).toBeInTheDocument()
  })

  it('is not shown to a viewer', async () => {
    mockApi('viewer')
    wrap(<App />, '/')
    expect(await screen.findByText(/Signed in as friend@example.com/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Inbox' })).not.toBeInTheDocument()
  })
})
