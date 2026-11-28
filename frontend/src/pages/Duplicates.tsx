import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useSearchParams } from 'react-router'
import { api } from '../api/client'
import GroupsTable, { type SortKey } from '../components/GroupsTable'
import tableStyles from '../components/Table.module.css'
import { formatBytes } from '../format'
import styles from './Duplicates.module.css'

const PAGE_SIZE = 100
const KINDS = ['mesh', 'slicer_project', 'sliced', 'archive', 'image', 'doc', 'other']
const MB = 1024 * 1024
const SORT_KEYS: readonly SortKey[] = ['wasted', 'size', 'count']

async function unwrap<T>(p: Promise<{ data?: T; error?: unknown }>): Promise<T> {
  const { data, error } = await p
  if (data === undefined) throw new Error(`Request failed: ${JSON.stringify(error)}`)
  return data
}

export default function Duplicates() {
  const [params, setParams] = useSearchParams()
  const root = params.get('root') ?? ''
  const kind = params.get('kind') ?? ''
  const minMb = params.get('min_mb') ?? ''
  const pair = params.get('pair') ?? ''
  const rawSort = params.get('sort')
  const sort: SortKey = SORT_KEYS.includes(rawSort as SortKey) ? (rawSort as SortKey) : 'wasted'
  const page = Math.max(1, Number(params.get('page') ?? '1') || 1)

  // Changing any filter resets to page 1; empty values are dropped from the URL.
  const update = (changes: Record<string, string>, keepPage = false) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v)
      else next.delete(k)
    }
    if (!keepPage) next.delete('page')
    setParams(next)
  }

  const [pairA, pairB] = pair ? [pair.slice(0, pair.indexOf('|')), pair.slice(pair.indexOf('|') + 1)] : [undefined, undefined]
  const minSize = minMb ? Math.round(Number(minMb) * MB) : 0

  const summary = useQuery({ queryKey: ['dupes', 'summary'], queryFn: () => unwrap(api.GET('/api/dupes/summary')) })
  const roots = useQuery({ queryKey: ['roots'], queryFn: () => unwrap(api.GET('/api/roots')) })
  const pairs = useQuery({
    queryKey: ['dupes', 'folder-pairs'],
    queryFn: () => unwrap(api.GET('/api/dupes/folder-pairs', { params: { query: { limit: 50 } } })),
  })
  const groups = useQuery({
    queryKey: ['dupes', 'groups', { root, kind, minSize, pair, sort, page }],
    placeholderData: keepPreviousData,
    queryFn: () =>
      unwrap(
        api.GET('/api/dupes/groups', {
          params: {
            query: {
              root: root || undefined,
              kind: kind || undefined,
              min_size: minSize || undefined,
              pair_a: pairA,
              pair_b: pairB,
              sort,
              offset: (page - 1) * PAGE_SIZE,
              limit: PAGE_SIZE,
            },
          },
        }),
      ),
  })

  const s = summary.data
  const total = groups.data?.total ?? 0
  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const firstShown = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1
  const lastShown = Math.min(total, page * PAGE_SIZE)
  const filtered = Boolean(root || kind || minMb || pair)

  return (
    <>
      <h1>Duplicates</h1>

      <section className={styles.tiles} aria-label="Summary">
        <Tile label="Duplicate groups" value={s ? s.groups.toLocaleString() : '…'} />
        <Tile label="Extra copies" value={s ? s.extra_copies.toLocaleString() : '…'} />
        <Tile label="Wasted space" value={s ? formatBytes(s.wasted_bytes) : '…'} />
        <Tile label="Extra copies in leftover areas" value={s ? s.leftover_only_extra_copies.toLocaleString() : '…'} />
        <Tile label="Unhashed candidates" value={s ? s.unhashed_candidates.toLocaleString() : '…'} />
      </section>

      <section className={styles.filters} aria-label="Filters">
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
          Kind
          <select value={kind} onChange={(e) => update({ kind: e.target.value })}>
            <option value="">All kinds</option>
            {KINDS.map((k) => (
              <option key={k} value={k}>
                {k}
              </option>
            ))}
          </select>
        </label>
        <label>
          Min size (MB)
          <input
            type="number"
            min="0"
            step="any"
            value={minMb}
            onChange={(e) => update({ min_mb: e.target.value })}
            className={styles.minSize}
          />
        </label>
        <label>
          Folder pair
          <select value={pair} onChange={(e) => update({ pair: e.target.value })} className={styles.pairSelect}>
            <option value="">All folder pairs</option>
            {pairs.data?.map((p) => (
              <option key={`${p.a}|${p.b}`} value={`${p.a}|${p.b}`}>
                {`${p.a}  ↔  ${p.b}  (${p.groups} groups, ${formatBytes(p.wasted_bytes)})`}
              </option>
            ))}
          </select>
        </label>
        {filtered && (
          <button type="button" onClick={() => setParams(new URLSearchParams())}>
            Clear filters
          </button>
        )}
        <a className={styles.csv} href="/api/dupes/export.csv" download>
          Download CSV
        </a>
      </section>

      {groups.isError && <div className={tableStyles.empty}>Could not load duplicates. Is the Haversack server running?</div>}
      {groups.isPending && <div className={tableStyles.empty}>Loading…</div>}
      {groups.data && total === 0 && (
        <div className={tableStyles.empty}>
          {filtered
            ? 'No duplicate groups match these filters.'
            : 'No duplicates found yet — run a scan from Sources.'}
        </div>
      )}
      {groups.data && total > 0 && (
        <>
          <GroupsTable groups={groups.data.items} sort={sort} onSort={(key) => update({ sort: key === 'wasted' ? '' : key })} />
          <div className={styles.pager}>
            <span className="muted">
              Showing {firstShown.toLocaleString()}–{lastShown.toLocaleString()} of {total.toLocaleString()} groups
            </span>
            <span>
              <button type="button" disabled={page <= 1} onClick={() => update({ page: String(page - 1) }, true)}>
                Previous
              </button>{' '}
              <span className="muted">
                Page {page} of {pageCount}
              </span>{' '}
              <button type="button" disabled={page >= pageCount} onClick={() => update({ page: String(page + 1) }, true)}>
                Next
              </button>
            </span>
          </div>
        </>
      )}
    </>
  )
}

function Tile({ label, value }: { label: string; value: string }) {
  return (
    <div className={styles.tile}>
      <div className={styles.tileValue}>{value}</div>
      <div className={styles.tileLabel}>{label}</div>
    </div>
  )
}
