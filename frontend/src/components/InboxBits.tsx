import { useState } from 'react'
import type { VariantChip } from '../api/client'
import { chipLabel } from '../format'
import styles from './InboxBits.module.css'

const SUPPORT_CLASS: Record<string, string> = {
  presupported: styles.presupported,
  unsupported: styles.unsupported,
}

export function SupportChip({ variant, fdm = false }: { variant: VariantChip; fdm?: boolean }) {
  const cls = fdm && variant.support !== 'presupported' ? styles.unknown : (SUPPORT_CLASS[variant.support] ?? styles.unknown)
  return <span className={`${styles.chip} ${cls}`}>{chipLabel(variant, fdm)}</span>
}

export function VariantChips({ variants, fdm = false }: { variants: VariantChip[]; fdm?: boolean }) {
  if (variants.length === 0) return <span className="muted">none</span>
  return (
    <span className={styles.chips}>
      {variants.map((v, i) => (
        <SupportChip key={i} variant={v} fdm={fdm} />
      ))}
    </span>
  )
}

function confidenceLevel(value: number): 'high' | 'mid' | 'low' {
  return value >= 0.85 ? 'high' : value >= 0.6 ? 'mid' : 'low'
}

/** A bar plus its percentage as text, so the value never depends on colour alone. */
export function ConfidenceBar({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return <span className="muted">n/a</span>
  const pct = Math.round(value * 100)
  return (
    <span className={styles.confidence} title={`Confidence ${pct}%`}>
      <span className={styles.track} aria-hidden="true">
        <span className={`${styles.fill} ${styles[confidenceLevel(value)]}`} style={{ width: `${pct}%` }} />
      </span>
      <span className={styles.pct}>{pct}%</span>
    </span>
  )
}

export function Thumb({ fileId, size = 'small' }: { fileId: number | null | undefined; size?: 'small' | 'large' }) {
  const cls = `${styles.thumb} ${size === 'large' ? styles.large : ''}`
  const [failed, setFailed] = useState<number | null>(null) // e.g. a 3MF with no preview inside
  if (!fileId || failed === fileId) {
    if (size === 'large') return null
    return <span className={`${cls} ${styles.noThumb}`} role="img" aria-label="No image" />
  }
  return <img className={cls} src={`/api/files/${fileId}/content`} alt="" loading="lazy" onError={() => setFailed(fileId)} />
}
