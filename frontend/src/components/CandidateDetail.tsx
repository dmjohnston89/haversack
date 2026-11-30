import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import {
  api,
  postInboxAction,
  unwrap,
  type InboxDetail,
  type InboxVariant,
  type Segment,
  type Suggestion,
} from '../api/client'
import { chipLabel, formatBytes } from '../format'
import styles from './CandidateDetail.module.css'
import CategoryPicker, { useCategories } from './CategoryPicker'
import CreatorInput from './CreatorInput'
import Dialog from './Dialog'
import { ConfidenceBar, SupportChip, Thumb } from './InboxBits'

/** Runs a write, then refreshes the inbox and shows `done` (or the error) as a toast. */
export type Run = (fn: () => Promise<unknown>, done: string | ((result: unknown) => string)) => Promise<boolean>

const PRINT_TYPES = ['resin', 'fdm', 'either']
const SUPPORTS = ['presupported', 'unsupported', 'unknown']
const EDITABLE = ['name', 'creator', 'release', 'print_type'] as const
type Editable = (typeof EDITABLE)[number]
const LABELS: Record<string, string> = {
  name: 'Name',
  creator: 'Creator',
  release: 'Release',
  print_type: 'Print type',
  category: 'Category',
  thumbnail: 'Thumbnail',
  purchased: 'Purchased',
  tags: 'Tags',
  add_files: 'Add files',
}
const KIND_HELP: Record<string, string> = {
  noise: 'ignored when naming',
  bucket: 'a grouping folder, not part of the name',
  creator: 'read as the creator',
  release: 'read as a release',
  name: 'part of the name',
  part: 'a part name',
}

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

function display(value: unknown): string {
  if (value === null || value === undefined || value === '') return ''
  if (typeof value === 'object' && !Array.isArray(value) && 'title' in (value as object)) {
    const r = value as { title: string; date?: string | null }
    return r.date ? `${r.title} (${r.date})` : r.title
  }
  if (Array.isArray(value)) return value.join(', ')
  return String(value)
}

function current(d: InboxDetail, field: Editable): unknown {
  return d[field]
}

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

export default function CandidateDetail({ modelId, run, busy }: { modelId: number; run: Run; busy: boolean }) {
  const q = useQuery({
    queryKey: ['inbox', 'detail', modelId],
    queryFn: () => unwrap(api.GET('/api/inbox/{model_id}', { params: { path: { model_id: modelId } } })),
  })

  if (q.isError) return <p className={styles.state}>Could not load this candidate.</p>
  if (!q.data) return <p className={styles.state}>Loading…</p>
  return <Detail key={modelId} d={q.data} run={run} busy={busy} />
}

function Detail({ d, run, busy }: { d: InboxDetail; run: Run; busy: boolean }) {
  const pending = d.suggestions.filter((s) => s.status === 'pending')
  const byField = new Map(pending.map((s) => [s.field, s]))
  const thumb = d.thumbnail_file_id ?? (typeof byField.get('thumbnail')?.value === 'number' ? (byField.get('thumbnail')!.value as number) : null)
  const others = pending.filter((s) => !(EDITABLE as readonly string[]).includes(s.field) && s.field !== 'add_files' && s.field !== 'category')
  const addFiles = byField.get('add_files')
  const isCandidate = d.status === 'candidate'
  const fileCount = d.variants.reduce((n, v) => n + v.files.length, 0)
  const [mergeOpen, setMergeOpen] = useState(false)

  return (
    <div className={styles.detail}>
      <div className={styles.head}>
        <Thumb fileId={thumb} size="large" />
        <div className={styles.headText}>
          <h2 className={styles.title}>{d.name}</h2>
          <div className={styles.meta}>
            <span className={`${styles.status} ${styles[d.status]}`}>{d.status}</span>
            <ConfidenceBar value={d.confidence} />
            <span className="muted">
              {fileCount} file{fileCount === 1 ? '' : 's'} · {d.variants.length} variant{d.variants.length === 1 ? '' : 's'}
            </span>
          </div>
          {isCandidate && (
            <div className={styles.headActions}>
              <button
                type="button"
                className={styles.primary}
                disabled={busy}
                onClick={() => run(() => postInboxAction({ action: 'accept', ids: [d.id] }), `Accepted ${d.name}.`)}
              >
                Accept candidate
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => run(() => postInboxAction({ action: 'ignore', ids: [d.id] }), `Ignored ${d.name}.`)}
              >
                Ignore candidate
              </button>
              <button type="button" disabled={busy} onClick={() => setMergeOpen(true)}>
                Merge into accepted…
              </button>
            </div>
          )}
          {mergeOpen && <MergeIntoAccepted d={d} run={run} busy={busy} onClose={() => setMergeOpen(false)} />}
        </div>
      </div>

      {addFiles && d.status === 'accepted' && (
        <div className={styles.banner}>
          <span>
            {`Add ${plural((addFiles.value as { file_ids?: number[] } | null)?.file_ids?.length ?? 0, 'file')} to accepted model ${d.name}`}
          </span>
          <span className={styles.bannerActions}>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                run(() => postInboxAction({ action: 'accept_add_files', ids: [], suggestion_id: addFiles.id }), 'Files added.')
              }
            >
              Accept
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() =>
                run(
                  () => postInboxAction({ action: 'reject_add_files', ids: [], suggestion_id: addFiles.id }),
                  'Suggestion dismissed.',
                )
              }
            >
              Dismiss
            </button>
          </span>
        </div>
      )}

      <section aria-label="Fields" className={styles.section}>
        <h3>Fields</h3>
        {EDITABLE.map((f) => (
          <FieldRow key={f} d={d} field={f} suggestion={byField.get(f)} run={run} busy={busy} />
        ))}
        <CategoryRow d={d} suggestion={byField.get('category')} run={run} busy={busy} />
        {others.map((s) => (
          <div key={s.id} className={styles.field}>
            <div className={styles.fieldLine}>
              <span className={styles.fieldLabel}>{LABELS[s.field] ?? s.field}</span>
              <span className={styles.suggested}>
                {s.field === 'thumbnail' ? `image #${display(s.value)}` : display(s.value)}
              </span>
            </div>
            <Why s={s} />
          </div>
        ))}
      </section>

      <Segments segments={d.segments} run={run} />

      <FileTree d={d} run={run} busy={busy} />
    </div>
  )
}

function Why({ s }: { s: Suggestion }) {
  return (
    <div className={styles.why}>
      <span className={styles.whyLabel}>why</span>
      <span>{s.explanation ?? 'No explanation recorded.'}</span>
      {s.confidence !== null && <span className={styles.whyConf}>{Math.round(s.confidence * 100)}%</span>}
    </div>
  )
}

function FieldRow({
  d,
  field,
  suggestion,
  run,
  busy,
}: {
  d: InboxDetail
  field: Editable
  suggestion?: Suggestion
  run: Run
  busy: boolean
}) {
  const value = current(d, field)
  const pinned = d.pinned_fields.includes(field)
  const [editing, setEditing] = useState(false)
  const shown = display(value)
  const sugText = suggestion ? display(suggestion.value) : ''

  return (
    <div className={styles.field}>
      <div className={styles.fieldLine}>
        <span className={styles.fieldLabel}>{LABELS[field]}</span>
        {shown ? (
          <span className={styles.value}>{shown}</span>
        ) : sugText ? (
          <span className={styles.suggested} title="Suggested; applied when you accept">
            {sugText}
          </span>
        ) : (
          <span className="muted">not set</span>
        )}
        {pinned && <span className={styles.pinned}>set by you</span>}
        {!editing && (
          <button type="button" className={styles.edit} onClick={() => setEditing(true)} aria-label={`Edit ${LABELS[field]}`}>
            Edit
          </button>
        )}
      </div>
      {suggestion && (
        <>
          {shown && sugText && shown !== sugText && <div className={styles.alt}>Suggested: {sugText}</div>}
          <Why s={suggestion} />
        </>
      )}
      {editing && (
        <FieldEditor
          d={d}
          field={field}
          initial={field === 'release' ? ((value as { title?: string } | null)?.title ?? sugText) : shown || sugText}
          onClose={() => setEditing(false)}
          run={run}
          busy={busy}
        />
      )}
    </div>
  )
}

function CategoryRow({ d, suggestion, run, busy }: { d: InboxDetail; suggestion?: Suggestion; run: Run; busy: boolean }) {
  const cats = useCategories()
  const [editing, setEditing] = useState(false)
  const paths = new Map((cats.data ?? []).map((c) => [c.id, c.path]))
  const suggestedIds = Array.isArray(suggestion?.value) ? (suggestion.value as number[]) : []
  const suggested = suggestedIds.map((id) => paths.get(id)).filter((p): p is string => Boolean(p))
  const [chosen, setChosen] = useState<number[]>([])
  const start = () => {
    setChosen(d.categories.length ? d.categories.map((c) => c.id) : suggestedIds.filter((id) => paths.has(id)))
    setEditing(true)
  }
  return (
    <div className={styles.field}>
      <div className={styles.fieldLine}>
        <span className={styles.fieldLabel}>{LABELS.category}</span>
        {d.categories.length > 0 ? (
          <span className={styles.chips}>
            {d.categories.map((c) => (
              <span key={c.id} className={styles.catChip}>
                {c.path}
              </span>
            ))}
          </span>
        ) : suggested.length > 0 ? (
          <span className={styles.suggested} title="Suggested; applied when you accept">
            {suggested.join('; ')}
          </span>
        ) : (
          <span className="muted">not set</span>
        )}
        {!editing && (
          <button type="button" className={styles.edit} onClick={start} aria-label="Edit Category">
            Edit
          </button>
        )}
      </div>
      {suggestion && <Why s={suggestion} />}
      {editing && (
        <form
          className={styles.editor}
          onSubmit={(e) => {
            e.preventDefault()
            void run(
              () => postInboxAction({ action: 'set_field', ids: [d.id], field: 'category', value: chosen }),
              'Category updated.',
            ).then((ok) => ok && setEditing(false))
          }}
        >
          <CategoryPicker value={chosen} onChange={setChosen} />
          <div className={styles.editorActions}>
            <button type="submit" className={styles.primary} disabled={busy}>
              Save
            </button>
            <button type="button" onClick={() => setEditing(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </div>
  )
}

function aliasSegment(segments: Segment[]): Segment | undefined {
  return segments.find((s) => s.kind === 'creator') ?? segments.find((s) => s.kind !== 'noise')
}

function FieldEditor({
  d,
  field,
  initial,
  onClose,
  run,
  busy,
}: {
  d: InboxDetail
  field: Editable
  initial: string
  onClose: () => void
  run: Run
  busy: boolean
}) {
  const [text, setText] = useState(initial)
  const [alias, setAlias] = useState(false)
  const keyed = d.segments.filter((s) => s.key)
  const [segKey, setSegKey] = useState(aliasSegment(keyed)?.key ?? '')
  const seg = keyed.find((s) => s.key === segKey)
  const creator = useDebounced(text.trim())
  const preview = useQuery({
    queryKey: ['inbox', 'preview', 'alias', segKey, creator],
    enabled: field === 'creator' && Boolean(segKey && creator),
    queryFn: () =>
      unwrap(
        api.GET('/api/inbox/learn/preview', { params: { query: { type: 'alias', segment_key: segKey, creator } } }),
      ),
  })

  const save = async () => {
    const value = field === 'print_type' ? text || null : text.trim() || null
    const setField = () => postInboxAction({ action: 'set_field', ids: [d.id], field, value })
    const ok =
      field === 'creator' && alias && seg && value
        ? await run(async () => {
            const learned = await unwrap(
              api.POST('/api/inbox/learn', { body: { type: 'alias', segment_key: seg.key, creator: value as string } }),
            )
            await setField()
            return learned
          }, (r) => `Creator set; alias "${seg.display}" added (${plural((r as { affected: number }).affected, 'candidate')} updated).`)
        : await run(setField, `${LABELS[field]} updated.`)
    if (ok) onClose()
  }

  return (
    <form
      className={styles.editor}
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      {field === 'print_type' ? (
        <select aria-label={LABELS[field]} value={text} onChange={(e) => setText(e.target.value)}>
          <option value="">not set</option>
          {PRINT_TYPES.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      ) : field === 'creator' ? (
        <CreatorInput label={LABELS[field]} value={text} onChange={setText} />
      ) : (
        <input aria-label={LABELS[field]} type="text" value={text} onChange={(e) => setText(e.target.value)} />
      )}
      {field === 'creator' && keyed.length > 0 && (
        <div className={styles.aliasRow}>
          <label>
            <input
              type="checkbox"
              aria-label={`Also add alias ${seg?.display ?? ''}`}
              checked={alias}
              onChange={(e) => setAlias(e.target.checked)}
            />{' '}
            also add alias
          </label>
          <select aria-label="Alias segment" value={segKey} onChange={(e) => setSegKey(e.target.value)}>
            {keyed.map((s) => (
              <option key={s.key} value={s.key}>
                {s.display}
              </option>
            ))}
          </select>
          <span className="muted">
            {creator ? `(affects ${preview.data ? preview.data.affected : '…'} pending)` : '(type a creator)'}
          </span>
        </div>
      )}
      <div className={styles.editorActions}>
        <button type="submit" className={styles.primary} disabled={busy}>
          Save
        </button>
        <button type="button" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  )
}

function Segments({ segments, run }: { segments: Segment[]; run: Run }) {
  const [menu, setMenu] = useState<number | null>(null)
  const [learn, setLearn] = useState<{ seg: Segment; kind: 'noise' | 'bucket' } | null>(null)

  useEffect(() => {
    if (menu === null) return
    const close = (e: KeyboardEvent) => e.key === 'Escape' && setMenu(null)
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [menu])

  if (segments.length === 0) return null
  return (
    <section aria-label="Path segments" className={styles.section}>
      <h3>Path segments</h3>
      <p className={styles.hint}>How each folder in the path was read. Click one to teach Haversack.</p>
      <div className={styles.segments}>
        {segments.map((s, i) => (
          <span key={i} className={styles.segWrap}>
            <button
              type="button"
              className={`${styles.segment} ${styles['seg_' + s.kind] ?? ''}`}
              aria-haspopup="menu"
              aria-expanded={menu === i}
              aria-label={`Segment ${s.display} (${s.role})`}
              title={KIND_HELP[s.role] ?? s.role}
              disabled={!s.key}
              onClick={() => setMenu(menu === i ? null : i)}
            >
              {s.display}
              <span className={styles.segKind}>{s.role}</span>
            </button>
            {menu === i && (
              <span role="menu" className={styles.menu}>
                {(['noise', 'bucket'] as const).map((kind) => (
                  <button
                    key={kind}
                    type="button"
                    role="menuitem"
                    onClick={() => {
                      setMenu(null)
                      setLearn({ seg: s, kind })
                    }}
                  >
                    Treat as {kind}
                  </button>
                ))}
              </span>
            )}
          </span>
        ))}
      </div>
      {learn && <LearnDialog {...learn} run={run} onClose={() => setLearn(null)} />}
    </section>
  )
}

function LearnDialog({ seg, kind, run, onClose }: { seg: Segment; kind: 'noise' | 'bucket'; run: Run; onClose: () => void }) {
  const preview = useQuery({
    queryKey: ['inbox', 'preview', kind, seg.key],
    queryFn: () =>
      unwrap(api.GET('/api/inbox/learn/preview', { params: { query: { type: 'segment', segment_key: seg.key, kind } } })),
  })
  const [busy, setBusy] = useState(false)
  const n = preview.data?.affected
  return (
    <Dialog
      title={`Treat “${seg.display}” as ${kind}?`}
      confirmLabel={`Treat as ${kind}`}
      busy={busy || preview.isPending}
      onCancel={onClose}
      onConfirm={async () => {
        setBusy(true)
        const ok = await run(
          () => unwrap(api.POST('/api/inbox/learn', { body: { type: 'segment', segment_key: seg.key, kind } })),
          (r) => `“${seg.display}” is now a ${kind}; ${plural((r as { affected: number }).affected, 'candidate')} updated.`,
        )
        setBusy(false)
        if (ok) onClose()
      }}
    >
      <p>
        {kind === 'noise'
          ? 'Haversack will ignore this folder name when it names models.'
          : 'Haversack will treat this folder as a grouping folder, not part of a model name.'}
      </p>
      <p>
        <strong>
          {preview.isError
            ? 'Could not count the affected candidates.'
            : n === undefined
              ? 'Counting affected candidates…'
              : `This affects ${plural(n, 'pending candidate')}.`}
        </strong>
      </p>
      <p className="muted">This won't split or merge existing candidates — split them yourself if needed.</p>
    </Dialog>
  )
}

function baseName(path: string) {
  return path.split('/').pop() ?? path
}

function FileTree({ d, run, busy }: { d: InboxDetail; run: Run; busy: boolean }) {
  const [variants, setVariants] = useState<Set<number>>(new Set())
  const [files, setFiles] = useState<Set<number>>(new Set())
  const canSplit = d.status === 'candidate'
  const canTick = d.status !== 'ignored'
  const [markAs, setMarkAs] = useState('presupported')
  const printType = d.print_type ?? d.suggestions.find((s) => s.field === 'print_type' && s.status === 'pending')?.value
  const fdm = printType === 'fdm'
  const toggle = (set: Set<number>, id: number) => {
    const next = new Set(set)
    if (!next.delete(id)) next.add(id)
    return next
  }
  const looseFiles = (v: InboxVariant[]) =>
    v.filter((x) => !variants.has(x.id)).flatMap((x) => x.files.filter((f) => files.has(f.file_id)).map((f) => f.file_id))
  const chosen = variants.size + looseFiles(d.variants).length
  const tickedFiles = () =>
    [
      ...d.variants.filter((x) => variants.has(x.id)).flatMap((x) => x.files.map((f) => f.file_id)),
      ...looseFiles(d.variants),
    ].sort((a, b) => a - b)
  const clearTicks = () => {
    setVariants(new Set())
    setFiles(new Set())
  }

  return (
    <section aria-label="Files" className={styles.section}>
      <h3>Files by variant</h3>
      {canTick && (
        <p className={styles.hint}>
          {canSplit
            ? 'Tick variants or files, then mark their support or split them into a new model.'
            : 'Tick variants or files, then mark their support.'}
        </p>
      )}
      {d.variants.map((v) => {
        const label = chipLabel(v, fdm)
        const whole = variants.has(v.id)
        return (
          <div key={v.id} className={styles.variant}>
            <div className={styles.variantHead}>
              {canTick && (
                <input
                  type="checkbox"
                  aria-label={`Select variant ${label}`}
                  checked={whole}
                  onChange={() => setVariants(toggle(variants, v.id))}
                />
              )}
              <SupportChip variant={v} fdm={fdm} />
              {d.status !== 'ignored' && (!fdm || v.support === 'presupported') && (
                <select
                  className={styles.supportPick}
                  aria-label={`Support for variant ${label}`}
                  value={v.support}
                  disabled={busy}
                  onChange={(e) => {
                    const support = e.target.value
                    void run(
                      () => postInboxAction({ action: 'set_support', ids: [d.id], variant_ids: [v.id], value: support }),
                      `Marked ${plural(v.files.length, 'file')} ${support}.`,
                    )
                  }}
                >
                  {SUPPORTS.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              )}
              <span className="muted">
                {v.files.length} file{v.files.length === 1 ? '' : 's'}
              </span>
            </div>
            <ul className={styles.files}>
              {v.files.map((f) => (
                <li key={f.id} title={f.path}>
                  {canTick && (
                    <input
                      type="checkbox"
                      aria-label={`Select file ${baseName(f.path)}`}
                      checked={whole || files.has(f.file_id)}
                      disabled={whole}
                      onChange={() => setFiles(toggle(files, f.file_id))}
                    />
                  )}
                  <span className={styles.fileText}>
                    <span className={styles.fileName}>{baseName(f.path)}</span>
                    <span className={styles.filePath}>{f.path}</span>
                    {f.support_rule && (
                      <span className={styles.supportWhy}>
                        {f.support_twin ? `twin of ${f.support_twin} (rule ${f.support_rule})` : `(rule ${f.support_rule})`}
                      </span>
                    )}
                  </span>
                  {f.part && <span className={styles.part}>{f.part}</span>}
                  {f.format && <span className={styles.format}>{f.format}</span>}
                  <span className={styles.size}>{formatBytes(f.size)}</span>
                </li>
              ))}
            </ul>
          </div>
        )
      })}
      {canTick && (
        <div className={styles.tickActions}>
          <span className={styles.markRow}>
            <button
              type="button"
              disabled={chosen === 0 || busy}
              onClick={async () => {
                const ids = tickedFiles()
                const ok = await run(
                  () => postInboxAction({ action: 'set_support', ids: [d.id], file_ids: ids, value: markAs }),
                  `Marked ${plural(ids.length, 'file')} ${markAs}.`,
                )
                if (ok) clearTicks()
              }}
            >
              Mark ticked files as
            </button>
            <select aria-label="Support to mark ticked files as" value={markAs} onChange={(e) => setMarkAs(e.target.value)}>
              {SUPPORTS.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </span>
          {canSplit && (
            <button
              type="button"
              disabled={chosen === 0 || busy}
              onClick={async () => {
                const ok = await run(
                  () =>
                    postInboxAction({
                      action: 'split',
                      ids: [d.id],
                      variant_ids: [...variants].sort((a, b) => a - b),
                      file_ids: looseFiles(d.variants),
                    }),
                  (r) => `Split into new model #${(r as { model_id?: number | null }).model_id ?? '?'}.`,
                )
                if (ok) clearTicks()
              }}
            >
              Split into new model
            </button>
          )}
        </div>
      )}
    </section>
  )
}

/** Merge this candidate into an already accepted model, found by name search (the list view
 * shows one status at a time, so the two can't be selected together there). */
function MergeIntoAccepted({ d, run, busy, onClose }: { d: InboxDetail; run: Run; busy: boolean; onClose: () => void }) {
  const [text, setText] = useState('')
  const [into, setInto] = useState<{ id: number; name: string } | null>(null)
  const q = useDebounced(text.trim())
  const found = useQuery({
    queryKey: ['inbox', 'merge-targets', q],
    placeholderData: keepPreviousData,
    queryFn: () =>
      unwrap(
        api.GET('/api/inbox', {
          params: { query: { status: 'accepted', q: q || undefined, sort: 'name', page: 1, page_size: 20 } },
        }),
      ),
  })
  const rows = found.data?.items ?? []
  return (
    <Dialog
      title={`Merge ${d.name} into an accepted model`}
      confirmLabel="Merge"
      busy={busy}
      confirmDisabled={!into}
      onCancel={onClose}
      onConfirm={async () => {
        if (!into) return
        const ok = await run(
          () => postInboxAction({ action: 'merge', ids: [d.id], into_id: into.id }),
          `Merged ${d.name} into ${into.name}.`,
        )
        if (ok) onClose()
      }}
    >
      <p>Its files move into the model you pick, and this candidate is marked ignored with a note. Undo last reverses it.</p>
      <input
        type="search"
        aria-label="Search accepted models"
        placeholder="Search accepted models by name"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className={styles.mergeList} role="radiogroup" aria-label="Merge into">
        {rows.map((r) => (
          <label key={r.id} className={styles.mergeOption}>
            <input
              type="radio"
              name="merge-into-accepted"
              checked={into?.id === r.id}
              onChange={() => setInto({ id: r.id, name: r.name })}
            />
            <span>
              <strong>{r.name}</strong>
              <span className="muted">
                {' '}
                · {plural(r.files, 'file')} · {r.prefix}
              </span>
            </span>
          </label>
        ))}
        {found.data && rows.length === 0 && <p className="muted">No accepted models match.</p>}
        {found.data && found.data.total > rows.length && (
          <p className="muted">Showing {rows.length} of {found.data.total}; type more of the name to narrow it.</p>
        )}
      </div>
    </Dialog>
  )
}
