import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useMemo, useState } from 'react'
import { Link } from 'react-router'
import { api, unwrap, type SeedProposal } from '../api/client'
import Toast, { type ToastMessage } from '../components/Toast'
import styles from './Seed.module.css'

type Edit = Partial<{
  name: string
  status: 'proposed' | 'confirmed' | 'dropped' | 'merged'
  role: 'set' | 'group' | 'creature'
  parent_id: number | null
  merged_into_id: number
  add_spelling: string
}>

type Patch = (id: number, body: Edit) => void

const HIDDEN = new Set(['dropped', 'merged'])
const byName = (a: SeedProposal, b: SeedProposal) => a.name.localeCompare(b.name)
const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`

function counts(rows: SeedProposal[]) {
  const live = rows.filter((r) => !HIDDEN.has(r.status))
  return `${live.filter((r) => r.status === 'proposed').length} proposed · ${live.filter((r) => r.status === 'confirmed').length} confirmed`
}

interface TreeRow {
  row: SeedProposal
  depth: number
}

/** Rows in tree order. A row whose parent is not shown sits at the top level. */
function flatten(rows: SeedProposal[]): TreeRow[] {
  const ids = new Set(rows.map((r) => r.id))
  const kids = new Map<number | null, SeedProposal[]>()
  for (const r of rows) {
    const key = r.parent_id !== null && ids.has(r.parent_id) ? r.parent_id : null
    kids.set(key, [...(kids.get(key) ?? []), r])
  }
  const out: TreeRow[] = []
  const seen = new Set<number>()
  const walk = (parent: number | null, depth: number) => {
    for (const row of (kids.get(parent) ?? []).sort(byName)) {
      if (seen.has(row.id)) continue
      seen.add(row.id)
      out.push({ row, depth })
      walk(row.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

function descendants(rows: SeedProposal[], id: number): Set<number> {
  const out = new Set<number>()
  const stack = [id]
  while (stack.length) {
    const cur = stack.pop()
    for (const r of rows) {
      if (r.parent_id === cur && !out.has(r.id)) {
        out.add(r.id)
        stack.push(r.id)
      }
    }
  }
  return out
}

function InlineInput({ label, initial, onSave, onCancel }: { label: string; initial: string; onSave: (v: string) => void; onCancel: () => void }) {
  const [value, setValue] = useState(initial)
  const save = () => {
    if (value.trim()) onSave(value.trim())
    else onCancel()
  }
  return (
    <span className={styles.inline}>
      <input
        aria-label={label}
        value={value}
        autoFocus
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') save()
          if (e.key === 'Escape') onCancel()
        }}
      />
      <button type="button" onClick={save}>
        Save
      </button>
      <button type="button" onClick={onCancel}>
        Cancel
      </button>
    </span>
  )
}

function Row({
  row,
  depth,
  all,
  patch,
  busy,
}: {
  row: SeedProposal
  depth: number
  all: SeedProposal[]
  patch: Patch
  busy: boolean
}) {
  const [mode, setMode] = useState<'rename' | 'alias' | null>(null)
  const isCat = row.kind === 'category'
  const candidates = all.filter((r) => r.id !== row.id && !HIDDEN.has(r.status))
  const parents = isCat ? candidates.filter((r) => !descendants(all, row.id).has(r.id)) : []
  const close = () => setMode(null)
  const done = (body: Edit) => {
    patch(row.id, body)
    close()
  }

  return (
    <li
      className={`${styles.row} ${HIDDEN.has(row.status) ? styles.gone : ''}`}
      data-testid={`${isCat ? 'cat' : 'creator'}-${row.name}`}
      data-depth={depth}
      style={{ paddingLeft: `${0.5 + depth * 1.4}rem` }}
    >
      <div className={styles.main}>
        <input
          type="checkbox"
          aria-label={`Confirm ${row.name}`}
          checked={row.status === 'confirmed'}
          disabled={busy || HIDDEN.has(row.status)}
          onChange={(e) => patch(row.id, { status: e.target.checked ? 'confirmed' : 'proposed' })}
        />
        <strong className={styles.name}>{row.name}</strong>
        {isCat && row.role === 'group' && <span className={styles.badge}>group</span>}
        {!isCat && row.source && <span className={styles.badge}>{row.source}</span>}
        {row.status === 'dropped' && <span className={styles.badge}>dropped</span>}
        {row.status === 'merged' && <span className={styles.badge}>merged</span>}
        <span className={`muted ${styles.count}`}>
          {isCat ? plural(row.files ?? 0, 'file') : `${plural(row.folder_count, 'folder')} · ${plural(row.files ?? 0, 'file')}`}
        </span>
      </div>
      {!isCat && row.examples.length > 0 && (
        <div className={`muted ${styles.examples}`}>{row.examples.map((e) => `"${e}"`).join(', ')}</div>
      )}
      {!HIDDEN.has(row.status) && (
        <div className={styles.actions}>
          {mode === 'rename' ? (
            <InlineInput label="New name" initial={row.name} onSave={(name) => done({ name })} onCancel={close} />
          ) : mode === 'alias' ? (
            <InlineInput label="New alias" initial="" onSave={(add_spelling) => done({ add_spelling })} onCancel={close} />
          ) : (
            <>
              <button type="button" disabled={busy} onClick={() => setMode('rename')}>
                Rename
              </button>
              {isCat && (
                <>
                  <select
                    aria-label={`Move ${row.name} under`}
                    disabled={busy}
                    value=""
                    onChange={(e) => {
                      if (e.target.value !== '') patch(row.id, { parent_id: e.target.value === 'top' ? null : Number(e.target.value) })
                    }}
                  >
                    <option value="">Move under…</option>
                    <option value="top">Top level</option>
                    {parents.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                  {row.role !== 'group' && (
                    <button type="button" disabled={busy} onClick={() => patch(row.id, { role: 'group' })}>
                      Make group
                    </button>
                  )}
                  {row.role !== 'creature' && (
                    <button type="button" disabled={busy} onClick={() => patch(row.id, { role: 'creature' })}>
                      Make creature
                    </button>
                  )}
                </>
              )}
              {!isCat && (
                <button type="button" disabled={busy} onClick={() => setMode('alias')}>
                  Add alias
                </button>
              )}
              <select
                aria-label={`Merge ${row.name} into`}
                disabled={busy}
                value=""
                onChange={(e) => {
                  if (e.target.value !== '') patch(row.id, { merged_into_id: Number(e.target.value) })
                }}
              >
                <option value="">Merge into…</option>
                {candidates.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
              <button type="button" disabled={busy} onClick={() => patch(row.id, { status: 'dropped' })}>
                Drop
              </button>
            </>
          )}
        </div>
      )}
      {HIDDEN.has(row.status) && (
        <div className={styles.actions}>
          <button type="button" disabled={busy} onClick={() => patch(row.id, { status: 'proposed' })}>
            Restore
          </button>
        </div>
      )}
    </li>
  )
}

export default function Seed() {
  const queryClient = useQueryClient()
  const [toast, setToast] = useState<ToastMessage | null>(null)
  const clearToast = useCallback(() => setToast(null), [])
  const [showDropped, setShowDropped] = useState(false)
  const [busy, setBusy] = useState(false)

  const cats = useQuery({
    queryKey: ['seed', 'category'],
    queryFn: () => unwrap(api.GET('/api/seed/proposals', { params: { query: { kind: 'category' } } })),
  })
  const creators = useQuery({
    queryKey: ['seed', 'creator'],
    queryFn: () => unwrap(api.GET('/api/seed/proposals', { params: { query: { kind: 'creator' } } })),
  })
  const catRows = useMemo(() => cats.data ?? [], [cats.data])
  const creatorRows = useMemo(() => creators.data ?? [], [creators.data])
  const shownCats = catRows.filter((r) => showDropped || !HIDDEN.has(r.status))
  const shownCreators = creatorRows.filter((r) => showDropped || !HIDDEN.has(r.status)).sort(byName)
  const tree = useMemo(() => flatten(shownCats), [shownCats])

  const fail = (err: unknown) => setToast({ text: err instanceof Error ? err.message : String(err), error: true })
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['seed'] })

  const guarded = async (work: () => Promise<void>) => {
    setBusy(true)
    try {
      await work()
    } catch (err) {
      fail(err)
    } finally {
      await refresh()
      setBusy(false)
    }
  }

  const patch: Patch = (id, body) =>
    void guarded(async () => {
      await unwrap(api.PATCH('/api/seed/proposals/{proposal_id}', { params: { path: { proposal_id: id } }, body }))
    })

  const rescan = () =>
    void guarded(async () => {
      const r = await unwrap(api.POST('/api/seed/scan'))
      setToast({
        text: `Re-scanned. Categories: ${r.categories.new} new, ${r.categories.kept} kept. Creators: ${r.creators.new} new, ${r.creators.kept} kept.`,
      })
    })

  const confirmAll = () =>
    void guarded(async () => {
      const todo = [...tree.map((t) => t.row), ...shownCreators].filter((r) => r.status === 'proposed')
      for (const r of todo) {
        await unwrap(api.PATCH('/api/seed/proposals/{proposal_id}', { params: { path: { proposal_id: r.id } }, body: { status: 'confirmed' } }))
      }
      setToast({ text: todo.length ? `Confirmed ${plural(todo.length, 'entry', 'entries')}.` : 'Nothing to confirm.' })
    })

  const apply = () =>
    void guarded(async () => {
      const r = await unwrap(api.POST('/api/seed/apply'))
      const w = r.withdrawn
      setToast({
        text:
          `Applied: ${r.categories.created} categories created, ${r.categories.updated} updated; ` +
          `${r.creators.created} creators created, ${r.creators.linked} linked, ${r.creators.aliases} aliases; ` +
          `${w.categories + w.aliases + w.rules} withdrawn.`,
      })
    })

  const loadError = cats.error ?? creators.error

  return (
    <>
      <div className={styles.titleRow}>
        <h1>Seed from the curated folder</h1>
        <Link to="/inbox">Back to Inbox</Link>
        <span className={styles.spacer} />
        <label className={styles.toggle}>
          <input type="checkbox" checked={showDropped} onChange={(e) => setShowDropped(e.target.checked)} />
          Show dropped
        </label>
        <button type="button" disabled={busy} onClick={rescan}>
          Re-scan
        </button>
        <button type="button" disabled={busy} onClick={confirmAll}>
          Confirm all shown
        </button>
        <button type="button" className={styles.primary} disabled={busy} onClick={apply}>
          Apply confirmed
        </button>
      </div>
      {loadError && <p role="alert">{loadError instanceof Error ? loadError.message : 'Could not load the proposals.'}</p>}
      <div className={styles.columns}>
        <section aria-label="Categories">
          <h2>{`Categories (${counts(catRows)})`}</h2>
          {cats.data && tree.length === 0 && <p className="muted">No categories to show. Try Re-scan.</p>}
          <ul className={styles.list}>
            {tree.map(({ row, depth }) => (
              <Row key={row.id} row={row} depth={depth} all={catRows} patch={patch} busy={busy} />
            ))}
          </ul>
        </section>
        <section aria-label="Creators">
          <h2>{`Creators (${counts(creatorRows)})`}</h2>
          {creators.data && shownCreators.length === 0 && <p className="muted">No creators to show. Try Re-scan.</p>}
          <ul className={styles.list}>
            {shownCreators.map((row) => (
              <Row key={row.id} row={row} depth={0} all={creatorRows} patch={patch} busy={busy} />
            ))}
          </ul>
        </section>
      </div>
      <Toast toast={toast} onDone={clearToast} />
    </>
  )
}
