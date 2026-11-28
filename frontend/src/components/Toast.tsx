import { useEffect } from 'react'
import styles from './Toast.module.css'

export interface ToastMessage {
  text: string
  error?: boolean
}

export default function Toast({ toast, onDone }: { toast: ToastMessage | null; onDone: () => void }) {
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(onDone, 4000)
    return () => clearTimeout(t)
  }, [toast, onDone])

  if (!toast) return null
  return (
    <div role="status" className={`${styles.toast} ${toast.error ? styles.error : ''}`}>
      {toast.text}
    </div>
  )
}
