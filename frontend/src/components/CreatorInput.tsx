import { useQuery } from '@tanstack/react-query'
import { useId } from 'react'
import { api, unwrap } from '../api/client'
import { nearCreator } from '../format'
import styles from './CreatorInput.module.css'

/**
 * A creator name box that offers the existing creators as you type, and flags a near-miss spelling
 * of one ("CalebMakes" for "Caleb Makes") with a one-click fix. A new name is still allowed.
 */
export default function CreatorInput({
  label,
  value,
  onChange,
}: {
  label: string
  value: string
  onChange: (value: string) => void
}) {
  const listId = useId()
  const creators = useQuery({
    queryKey: ['inbox', 'creators'],
    queryFn: () => unwrap(api.GET('/api/inbox/creators')),
    staleTime: 30_000,
  })
  const names = (creators.data ?? []).map((c) => c.name)
  const near = nearCreator(value, names)
  return (
    <span className={styles.wrap}>
      <input
        aria-label={label}
        type="text"
        list={listId}
        autoComplete="off"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      />
      <datalist id={listId}>
        {names.map((n) => (
          <option key={n} value={n} />
        ))}
      </datalist>
      {near && (
        <span className={styles.near} role="status">
          Did you mean <strong>{near}</strong>?{' '}
          <button type="button" className={styles.use} aria-label={`Use ${near}`} onClick={() => onChange(near)}>
            Use it
          </button>
        </span>
      )}
    </span>
  )
}
