import { useEffect, useId, useLayoutEffect, useRef } from 'react'
import styles from './Dialog.module.css'

interface Props {
  title: string
  children: React.ReactNode
  confirmLabel: string
  onConfirm: () => void
  onCancel: () => void
  busy?: boolean
  confirmDisabled?: boolean
}

/** A small modal: Escape or Cancel closes it, the confirm button gets focus. */
export default function Dialog({ title, children, confirmLabel, onConfirm, onCancel, busy, confirmDisabled }: Props) {
  const titleId = useId()
  const confirmRef = useRef<HTMLButtonElement>(null)
  const boxRef = useRef<HTMLDivElement>(null)
  const cancel = useRef(onCancel)
  useLayoutEffect(() => {
    cancel.current = onCancel
  })

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null
    const first = boxRef.current?.querySelector<HTMLElement>('input, select, textarea')
    ;(first ?? confirmRef.current)?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') cancel.current()
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
      opener?.focus?.()
    }
  }, [])

  return (
    <div className={styles.backdrop} onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <div ref={boxRef} role="dialog" aria-modal="true" aria-labelledby={titleId} className={styles.box}>
        <h2 id={titleId} className={styles.title}>
          {title}
        </h2>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            if (!busy && !confirmDisabled) onConfirm()
          }}
        >
          <div className={styles.body}>{children}</div>
          <div className={styles.actions}>
            <button type="button" onClick={onCancel}>
              Cancel
            </button>
            <button ref={confirmRef} type="submit" className={styles.confirm} disabled={busy || confirmDisabled}>
              {confirmLabel}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
