import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api, ApiError, postInboxAction, unwrap, type InboxAction, type InboxRow } from '../api/client'
import CategoryPicker from '../components/CategoryPicker'
import CandidateDetail, { type Run } from '../components/CandidateDetail'
import CreatorInput from '../components/CreatorInput'
import Dialog from '../components/Dialog'
import { ConfidenceBar, Thumb, VariantChips } from '../components/InboxBits'
import tableStyles from '../components/Table.module.css'
import Toast, { type ToastMessage } from '../components/Toast'
import styles from './Inbox.module.css'

const PAGE_SIZE = 100
const FETCH_ALL_SIZE = 200 // the API's page_size limit
const STATUSES = ['candidate', 'accepted', 'ignored'] as const
type Status = (typeof STATUSES)[number]
const SORTS = [
  ['confidence_desc', 'Confidence, high first'],
  ['confidence_asc', 'Confidence, low first'],
  ['name', 'Name'],
  ['files', 'Most files'],
  ['newest', 'Newest'],
] as const
type Sort = (typeof SORTS)[number][0]
const PRINT_TYPES = ['resin', 'fdm', 'either']

type ListQuery = {
  status: Status
  min_conf?: number
  max_conf?: number
  root?: string
  prefix?: string
  creator?: string
  q?: string
  sort: Sort
}

const features = tableFeatures({})
const col = createColumnHelper<typeof features, InboxRow>()
const columns = col.columns([
  col.display({ id: 'thumb', header: '', cell: ({ row }) => <Thumb fileId={row.original.thumbnail_file_id} /> }),
  col.accessor('name', { id: 'name', header: 'Name', cell: (c) => <strong>{c.getValue()}</strong> }),
  col.accessor('creator', { id: 'creator', header: 'Creator', cell: (c) => c.getValue() ?? <span className="muted">—</span> }),
  col.display({
    id: 'categories',
    header: 'Category',
    cell: ({ row }) => {
      const [first, ...more] = row.original.categories ?? []
      if (!first) return <span className="muted">—</span>
      return (
        <span title={(row.original.categories ?? []).join(', ')}>
          {first}
          {more.length > 0 && <span className="muted"> +{more.length}</span>}
        </span>
      )
    },
  }),
  col.display({ id: 'variants', header: 'Variants', cell: ({ row }) => <VariantChips variants={row.original.variant_chips} fdm={row.original.print_type === 'fdm'} /> }),
  col.accessor('files', { id: 'files', header: 'Files' }),
  col.accessor('confidence', { id: 'confidence', header: 'Confidence', cell: (c) => <ConfidenceBar value={c.getValue()} /> }),
  col.display({
    id: 'location',
    header: 'Root / folder',
    cell: ({ row }) => {
      const r = row.original
      const where = `${r.root ?? '?'}:${r.prefix || '/'}`
      return (
        <span className={styles.location} title={where}>
          {where}
        </span>
      )
    },
  }),
])
const NUMERIC = new Set(['files'])

/** Every row matching the query, across pages (for select-all and accept-all). */
async function fetchAll(query: ListQuery): Promise<InboxRow[]> {
  const out: InboxRow[] = []
  for (let page = 1; ; page++) {
    const data = await unwrap(api.GET('/api/inbox', { params: { query: { ...query, page, page_size: FETCH_ALL_SIZE } } }))
    out.push(...data.items)
    if (data.items.length === 0 || out.length >= data.total) return out
  }
}

const NOT_TEXT_INPUTS = new Set(['checkbox', 'radio', 'button', 'submit', 'reset'])

/** True when keys go into a text field (a focused checkbox or radio still gets the shortcuts). */
function typingIn(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null
  if (!el) return false
  if (el.tagName === 'INPUT') return !NOT_TEXT_INPUTS.has((el as HTMLInputElement).type)
  return el.isContentEditable || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT'
}

function listErrorText(err: unknown): string {
  if (err instanceof ApiError && (err.status === 401 || err.status === 403)) return err.message
  if (err instanceof ApiError) return `Could not load the inbox: ${err.message}`
  return 'Could not load the inbox. Is the Haversack server running?'
}

function thresholdValue(text: string): number | null {
  if (text.trim() === '') return null
  const t = Number(text)
  return Number.isFinite(t) && t >= 0 && t <= 100 ? t : null
}

type Pending =
  | { kind: 'acceptAll'; ids: number[]; threshold: number }
  | { kind: 'creator' }
  | { kind: 'printType' }
  | { kind: 'category' }
  | { kind: 'merge' }

export default function Inbox() {
  const queryClient = useQueryClient()
  const [params, setParams] = useSearchParams()
  const status = (STATUSES as readonly string[]).includes(params.get('status') ?? '')
    ? (params.get('status') as Status)
    : 'candidate'
  const minPct = params.get('min') ?? ''
  const maxPct = params.get('max') ?? ''
  const root = params.get('root') ?? ''
  const prefix = params.get('prefix') ?? ''
  const creator = params.get('creator') ?? ''
  const q = params.get('q') ?? ''
  const rawSort = params.get('sort') ?? ''
  const sort: Sort = SORTS.some(([k]) => k === rawSort) ? (rawSort as Sort) : 'confidence_desc'
  const page = Math.max(1, Number(params.get('page') ?? '1') || 1)

  const update = (changes: Record<string, string>, keepPage = false) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    if (!keepPage) next.delete('page')
    setParams(next, { replace: true })
  }

  const pct = (s: string) => (s === '' || Number.isNaN(Number(s)) ? undefined : Number(s) / 100)
  const query: ListQuery = {
    status,
    min_conf: pct(minPct),
    max_conf: pct(maxPct),
    root: root || undefined,
    prefix: prefix || undefined,
    creator: creator || undefined,
    q: q || undefined,
    sort,
  }
  const filtered = Boolean(minPct || maxPct || root || prefix || creator || q)

  const [toast, setToast] = useState<ToastMessage | null>(null)
  const clearToast = useCallback(() => setToast(null), [setToast])
  const [selected, setSelected] = useState<Map<number, InboxRow>>(new Map())
  const [focusedId, setFocusedId] = useState<number | null>(null)
  // On narrow screens the details open over the list when a row is tapped.
  const [sheetOpen, setSheetOpen] = useState(false)
  const [threshold, setThreshold] = useState('80')
  const [pending, setPending] = useState<Pending | null>(null)
  const [busy, setBusy] = useState(false)
  const anchor = useRef<number | null>(null)
  const lastIndex = useRef(0)
  const selectedRef = useRef(selected)
  const queryRef = useRef<ListQuery | null>(null)

  const roots = useQuery({ queryKey: ['roots'], queryFn: () => unwrap(api.GET('/api/roots')) })
  const addFiles = useQuery({ queryKey: ['inbox', 'add-files'], queryFn: () => unwrap(api.GET('/api/inbox/add-files')) })
  const list = useQuery({
    queryKey: ['inbox', 'list', query, page],
    placeholderData: keepPreviousData,
    queryFn: () => unwrap(api.GET('/api/inbox', { params: { query: { ...query, page, page_size: PAGE_SIZE } } })),
  })
  const rows = list.data?.items ?? []
  const total = list.data?.total ?? 0
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))

  // A selection belongs to one filter: changing filters or sort clears it (paging keeps it).
  const filterKey = JSON.stringify(query)
  const [selectionKey, setSelectionKey] = useState(filterKey)
  if (selectionKey !== filterKey) {
    setSelectionKey(filterKey)
    setSelected(new Map())
  }

  useLayoutEffect(() => {
    selectedRef.current = selected
    queryRef.current = query
  })

  // The selection, pruned to rows the current filter still lists (a write or undo, here or by the
  // worker, can take rows out). Bulk actions post only these ids.
  const pruneSelection = useCallback(async (): Promise<Map<number, InboxRow>> => {
    const current = selectedRef.current
    if (current.size === 0 || !queryRef.current) return current
    const live = new Map((await fetchAll(queryRef.current)).map((r) => [r.id, r]))
    const next = new Map<number, InboxRow>()
    for (const id of current.keys()) {
      const row = live.get(id)
      if (row) next.set(id, row)
    }
    selectedRef.current = next
    setSelected(next)
    return next
  }, [setSelected])

  // Keep a focused row: the same one if still listed, else the one now at its old position.
  useEffect(() => {
    if (!list.data) return
    const items = list.data.items
    const i = items.findIndex((r) => r.id === focusedId)
    if (i >= 0) {
      lastIndex.current = i
      return
    }
    const next = items[Math.min(lastIndex.current, items.length - 1)]
    setFocusedId(next ? next.id : null)
  }, [list.data, focusedId])

  const run: Run = useCallback(
    async (fn, done) => {
      setBusy(true)
      try {
        const result = await fn()
        setToast({ text: typeof done === 'function' ? done(result) : done })
        await queryClient.invalidateQueries({ queryKey: ['inbox'] })
        await pruneSelection().catch(() => setSelected(new Map()))
        return true
      } catch (err) {
        setToast({ text: err instanceof Error ? err.message : String(err), error: true })
        return false
      } finally {
        setBusy(false)
        void queryClient.invalidateQueries({ queryKey: ['inbox'] })
      }
    },
    [queryClient, pruneSelection, setBusy, setToast, setSelected],
  )

  /** Post a bulk action for the selected rows the list still holds; `make` may refuse with a message. */
  const bulk = async (make: (ids: number[]) => InboxAction | string, done: (n: number) => string) => {
    let ids: number[]
    try {
      ids = [...(await pruneSelection()).keys()].sort((a, b) => a - b)
    } catch (err) {
      setToast({ text: err instanceof Error ? err.message : String(err), error: true })
      return false
    }
    if (ids.length === 0) {
      setToast({ text: 'None of the selected rows are in this list any more.', error: true })
      return false
    }
    const body = make(ids)
    if (typeof body === 'string') {
      setToast({ text: body, error: true })
      return false
    }
    const ok = await run(() => postInboxAction(body), done(ids.length))
    if (ok) setSelected(new Map())
    return ok
  }
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

  const toggleRow = (index: number, shift: boolean) => {
    const from = anchor.current
    const row = rows[index]
    setSelected((prev) => {
      const next = new Map(prev)
      if (shift && from !== null && from < rows.length && rows[from]) {
        const [a, b] = [Math.min(from, index), Math.max(from, index)]
        for (let i = a; i <= b; i++) next.set(rows[i].id, rows[i])
      } else if (!next.delete(row.id)) {
        next.set(row.id, row)
      }
      return next
    })
    anchor.current = index
  }

  const pageAllSelected = rows.length > 0 && rows.every((r) => selected.has(r.id))
  const togglePage = () =>
    setSelected((prev) => {
      const next = new Map(prev)
      for (const r of rows) {
        if (pageAllSelected) next.delete(r.id)
        else next.set(r.id, r)
      }
      return next
    })

  const selectAllMatching = async () => {
    try {
      const all = await fetchAll(query)
      setSelected(new Map(all.map((r) => [r.id, r])))
    } catch (err) {
      setToast({ text: err instanceof Error ? err.message : String(err), error: true })
    }
  }

  const thresholdPct = thresholdValue(threshold)
  const startAcceptAll = async () => {
    const t = thresholdPct
    if (t === null) return
    try {
      const min = Math.max(t / 100, query.min_conf ?? 0)
      const all = await fetchAll({ ...query, status: 'candidate', min_conf: min })
      if (all.length === 0) {
        setToast({ text: `No candidates at or above ${t}% confidence.` })
        return
      }
      setPending({ kind: 'acceptAll', ids: all.map((r) => r.id), threshold: t })
    } catch (err) {
      setToast({ text: err instanceof Error ? err.message : String(err), error: true })
    }
  }

  const undo = () =>
    run(
      () => unwrap(api.POST('/api/inbox/undo')),
      (r) => ((r as { batch_id: number | null }).batch_id ? 'Undid the last action.' : 'Nothing to undo.'),
    )

  // Keyboard: j/k move, x toggles selection, a accepts the focused row. Never while typing or in a dialog.
  const keys = useRef({ rows, focusedId, status, busy, pending, run, toggleRow })
  useLayoutEffect(() => {
    keys.current = { rows, focusedId, status, busy, pending, run, toggleRow }
  })
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || typingIn(e.target)) return
      const k = keys.current
      if (k.pending || document.querySelector('[role="dialog"]')) return
      const i = k.rows.findIndex((r) => r.id === k.focusedId)
      if (e.key === 'j' || e.key === 'k') {
        const next = k.rows[Math.max(0, Math.min(k.rows.length - 1, i + (e.key === 'j' ? 1 : -1)))]
        if (next) {
          setFocusedId(next.id)
          document.getElementById(`inbox-row-${next.id}`)?.scrollIntoView?.({ block: 'nearest' })
        }
      } else if (e.key === 'x' && i >= 0) {
        k.toggleRow(i, false)
      } else if (e.key === 'a' && i >= 0 && k.status === 'candidate' && !k.busy) {
        const r = k.rows[i]
        void k.run(() => postInboxAction({ action: 'accept', ids: [r.id] }), `Accepted ${r.name}.`)
      } else {
        return
      }
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const table = useTable({ features, columns, data: rows, getRowId: (r) => String(r.id) })
  const isCandidates = status === 'candidate'
  const n = selected.size
  const closeDialog = useCallback(() => setPending(null), [setPending])

  return (
    <>
      <div className={styles.titleRow}>
        <h1>Inbox</h1>
        <span className="muted">
          {list.data ? `${total.toLocaleString()} ${status === 'candidate' ? 'to review' : status}` : '…'}
        </span>
        <Link to="/seed" className={styles.seedLink}>
          Seed
        </Link>
      </div>

      {addFiles.data && addFiles.data.length > 0 && (
        <ul className={styles.banners} aria-label="New files for accepted models">
          {addFiles.data.map((a) => (
            <li key={a.suggestion_id} className={styles.banner}>
              <div>
                <span className={styles.bannerText}>{`Add ${plural(a.files, 'file')} to accepted model ${a.model_name}`}</span>
                {a.explanation && <div className={styles.bannerWhy}>{a.explanation}</div>}
              </div>
              <span className={styles.bannerActions}>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => postInboxAction({ action: 'accept_add_files', ids: [], suggestion_id: a.suggestion_id }),
                      `Added ${plural(a.files, 'file')} to ${a.model_name}.`,
                    )
                  }
                >
                  Accept
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => postInboxAction({ action: 'reject_add_files', ids: [], suggestion_id: a.suggestion_id }),
                      `Dismissed the new files for ${a.model_name}.`,
                    )
                  }
                >
                  Dismiss
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}

      <section className={styles.filters} aria-label="Filters">
        <label>
          Status
          <select value={status} onChange={(e) => update({ status: e.target.value === 'candidate' ? '' : e.target.value })}>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <fieldset className={styles.range}>
          <legend>Confidence %</legend>
          <input
            type="number"
            min="0"
            max="100"
            aria-label="Minimum confidence (%)"
            placeholder="0"
            value={minPct}
            onChange={(e) => update({ min: e.target.value })}
          />
          <span aria-hidden="true">–</span>
          <input
            type="number"
            min="0"
            max="100"
            aria-label="Maximum confidence (%)"
            placeholder="100"
            value={maxPct}
            onChange={(e) => update({ max: e.target.value })}
          />
        </fieldset>
        <label>
          Root
          <select value={root} onChange={(e) => update({ root: e.target.value })}>
            <option value="">All roots</option>
            {roots.data?.map((r) => (
              <option key={r.name} value={r.name}>
                {r.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Folder prefix
          <input type="text" value={prefix} placeholder="e.g. Creator/2026" onChange={(e) => update({ prefix: e.target.value })} />
        </label>
        <label>
          Creator
          <input type="text" value={creator} onChange={(e) => update({ creator: e.target.value })} />
        </label>
        <label>
          Search names
          <input type="search" value={q} onChange={(e) => update({ q: e.target.value })} />
        </label>
        <label>
          Sort
          <select value={sort} onChange={(e) => update({ sort: e.target.value === 'confidence_desc' ? '' : e.target.value })}>
            {SORTS.map(([k, label]) => (
              <option key={k} value={k}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {filtered && (
          <button type="button" onClick={() => setParams(status === 'candidate' ? {} : { status })}>
            Clear filters
          </button>
        )}
      </section>

      <section className={styles.bulk} aria-label="Bulk actions">
        <span className={styles.count}>{n > 0 ? `${n} selected` : 'Nothing selected'}</span>
        <button
          type="button"
          className={styles.primary}
          disabled={!n || busy || !isCandidates}
          onClick={() => bulk((ids) => ({ action: 'accept', ids }), (k) => `Accepted ${plural(k, 'candidate')}.`)}
        >
          Accept
        </button>
        <button type="button" disabled={!n || busy || status === 'ignored'} onClick={() => setPending({ kind: 'creator' })}>
          Set creator…
        </button>
        <button type="button" disabled={!n || busy || status === 'ignored'} onClick={() => setPending({ kind: 'printType' })}>
          Set print type…
        </button>
        <button type="button" disabled={!n || busy || status === 'ignored'} onClick={() => setPending({ kind: 'category' })}>
          Set category…
        </button>
        <button type="button" disabled={n < 2 || busy || !isCandidates} onClick={() => setPending({ kind: 'merge' })}>
          Merge…
        </button>
        <button
          type="button"
          disabled={!n || busy || !isCandidates}
          onClick={() => bulk((ids) => ({ action: 'ignore', ids }), (k) => `Ignored ${plural(k, 'candidate')}.`)}
        >
          Ignore
        </button>
        <span className={styles.sep} aria-hidden="true" />
        <button type="button" disabled={busy} onClick={() => void undo()}>
          Undo last
        </button>
        <span className={styles.acceptAll}>
          <input
            type="number"
            min="0"
            max="100"
            aria-label="Accept-all threshold (%)"
            aria-invalid={thresholdPct === null}
            title="A confidence between 0 and 100"
            value={threshold}
            onChange={(e) => setThreshold(e.target.value)}
          />
          <button
            type="button"
            disabled={busy || !isCandidates || thresholdPct === null}
            onClick={() => void startAcceptAll()}
          >
            Accept all ≥ {thresholdPct ?? '?'}%…
          </button>
        </span>
      </section>

      <div className={styles.layout}>
        <div className={styles.listCol}>
          {list.isError && (
            <div className={tableStyles.empty} role="alert">
              {listErrorText(list.error)}
            </div>
          )}
          {list.isPending && <div className={tableStyles.empty}>Loading…</div>}
          {list.data && total === 0 && (
            <div className={tableStyles.empty}>
              {filtered ? 'Nothing matches these filters.' : status === 'candidate' ? 'Inbox zero: nothing waiting for review.' : `No ${status} models.`}
            </div>
          )}
          {list.data && total > 0 && (
            <>
              <div className={styles.selectLine}>
                <span className="muted">Keys: j/k move · x select · a accept</span>
                {n < total && (
                  <button type="button" className={styles.link} onClick={() => void selectAllMatching()}>
                    Select all {total.toLocaleString()} matching
                  </button>
                )}
                {n > 0 && (
                  <button type="button" className={styles.link} onClick={() => setSelected(new Map())}>
                    Clear selection
                  </button>
                )}
              </div>
              <div className={styles.tableWrap}>
                <table className={`${tableStyles.table} ${styles.table}`}>
                  <thead>
                    {table.getHeaderGroups().map((hg) => (
                      <tr key={hg.id}>
                        <th className={styles.check}>
                          <input type="checkbox" aria-label="Select all on this page" checked={pageAllSelected} onChange={togglePage} />
                        </th>
                        {hg.headers.map((h) => (
                          <th key={h.id} className={[NUMERIC.has(h.column.id) && tableStyles.num, styles['col_' + h.column.id]].filter(Boolean).join(' ')}>
                            <table.FlexRender header={h} />
                          </th>
                        ))}
                      </tr>
                    ))}
                  </thead>
                  <tbody>
                    {table.getRowModel().rows.map((row, index) => {
                      const r = row.original
                      const focused = r.id === focusedId
                      return (
                        <tr
                          key={row.id}
                          id={`inbox-row-${r.id}`}
                          aria-current={focused ? 'true' : undefined}
                          className={[tableStyles.clickable, focused && styles.focused, selected.has(r.id) && styles.selected]
                            .filter(Boolean)
                            .join(' ')}
                          onClick={() => {
                            setFocusedId(r.id)
                            setSheetOpen(true)
                          }}
                        >
                          <td className={styles.check} onClick={(e) => e.stopPropagation()}>
                            <input
                              type="checkbox"
                              aria-label={`Select ${r.name}`}
                              checked={selected.has(r.id)}
                              onClick={(e) => toggleRow(index, e.shiftKey)}
                              onChange={() => {}}
                            />
                          </td>
                          {row.getAllCells().map((cell) => (
                            <td
                              key={cell.id}
                              className={[NUMERIC.has(cell.column.id) && tableStyles.num, styles['col_' + cell.column.id]].filter(Boolean).join(' ')}
                            >
                              <table.FlexRender cell={cell} />
                            </td>
                          ))}
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
              {pageCount > 1 && (
                <div className={styles.pager}>
                  <button type="button" disabled={page <= 1} onClick={() => update({ page: String(page - 1) }, true)}>
                    Previous
                  </button>
                  <span className="muted">
                    Page {page} of {pageCount}
                  </span>
                  <button type="button" disabled={page >= pageCount} onClick={() => update({ page: String(page + 1) }, true)}>
                    Next
                  </button>
                </div>
              )}
            </>
          )}
        </div>

        <section className={[styles.detailCol, sheetOpen && styles.sheetOpen].filter(Boolean).join(' ')} aria-label="Candidate details">
          <button type="button" className={styles.sheetBack} onClick={() => setSheetOpen(false)}>
            ← Back to list
          </button>
          {focusedId !== null ? (
            <CandidateDetail modelId={focusedId} run={run} busy={busy} />
          ) : (
            <p className="muted">Select a row to see why Haversack grouped it this way.</p>
          )}
        </section>
      </div>

      {pending?.kind === 'acceptAll' && (
        <Dialog
          title="Accept by confidence"
          confirmLabel={`Accept ${pending.ids.length}`}
          busy={busy}
          onCancel={closeDialog}
          onConfirm={async () => {
            const ok = await run(
              () => postInboxAction({ action: 'accept', ids: pending.ids }),
              `Accepted ${plural(pending.ids.length, 'candidate')}.`,
            )
            if (ok) closeDialog()
          }}
        >
          <p>
            Accept {plural(pending.ids.length, 'candidate')} with confidence ≥ {pending.threshold}%
            {filtered ? ' that match the current filters' : ''}?
          </p>
          <p className="muted">Their suggested fields are applied. You can undo this with “Undo last”.</p>
        </Dialog>
      )}
      {pending?.kind === 'creator' && (
        <TextDialog
          title={`Set creator on ${plural(n, 'model')}`}
          label="Creator"
          creator
          confirmLabel="Set creator"
          busy={busy}
          onCancel={closeDialog}
          onConfirm={async (value) => {
            const ok = await bulk(
              (ids) => ({ action: 'set_field', ids, field: 'creator', value: value || null }),
              (k) => `Creator set on ${plural(k, 'model')}.`,
            )
            if (ok) closeDialog()
          }}
        />
      )}
      {pending?.kind === 'printType' && (
        <TextDialog
          title={`Set print type on ${plural(n, 'model')}`}
          label="Print type"
          options={PRINT_TYPES}
          confirmLabel="Set print type"
          busy={busy}
          onCancel={closeDialog}
          onConfirm={async (value) => {
            const ok = await bulk(
              (ids) => ({ action: 'set_field', ids, field: 'print_type', value: value || null }),
              (k) => `Print type set on ${plural(k, 'model')}.`,
            )
            if (ok) closeDialog()
          }}
        />
      )}
      {pending?.kind === 'category' && (
        <CategoryDialog
          title={`Set category on ${plural(n, 'model')}`}
          busy={busy}
          onCancel={closeDialog}
          onConfirm={async (value) => {
            const ok = await bulk(
              (ids) => ({ action: 'set_field', ids, field: 'category', value }),
              (k) => `Category set on ${plural(k, 'model')}.`,
            )
            if (ok) closeDialog()
          }}
        />
      )}
      {pending?.kind === 'merge' && (
        <MergeDialog
          rows={[...selected.values()].sort((a, b) => a.id - b.id)}
          busy={busy}
          onCancel={closeDialog}
          onConfirm={async (into) => {
            const keep = selected.get(into)?.name ?? `#${into}`
            const ok = await bulk(
              (ids) =>
                !ids.includes(into)
                  ? `${keep} is no longer in this list.`
                  : ids.length < 2
                    ? 'Nothing left to merge into it.'
                    : { action: 'merge', ids: ids.filter((id) => id !== into), into_id: into },
              (k) => `Merged ${plural(k - 1, 'candidate')} into ${keep}.`,
            )
            if (ok) {
              setFocusedId(into)
              closeDialog()
            }
          }}
        />
      )}
      <Toast toast={toast} onDone={clearToast} />
    </>
  )
}

function TextDialog({
  title,
  label,
  options,
  creator = false,
  confirmLabel,
  busy,
  onCancel,
  onConfirm,
}: {
  title: string
  label: string
  options?: string[]
  creator?: boolean
  confirmLabel: string
  busy: boolean
  onCancel: () => void
  onConfirm: (value: string) => void
}) {
  const [value, setValue] = useState(options ? options[0] : '')
  return (
    <Dialog title={title} confirmLabel={confirmLabel} busy={busy} onCancel={onCancel} onConfirm={() => onConfirm(value.trim())}>
      {creator ? (
        <div className={styles.dialogField}>
          <span>{label}</span>
          <CreatorInput label={label} value={value} onChange={setValue} />
        </div>
      ) : (
        <label>
          {label}
          {options ? (
            <select value={value} onChange={(e) => setValue(e.target.value)}>
              {options.map((o) => (
                <option key={o} value={o}>
                  {o}
                </option>
              ))}
              <option value="">not set</option>
            </select>
          ) : (
            <input type="text" value={value} onChange={(e) => setValue(e.target.value)} />
          )}
        </label>
      )}
      <p className="muted">This overrides the suggestion and is kept on later regroups.</p>
    </Dialog>
  )
}

function CategoryDialog({
  title,
  busy,
  onCancel,
  onConfirm,
}: {
  title: string
  busy: boolean
  onCancel: () => void
  onConfirm: (ids: number[]) => void
}) {
  const [ids, setIds] = useState<number[]>([])
  return (
    <Dialog title={title} confirmLabel="Set category" busy={busy} onCancel={onCancel} onConfirm={() => onConfirm(ids)}>
      <CategoryPicker value={ids} onChange={setIds} />
      <p className="muted">This replaces their categories (none chosen clears them).</p>
    </Dialog>
  )
}

function MergeDialog({
  rows,
  busy,
  onCancel,
  onConfirm,
}: {
  rows: InboxRow[]
  busy: boolean
  onCancel: () => void
  onConfirm: (into: number) => void
}) {
  const [into, setInto] = useState(rows[0]?.id)
  return (
    <Dialog title={`Merge ${rows.length} candidates`} confirmLabel="Merge" busy={busy} onCancel={onCancel} onConfirm={() => onConfirm(into)}>
      <p>Keep which one? The others' files move into it, and they are marked ignored with a note.</p>
      <div className={styles.mergeList} role="radiogroup" aria-label="Merge into">
        {rows.map((r) => (
          <label key={r.id} className={styles.mergeOption}>
            <input type="radio" name="merge-into" checked={into === r.id} onChange={() => setInto(r.id)} />
            <span>
              <strong>{r.name}</strong>
              {r.files !== undefined && <span className="muted"> · {r.files} files · {r.prefix}</span>}
            </span>
          </label>
        ))}
      </div>
    </Dialog>
  )
}
