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
    categories: id === 1 ? ['Monsters › Behir', 'Monsters › Aberrations › Blue Slaad'] : [],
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
  categories: [] as { id: number; name: string; path: string }[],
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

const CATEGORIES = [
  { id: 5, name: 'Blue Slaad', path: 'Monsters › Aberrations › Blue Slaad' },
  { id: 6, name: 'Red Slaad', path: 'Monsters › Aberrations › Red Slaad' },
  { id: 7, name: 'Behir', path: 'Monsters › Behir' },
]

interface Call {
  method: string
  path: string
  query: URLSearchParams
  body: unknown
}

let calls: Call[] = []
let addFiles: unknown[] = []
let gone = new Set<number>() // rows an accept, ignore or merge took out of the candidate list
let detailOverride: unknown = null
let listStatus = 200
let listDetail = 'Owner access required'
let actionGate: Promise<void> | null = null

const ACCEPTED = [
  { ...ROWS[0], id: 50, name: 'Behir Deluxe', status: 'accepted' },
  { ...ROWS[1], id: 51, name: 'Ogre Chief', status: 'accepted' },
]

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function mockApi(role: 'owner' | 'viewer' = 'owner') {
  calls = []
  gone = new Set()
  detailOverride = null
  listStatus = 200
  listDetail = 'Owner access required'
  actionGate = null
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
      if (p === '/api/inbox/creators') return json([{ id: 3, name: 'Caleb Makes', models: 2 }, { id: 1, name: 'Grimforge Studio', models: 1 }])
      if (p === '/api/inbox/categories') return json(CATEGORIES)
      if (p === '/api/inbox/learn/preview') return json({ affected: 3 })
      if (p === '/api/inbox/learn') return json({ batch_id: 9, rule_id: 77, affected: 3 })
      if (p === '/api/inbox/undo') return json({ batch_id: 5 })
      if (p === '/api/inbox/actions') {
        const body = calls[calls.length - 1].body as { action: string; ids: number[] }
        if (actionGate) await actionGate
        if (['accept', 'ignore', 'merge'].includes(body.action)) body.ids.forEach((id) => gone.add(id))
        return json({ batch_id: 4, model_id: null })
      }
      if (p === '/api/inbox/1') return json(detailOverride ?? detail)
      if (p.startsWith('/api/inbox/')) return json({ ...detail, id: Number(p.split('/').pop()), suggestions: [] })
      if (p === '/api/inbox') {
        if (listStatus !== 200) return json({ detail: listDetail }, listStatus)
        if (url.searchParams.get('status') === 'accepted') {
          const q = (url.searchParams.get('q') ?? '').toLowerCase()
          const items = ACCEPTED.filter((r) => r.name.toLowerCase().includes(q))
          return json({ total: items.length, page: 1, page_size: 20, items })
        }
        const min = Number(url.searchParams.get('min_conf') ?? '0')
        const items = ROWS.filter((r) => r.confidence >= min && !gone.has(r.id))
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
const actionBodies = () => posts('/api/inbox/actions').map((c) => c.body)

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

  it('shows why a file has its support, only when a rule decided it', async () => {
    detailOverride = {
      ...detail,
      variants: [
        {
          ...detail.variants[0],
          files: [
            { ...detail.variants[0].files[0], support_rule: 'normalize/support-twin', support_twin: 'X_Supported.stl' },
          ],
        },
        { ...detail.variants[1], files: [{ ...detail.variants[1].files[0], support_rule: null, support_twin: null }] },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    expect(await within(panel).findByText('twin of X_Supported.stl (rule normalize/support-twin)')).toBeInTheDocument()
    expect(within(panel).queryAllByText(/twin of/)).toHaveLength(1)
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

  it('shows each file\'s full path', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    expect(await within(panel).findByText('imp/Grimforge/Behir/Supported/Behir_Body.stl')).toBeInTheDocument()
    expect(within(panel).getByText('imp/Grimforge/Behir/Unsupported/Behir_Body.stl')).toBeInTheDocument()
  })

  it('sets a variant\'s support from its picker', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    const pick = await within(panel).findByRole('combobox', { name: 'Support for variant unsupported 32mm' })
    await userEvent.selectOptions(pick, 'presupported')
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({
      action: 'set_support', ids: [1], variant_ids: [12], value: 'presupported',
    })
  })

  it('hides support on FDM models except an explicit presupported', async () => {
    detailOverride = { ...detail, print_type: 'fdm' }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await within(panel).findByRole('checkbox', { name: 'Select variant 32mm' })
    expect(within(panel).getByRole('combobox', { name: 'Support for variant presupported' })).toBeInTheDocument()
    expect(within(panel).queryByRole('combobox', { name: /Support for variant 32mm/ })).toBeNull()
  })

  it('opens the details sheet on a row tap and closes it with Back', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    const sheetClass = () => panel.className.split(' ').length
    const closed = sheetClass()
    await userEvent.click(await screen.findByRole('row', { name: /Behir/ }))
    expect(sheetClass()).toBe(closed + 1)
    await userEvent.click(within(panel).getByRole('button', { name: '← Back to list' }))
    expect(sheetClass()).toBe(closed)
  })

  it('marks ticked files with a support state', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    const mark = await within(panel).findByRole('button', { name: 'Mark ticked files as' })
    expect(mark).toBeDisabled()
    await userEvent.click(within(panel).getAllByRole('checkbox', { name: 'Select file Behir_Body.stl' })[0])
    await userEvent.selectOptions(within(panel).getByRole('combobox', { name: 'Support to mark ticked files as' }), 'unsupported')
    await userEvent.click(mark)
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({
      action: 'set_support', ids: [1], file_ids: [201], value: 'unsupported',
    })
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

  it('dismisses a pending add_files suggestion from its banner', async () => {
    addFiles = [{ suggestion_id: 31, model_id: 40, model_name: 'Wyvern', files: 2, explanation: 'same model name' }]
    wrap(<Inbox />)
    const banner = await screen.findByText('Add 2 files to accepted model Wyvern')
    await userEvent.click(within(banner.closest('li') as HTMLElement).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'reject_add_files', ids: [], suggestion_id: 31 })
  })

  it('shows a suggested category path with its explanation', async () => {
    detailOverride = {
      ...detail,
      suggestions: [
        ...detail.suggestions,
        {
          id: 9,
          field: 'category',
          value: [7],
          confidence: 0.7,
          rule_id: 80,
          explanation: 'Folder "Behir" is under curated Monsters (rule normalize/category-curated)',
          status: 'pending',
        },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    expect(await within(panel).findByText('Monsters › Behir')).toBeInTheDocument()
    expect(within(panel).getByText(/is under curated Monsters/)).toBeInTheDocument()
  })

  it('edits categories: search, tick two, save posts the ids', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('button', { name: 'Edit Category' }))
    await userEvent.type(await within(panel).findByRole('searchbox', { name: 'Search categories' }), 'slaad')
    expect(within(panel).queryByRole('checkbox', { name: 'Monsters › Behir' })).toBeNull()
    await userEvent.click(within(panel).getByRole('checkbox', { name: /Red Slaad/ }))
    await userEvent.click(within(panel).getByRole('checkbox', { name: /Blue Slaad/ }))
    await userEvent.click(within(panel).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(1))
    expect(actionBodies()[0]).toEqual({ action: 'set_field', ids: [1], field: 'category', value: [6, 5] })
  })

  it('seeds the category editor only with suggested ids that still exist', async () => {
    detailOverride = {
      ...detail,
      suggestions: [
        ...detail.suggestions,
        {
          id: 9,
          field: 'category',
          value: [7, 99],
          confidence: 0.7,
          rule_id: 80,
          explanation: 'Folder "Behir" is under curated Monsters (rule normalize/category-curated)',
          status: 'pending',
        },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await within(panel).findByText('Monsters › Behir')
    await userEvent.click(within(panel).getByRole('button', { name: 'Edit Category' }))
    await userEvent.click(within(panel).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(1))
    expect(actionBodies()[0]).toEqual({ action: 'set_field', ids: [1], field: 'category', value: [7] })
  })

  it('sets a category on the selected rows', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Ogre' }))
    await userEvent.click(screen.getByRole('button', { name: 'Set category…' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(await within(dialog).findByRole('checkbox', { name: /Red Slaad/ }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Set category' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(1))
    expect(actionBodies()[0]).toEqual({ action: 'set_field', ids: [1, 2], field: 'category', value: [6] })
  })

  it('lists the first category with a +N for the rest', async () => {
    wrap(<Inbox />)
    const behir = await screen.findByRole('row', { name: /Behir/ })
    expect(within(behir).getByText('Monsters › Behir')).toBeInTheDocument()
    expect(within(behir).getByText('+1')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'Category' })).toBeInTheDocument()
  })
})

describe('Inbox page: selection, shortcuts and dialogs', () => {
  beforeEach(() => {
    addFiles = []
    mockApi()
  })
  afterEach(() => vi.unstubAllGlobals())

  it('drops a row accepted with a from the selection, so bulk Accept posts only the rest', async () => {
    wrap(<Inbox />)
    await screen.findByRole('row', { name: /Behir/ })
    await userEvent.keyboard('x') // Behir
    await userEvent.keyboard('j')
    await userEvent.keyboard('x') // Ogre
    expect(screen.getByText('2 selected')).toBeInTheDocument()
    await userEvent.keyboard('k')
    await userEvent.keyboard('a') // accept Behir alone
    await waitFor(() => expect(actionBodies()).toEqual([{ action: 'accept', ids: [1] }]))
    expect(await screen.findByText('1 selected')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(2))
    expect(actionBodies()[1]).toEqual({ action: 'accept', ids: [2] })
  })

  it('never posts selected ids the list no longer holds', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Goblin' }))
    gone.add(3) // e.g. the worker or another tab took Goblin out
    await userEvent.click(screen.getByRole('button', { name: 'Ignore' }))
    await waitFor(() => expect(actionBodies()).toEqual([{ action: 'ignore', ids: [1] }]))
  })

  it('keeps shortcuts working while a row checkbox has focus', async () => {
    wrap(<Inbox />)
    const box = await screen.findByRole('checkbox', { name: 'Select Behir' })
    await userEvent.click(box)
    expect(box).toHaveFocus()
    await userEvent.keyboard('j')
    await userEvent.keyboard('x')
    expect(screen.getByRole('checkbox', { name: 'Select Ogre' })).toBeChecked()
  })

  it('disables accept-all for an empty or out-of-range threshold', async () => {
    wrap(<Inbox />)
    await screen.findByRole('row', { name: /Behir/ })
    const input = screen.getByLabelText('Accept-all threshold (%)')
    await userEvent.clear(input)
    expect(screen.getByRole('button', { name: /Accept all ≥/ })).toBeDisabled()
    await userEvent.type(input, '150')
    expect(screen.getByRole('button', { name: /Accept all ≥/ })).toBeDisabled()
    await userEvent.clear(input)
    await userEvent.type(input, '90')
    expect(screen.getByRole('button', { name: /Accept all ≥ 90%/ })).toBeEnabled()
  })

  it('posts bulk Set creator and Set print type for the selection, and keeps Tab inside the dialog', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Ogre' }))
    await userEvent.click(screen.getByRole('button', { name: 'Set creator…' }))
    const dialog = await screen.findByRole('dialog')
    const input = within(dialog).getByRole('combobox', { name: 'Creator' })
    expect(input).toHaveFocus()
    await userEvent.tab()
    expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus()
    await userEvent.tab()
    expect(within(dialog).getByRole('button', { name: 'Set creator' })).toHaveFocus()
    await userEvent.tab()
    expect(input).toHaveFocus()
    await userEvent.tab({ shift: true })
    expect(within(dialog).getByRole('button', { name: 'Set creator' })).toHaveFocus()
    await userEvent.type(input, 'Grimforge Studio')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Set creator' }))
    await waitFor(() =>
      expect(actionBodies()).toEqual([{ action: 'set_field', ids: [1, 2], field: 'creator', value: 'Grimforge Studio' }]),
    )

    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Goblin' }))
    await userEvent.click(screen.getByRole('button', { name: 'Set print type…' }))
    const pt = await screen.findByRole('dialog')
    await userEvent.selectOptions(within(pt).getByRole('combobox', { name: 'Print type' }), 'fdm')
    await userEvent.click(within(pt).getByRole('button', { name: 'Set print type' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(2))
    expect(actionBodies()[1]).toEqual({ action: 'set_field', ids: [3], field: 'print_type', value: 'fdm' })
  })

  it('merges the others into the model chosen to keep', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Ogre' }))
    await userEvent.click(screen.getByRole('checkbox', { name: 'Select Goblin' }))
    await userEvent.click(screen.getByRole('button', { name: 'Merge…' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.click(within(dialog).getByRole('radio', { name: /Ogre/ }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Merge' }))
    await waitFor(() => expect(actionBodies()).toEqual([{ action: 'merge', ids: [1, 3], into_id: 2 }]))
  })

  it('sets a creator with an alias: preview, then learn alias, then set_field', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('button', { name: 'Edit Creator' }))
    await userEvent.type(within(panel).getByRole('combobox', { name: 'Creator' }), 'Grimforge Studio')
    await userEvent.click(within(panel).getByRole('checkbox', { name: /Also add alias Grimforge/ }))
    expect(await within(panel).findByText('(affects 3 pending)')).toBeInTheDocument()
    await userEvent.click(within(panel).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(actionBodies()).toHaveLength(1))
    const order = calls
      .filter((c) => c.path.startsWith('/api/inbox/learn') || c.path === '/api/inbox/actions')
      .map((c) => `${c.method} ${c.path}`)
    // (after the write, an invalidation may refetch the open preview; only the order up to set_field matters)
    expect(order.slice(0, order.indexOf('POST /api/inbox/actions') + 1)).toEqual(['GET /api/inbox/learn/preview', 'POST /api/inbox/learn', 'POST /api/inbox/actions'])
    const preview = calls.find((c) => c.path === '/api/inbox/learn/preview')
    expect([preview?.query.get('type'), preview?.query.get('segment_key'), preview?.query.get('creator')]).toEqual([
      'alias',
      'grimforge',
      'Grimforge Studio',
    ])
    expect(posts('/api/inbox/learn')[0].body).toEqual({ type: 'alias', segment_key: 'grimforge', creator: 'Grimforge Studio' })
    expect(actionBodies()[0]).toEqual({ action: 'set_field', ids: [1], field: 'creator', value: 'Grimforge Studio' })
  })

  it('offers existing creators while typing and flags a near-miss in the detail editor', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('button', { name: 'Edit Creator' }))
    const input = within(panel).getByRole('combobox', { name: 'Creator' })
    const list = document.getElementById(input.getAttribute('list') ?? '')
    await waitFor(() =>
      expect([...(list?.querySelectorAll('option') ?? [])].map((o) => o.value)).toEqual(['Caleb Makes', 'Grimforge Studio']),
    )
    await userEvent.clear(input)
    await userEvent.type(input, 'CalebMakes')
    await userEvent.click(within(panel).getByRole('button', { name: 'Use Caleb Makes' }))
    expect(input).toHaveValue('Caleb Makes')
    expect(within(panel).queryByRole('button', { name: /^Use / })).not.toBeInTheDocument()
    await userEvent.click(within(panel).getByRole('button', { name: 'Save' }))
    await waitFor(() =>
      expect(actionBodies()).toEqual([{ action: 'set_field', ids: [1], field: 'creator', value: 'Caleb Makes' }]),
    )
  })

  it('flags a near-miss creator in the bulk Set creator dialog', async () => {
    wrap(<Inbox />)
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Select Behir' }))
    await userEvent.click(screen.getByRole('button', { name: 'Set creator…' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByRole('combobox', { name: 'Creator' }), 'grimforge studios')
    expect(await within(dialog).findByText(/Did you mean/)).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Use Grimforge Studio' }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Set creator' }))
    await waitFor(() =>
      expect(actionBodies()).toEqual([{ action: 'set_field', ids: [1], field: 'creator', value: 'Grimforge Studio' }]),
    )
  })

  it('merges the open candidate into an accepted model found by search', async () => {
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await userEvent.click(await within(panel).findByRole('button', { name: 'Merge into accepted…' }))
    const dialog = await screen.findByRole('dialog')
    expect(await within(dialog).findByRole('radio', { name: /Ogre Chief/ })).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Merge' })).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('searchbox', { name: 'Search accepted models' }), 'behir')
    await waitFor(() => expect(within(dialog).queryByRole('radio', { name: /Ogre Chief/ })).not.toBeInTheDocument())
    await userEvent.click(await within(dialog).findByRole('radio', { name: /Behir Deluxe/ }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Merge' }))
    await waitFor(() => expect(actionBodies()).toEqual([{ action: 'merge', ids: [1], into_id: 50 }]))
    const searched = calls.filter((c) => c.path === '/api/inbox' && c.query.get('status') === 'accepted')
    expect(searched.at(-1)?.query.get('q')).toBe('behir')
  })

  it('disables the detail panel buttons until an action settles', async () => {
    let release = () => {}
    actionGate = new Promise((r) => (release = r))
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    const accept = await within(panel).findByRole('button', { name: 'Accept candidate' })
    await userEvent.click(accept)
    await waitFor(() => expect(accept).toBeDisabled())
    expect(within(panel).getByRole('button', { name: 'Ignore candidate' })).toBeDisabled()
    await userEvent.click(accept)
    release()
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Accepted Behir.'))
    expect(posts('/api/inbox/actions')).toHaveLength(1)
  })

  it('opens one segment menu even when two segments share a name', async () => {
    detailOverride = {
      ...detail,
      segments: [
        { raw: 'Behir', display: 'Behir', key: 'behir', kind: 'name', role: 'name', rule_ids: [] },
        { raw: 'Behir', display: 'Behir', key: 'behir', kind: 'name', role: 'name', rule_ids: [] },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    const chips = await within(panel).findAllByRole('button', { name: /Segment Behir/ })
    expect(chips).toHaveLength(2)
    await userEvent.click(chips[0])
    expect(screen.getAllByRole('menu')).toHaveLength(1)
  })

  it('names the add-files count in the detail banner with the right plural', async () => {
    detailOverride = {
      ...detail,
      status: 'accepted',
      suggestions: [
        {
          id: 8,
          field: 'add_files',
          value: { file_ids: [5], variants: [] },
          confidence: 0.8,
          rule_id: 1,
          explanation: 'same model name',
          status: 'pending',
        },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    expect(await within(panel).findByText('Add 1 file to accepted model Behir')).toBeInTheDocument()
  })

  it('dismisses the add-files suggestion from the detail banner', async () => {
    detailOverride = {
      ...detail,
      status: 'accepted',
      suggestions: [
        {
          id: 8,
          field: 'add_files',
          value: { file_ids: [5], variants: [] },
          confidence: 0.8,
          rule_id: 1,
          explanation: 'same model name',
          status: 'pending',
        },
      ],
    }
    wrap(<Inbox />)
    const panel = await screen.findByRole('region', { name: 'Candidate details' })
    await within(panel).findByText('Add 1 file to accepted model Behir')
    await userEvent.click(within(panel).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(posts('/api/inbox/actions')).toHaveLength(1))
    expect(posts('/api/inbox/actions')[0].body).toEqual({ action: 'reject_add_files', ids: [], suggestion_id: 8 })
  })

  it('says why the list failed for a 403', async () => {
    listStatus = 403
    wrap(<Inbox />)
    expect(await screen.findByText('Not allowed: the inbox is for the owner only.')).toBeInTheDocument()
  })

  it("shows the server's reason for a 403 that is not the owner check", async () => {
    listStatus = 403
    listDetail = 'Host not allowed'
    wrap(<Inbox />)
    expect(await screen.findByText('Not allowed: Host not allowed.')).toBeInTheDocument()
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
