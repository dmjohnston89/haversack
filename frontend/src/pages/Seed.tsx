import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useMemo, useState } from 'react'
import { Link } from 'react-router'
import { api, unwrap, type SeedProposal } from '../api/client'
import { PickerList, type PickerOption } from '../components/CategoryPicker'
import Toast, { type ToastMessage } from '../components/Toast'
import styles from './Seed.module.css'

type Edit = Partial<{
  name: string
  status: 'proposed' | 'confirmed' | 'dropped' | 'merged'
  role: 'set' | 'group' | 'creature'
  parent_id: number | null
  merged_into_id: number
  add_spelling: string
  add_keyword: string
  remove_keyword: string
}>

type Patch = (id: number, body: Edit) => void

const HIDDEN = new Set(['dropped', 'merged'])
const INDENT = 1.4 // rem per tree level
const byName = (a: SeedProposal, b: SeedProposal) => a.name.localeCompare(b.name)
function pathOf(rows: SeedProposal[], id: number): string {
  const byId = new Map(rows.map((r) => [r.id, r]))
  const names: string[] = []
  let cur = byId.get(id)
  for (let n = 0; cur && n < 50; n++) {
    names.unshift(cur.name)
    cur = cur.parent_id === null ? undefined : byId.get(cur.parent_id)
  }
  return names.join(' › ')
}
const plural = (n: number, one: string, many = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : many}`

function counts(rows: SeedProposal[]) {
  const live = rows.filter((r) => !HIDDEN.has(r.status))
  return `${live.filter((r) => r.status === 'proposed').length} proposed · ${live.filter((r) => r.status === 'confirmed').length} confirmed`
}

interface TreeRow {
  row: SeedProposal
  depth: number
  kids: number
}

/** Rows in tree order. A row whose parent is not shown sits at the top level; a collapsed row's
 * children are left out. */
function flatten(rows: SeedProposal[], collapsed: Set<number> = new Set()): TreeRow[] {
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
      out.push({ row, depth, kids: kids.get(row.id)?.length ?? 0 })
      if (!collapsed.has(row.id)) walk(row.id, depth + 1)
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

function FolderItem({
  folder,
  options,
  patch,
  busy,
  where,
}: {
  folder: SeedProposal
  options: PickerOption[]
  patch: Patch
  busy: boolean
  where?: string
}) {
  const [open, setOpen] = useState(false)
  return (
    <li className={styles.folder} data-testid={`folder-${folder.key}`}>
      <span className={styles.name}>{folder.key}</span>
      {folder.remap && <span className={styles.badge}>{`needs re-map (was ${folder.remap})`}</span>}
      {where !== undefined && <span className={`muted ${styles.where}`}>{`→ ${where}`}</span>}
      <span className={`muted ${styles.count}`}>{plural(folder.files ?? 0, 'file')}</span>
      <button type="button" disabled={busy} aria-expanded={open} onClick={() => setOpen(!open)}>
        Map to…
      </button>
      {open && (
        <PickerList
          options={options.filter((o) => o.id !== folder.parent_id)}
          value={[]}
          onChange={(ids) => {
            if (ids.length) {
              patch(folder.id, { parent_id: ids[ids.length - 1] })
              setOpen(false)
            }
          }}
        />
      )}
    </li>
  )
}

function Row({
  row,
  depth,
  all,
  patch,
  busy,
  folders = [],
  options = [],
  kids = 0,
  open = true,
  onToggle,
}: {
  row: SeedProposal
  depth: number
  kids?: number
  open?: boolean
  onToggle?: () => void
  all: SeedProposal[]
  patch: Patch
  busy: boolean
  folders?: SeedProposal[]
  options?: PickerOption[]
}) {
  const [mode, setMode] = useState<'rename' | 'alias' | 'keyword' | null>(null)
  const [showFolders, setShowFolders] = useState(false)
  const [editing, setEditing] = useState(false)
  const isCat = row.kind === 'category'
  const details = !isCat || editing // a category shows one line until Edit is clicked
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
      style={{ paddingLeft: `${0.5 + depth * INDENT}rem`, ['--rails' as string]: `${depth * INDENT}rem` }}
    >
      <div className={styles.main}>
        {isCat &&
          (kids > 0 ? (
            <button
              type="button"
              className={styles.twisty}
              aria-expanded={open}
              aria-label={`${open ? 'Collapse' : 'Expand'} ${row.name}`}
              onClick={onToggle}
            >
              {open ? '▾' : '▸'}
            </button>
          ) : (
            <span className={styles.twisty} aria-hidden="true" />
          ))}
        <input
          type="checkbox"
          aria-label={`Confirm ${row.name}`}
          checked={row.status === 'confirmed'}
          disabled={busy || HIDDEN.has(row.status)}
          onChange={(e) => patch(row.id, { status: e.target.checked ? 'confirmed' : 'proposed' })}
        />
        <strong className={styles.name}>{row.name}</strong>
        {isCat && row.role === 'group' && <span className={styles.badge}>group</span>}
        {isCat && kids > 0 && <span className={`muted ${styles.kids}`}>{`${kids} inside`}</span>}
        {isCat && row.keywords.length > 0 && <span className={`muted ${styles.kids}`}>{plural(row.keywords.length, 'keyword')}</span>}
        {!isCat && row.source && <span className={styles.badge}>{row.source}</span>}
        {row.status === 'dropped' && <span className={styles.badge}>dropped</span>}
        {row.status === 'merged' && <span className={styles.badge}>merged</span>}
        <span className={`muted ${styles.count}`}>
          {isCat ? plural(row.files ?? 0, 'file') : `${plural(row.folder_count, 'folder')} · ${plural(row.files ?? 0, 'file')}`}
        </span>
        {isCat && (
          <button type="button" aria-expanded={showFolders} disabled={folders.length === 0} onClick={() => setShowFolders(!showFolders)}>
            {plural(folders.length, 'folder')}
          </button>
        )}
        {isCat && !HIDDEN.has(row.status) && (
          <button type="button" aria-expanded={editing} aria-label={`Edit ${row.name}`} onClick={() => setEditing(!editing)}>
            {editing ? 'Done' : 'Edit'}
          </button>
        )}
      </div>
      {isCat && editing && depth > 0 && row.parent_id !== null && (
        <div className={`muted ${styles.trail}`}>{`in ${pathOf(all, row.parent_id)}`}</div>
      )}
      {isCat && editing && row.keywords.length > 0 && (
        <div className={styles.chips}>
          {row.keywords.map((k) => (
            <span key={k} className={styles.chip}>
              {k}
              <button type="button" aria-label={`Remove keyword ${k}`} disabled={busy} onClick={() => patch(row.id, { remove_keyword: k })}>
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      {isCat && showFolders && (
        <ul className={styles.folders}>
          {folders.map((f) => (
            <FolderItem key={f.id} folder={f} options={options} patch={patch} busy={busy} />
          ))}
        </ul>
      )}
      {!isCat && row.examples.length > 0 && (
        <div className={`muted ${styles.examples}`}>{row.examples.map((e) => `"${e}"`).join(', ')}</div>
      )}
      {details && !HIDDEN.has(row.status) && (
        <div className={styles.actions}>
          {mode === 'rename' ? (
            <InlineInput label="New name" initial={row.name} onSave={(name) => done({ name })} onCancel={close} />
          ) : mode === 'alias' ? (
            <InlineInput label="New alias" initial="" onSave={(add_spelling) => done({ add_spelling })} onCancel={close} />
          ) : mode === 'keyword' ? (
            <InlineInput label="New keyword" initial="" onSave={(add_keyword) => done({ add_keyword })} onCancel={close} />
          ) : (
            <>
              <button type="button" disabled={busy} onClick={() => setMode('rename')}>
                Rename
              </button>
              {isCat && (
                <button type="button" disabled={busy} onClick={() => setMode('keyword')}>
                  Keywords…
                </button>
              )}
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
  const folders = useQuery({
    queryKey: ['seed', 'folder'],
    queryFn: () => unwrap(api.GET('/api/seed/proposals', { params: { query: { kind: 'folder' } } })),
  })
  const folderRows = useMemo(() => folders.data ?? [], [folders.data])
  const catRows = useMemo(() => cats.data ?? [], [cats.data])
  const creatorRows = useMemo(() => creators.data ?? [], [creators.data])
  const shownCats = catRows.filter((r) => showDropped || !HIDDEN.has(r.status))
  const shownCreators = creatorRows.filter((r) => showDropped || !HIDDEN.has(r.status)).sort(byName)
  const [collapsed, setCollapsed] = useState<Set<number>>(new Set())
  const [query, setQuery] = useState('')
  const q = query.trim().toLowerCase()
  const tree = useMemo(() => flatten(shownCats), [shownCats])
  const visible = useMemo(() => flatten(shownCats, collapsed), [shownCats, collapsed])
  const toggle = (id: number) =>
    setCollapsed((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  const collapseAll = () => setCollapsed(new Set(tree.filter((t) => t.kids > 0).map((t) => t.row.id)))
  const options = useMemo<PickerOption[]>(
    () =>
      catRows
        .filter((r) => !HIDDEN.has(r.status))
        .map((r) => ({ id: r.id, path: pathOf(catRows, r.id) }))
        .sort((a, b) => a.path.localeCompare(b.path)),
    [catRows],
  )
  // A folder shows under the category it maps to (a merged one's target); one with none, or whose category
  // was dropped (it needs a re-map), shows under Unsorted.
  const unsorted = useMemo(
    () => folderRows.filter((f) => (f.mapped_to ?? null) === null).sort((a, b) => a.key.localeCompare(b.key)),
    [folderRows],
  )
  const mappedTo = useMemo(() => {
    const m = new Map<number, SeedProposal[]>()
    for (const f of folderRows) {
      const to = f.mapped_to ?? null
      if (to !== null) m.set(to, [...(m.get(to) ?? []), f])
    }
    return m
  }, [folderRows])

  const pathById = useMemo(() => new Map(options.map((o) => [o.id, o.path])), [options])
  const foundFolders = useMemo(
    () => (q ? folderRows.filter((f) => f.key.toLowerCase().includes(q)).sort((a, b) => a.key.localeCompare(b.key)) : []),
    [folderRows, q],
  )
  const foundCats = useMemo(() => (q ? options.filter((o) => o.path.toLowerCase().includes(q)) : []), [options, q])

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
        text: `Re-scanned. Categories: ${r.categories.new} new, ${r.categories.kept} kept. Creators: ${r.creators.new} new, ${r.creators.kept} kept. Folders: ${r.folders.mapped} mapped, ${r.folders.unsorted} unsorted.`,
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

  const loadError = cats.error ?? creators.error ?? folders.error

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
          <div className={styles.sectionHead}>
            <h2>{`Categories (${counts(catRows)})`}</h2>
            <button type="button" onClick={() => setCollapsed(new Set())}>
              Expand all
            </button>
            <button type="button" onClick={collapseAll}>
              Collapse all
            </button>
          </div>
          <input
            type="search"
            className={styles.search}
            aria-label="Find a folder or category"
            placeholder="Find a folder or category…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {q && (
            <div className={styles.results} role="region" aria-label="Search results">
              {foundFolders.length + foundCats.length === 0 && <p className="muted">Nothing matches.</p>}
              {foundCats.length > 0 && (
                <ul className={styles.catHits}>
                  {foundCats.map((o) => (
                    <li key={o.id}>{o.path}</li>
                  ))}
                </ul>
              )}
              {foundFolders.length > 0 && (
                <ul className={styles.folders}>
                  {foundFolders.map((f) => (
                    <FolderItem
                      key={f.id}
                      folder={f}
                      options={options}
                      patch={patch}
                      busy={busy}
                      where={f.mapped_to != null ? (pathById.get(f.mapped_to) ?? '?') : 'Unsorted'}
                    />
                  ))}
                </ul>
              )}
            </div>
          )}
          {unsorted.length > 0 && (
            <div className={styles.unsorted} role="region" aria-label="Unsorted">
              <h3>{`Unsorted (${unsorted.length})`}</h3>
              <ul className={styles.folders}>
                {unsorted.map((f) => (
                  <FolderItem key={f.id} folder={f} options={options} patch={patch} busy={busy} />
                ))}
              </ul>
            </div>
          )}
          {cats.data && tree.length === 0 && <p className="muted">No categories to show. Try Re-scan.</p>}
          <ul className={styles.list}>
            {visible.map(({ row, depth, kids }) => (
              <Row
                key={row.id}
                row={row}
                depth={depth}
                kids={kids}
                open={!collapsed.has(row.id)}
                onToggle={() => toggle(row.id)}
                all={catRows}
                patch={patch}
                busy={busy}
                folders={mappedTo.get(row.id)}
                options={options}
              />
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
