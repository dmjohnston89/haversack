import { createColumnHelper, tableFeatures, useTable } from '@tanstack/react-table'
import { Fragment, useState } from 'react'
import type { DupGroup } from '../api/client'
import { formatBytes } from '../format'
import styles from './GroupsTable.module.css'
import tableStyles from './Table.module.css'

export type SortKey = 'wasted' | 'size' | 'count'

// Column id -> server-side sort key. Sorting itself happens in the API.
const SORTABLE: Record<string, SortKey> = { size: 'size', copies: 'count', wasted: 'wasted' }
const NUMERIC = new Set(['size', 'copies', 'wasted'])

const features = tableFeatures({})
const col = createColumnHelper<typeof features, DupGroup>()

function primaryOf(g: DupGroup) {
  return g.locations.find((l) => l.is_primary) ?? g.locations[0]
}

function baseName(relPath: string) {
  return relPath.split('/').pop() ?? relPath
}

const columns = col.columns([
  col.display({
    id: 'name',
    header: 'File',
    cell: ({ row }) => {
      const p = primaryOf(row.original)
      return p ? baseName(p.rel_path) : '(unknown)'
    },
  }),
  col.accessor('ext', { id: 'ext', header: 'Ext' }),
  col.accessor('size', { id: 'size', header: 'Size', cell: (c) => formatBytes(c.getValue()) }),
  col.accessor((g) => g.locations.length, { id: 'copies', header: 'Copies' }),
  col.accessor('wasted_bytes', { id: 'wasted', header: 'Wasted', cell: (c) => formatBytes(c.getValue()) }),
])

interface Props {
  groups: DupGroup[]
  sort: SortKey
  onSort: (key: SortKey) => void
}

export default function GroupsTable({ groups, sort, onSort }: Props) {
  const [expanded, setExpanded] = useState<Set<number>>(new Set())

  const table = useTable({
    features,
    columns,
    data: groups,
    getRowId: (g) => String(g.file_id),
  })

  const toggle = (id: number) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (!next.delete(id)) next.add(id)
      return next
    })

  return (
    <table className={tableStyles.table}>
      <thead>
        {table.getHeaderGroups().map((hg) => (
          <tr key={hg.id}>
            {hg.headers.map((h) => {
              const key = SORTABLE[h.column.id]
              const active = key !== undefined && key === sort
              return (
                <th
                  key={h.id}
                  className={[NUMERIC.has(h.column.id) && tableStyles.num, key && tableStyles.sortable]
                    .filter(Boolean)
                    .join(' ')}
                  onClick={key ? () => onSort(key) : undefined}
                  aria-sort={active ? 'descending' : undefined}
                >
                  <table.FlexRender header={h} />
                  {active ? ' ↓' : ''}
                </th>
              )
            })}
          </tr>
        ))}
      </thead>
      <tbody>
        {table.getRowModel().rows.map((row) => {
          const g = row.original
          return (
            <Fragment key={row.id}>
              <tr className={tableStyles.clickable} onClick={() => toggle(g.file_id)}>
                {row.getAllCells().map((cell) => (
                  <td key={cell.id} className={NUMERIC.has(cell.column.id) ? tableStyles.num : undefined}>
                    {cell.column.id === 'name' && (
                      <button
                        type="button"
                        className={styles.chevron}
                        aria-expanded={expanded.has(g.file_id)}
                        aria-label={expanded.has(g.file_id) ? 'Hide locations' : 'Show locations'}
                      >
                        {expanded.has(g.file_id) ? '▾' : '▸'}
                      </button>
                    )}
                    <table.FlexRender cell={cell} />
                  </td>
                ))}
              </tr>
              {expanded.has(g.file_id) && (
                <tr>
                  <td colSpan={columns.length} className={styles.detail}>
                    <ul className={styles.locations}>
                      {g.locations.map((l) => (
                        <li key={l.location_id}>
                          <code>{`${l.root}:${l.rel_path}`}</code>
                          {l.is_primary && <span className={`${tableStyles.badge} ${tableStyles.primary}`}>Primary</span>}
                          {l.is_leftover && (
                            <span className={`${tableStyles.badge} ${tableStyles.leftover}`}>Leftover</span>
                          )}
                        </li>
                      ))}
                    </ul>
                    <div className={`muted ${styles.hash}`}>hash {g.hash}</div>
                  </td>
                </tr>
              )}
            </Fragment>
          )
        })}
      </tbody>
    </table>
  )
}
