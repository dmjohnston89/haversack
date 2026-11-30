import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { api, unwrap } from '../api/client'
import styles from './CategoryPicker.module.css'

/** Every category with its display path, for picking and for naming a suggested category id. */
export function useCategories() {
  return useQuery({
    queryKey: ['inbox', 'categories'],
    queryFn: () => unwrap(api.GET('/api/inbox/categories')),
    staleTime: 30_000,
  })
}

/** A search box over the category paths with a tick box for each; chooses several. */
export default function CategoryPicker({ value, onChange }: { value: number[]; onChange: (ids: number[]) => void }) {
  const cats = useCategories()
  const [text, setText] = useState('')
  const needle = text.trim().toLowerCase()
  const all = cats.data ?? []
  const shown = all.filter((c) => c.path.toLowerCase().includes(needle))
  const toggle = (id: number) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id])
  return (
    <div className={styles.wrap}>
      <input
        type="search"
        aria-label="Search categories"
        placeholder="Search categories"
        autoComplete="off"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className={styles.list} role="group" aria-label="Categories">
        {shown.map((c) => (
          <label key={c.id} className={styles.option}>
            <input type="checkbox" checked={value.includes(c.id)} onChange={() => toggle(c.id)} />
            <span>{c.path}</span>
          </label>
        ))}
        {cats.isError && <p className="muted">Could not load the categories.</p>}
        {cats.data && shown.length === 0 && <p className="muted">No categories match.</p>}
      </div>
      <span className="muted">{value.length} chosen</span>
    </div>
  )
}
