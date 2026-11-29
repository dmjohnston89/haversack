const UNITS = ['B', 'KB', 'MB', 'GB', 'TB']

/** Binary units (1 KB = 1024 B) with one decimal: 3221225472 -> "3.0 GB". */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(1)} ${UNITS[unit]}`
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return 'never'
  // The API sends UTC timestamps with a "Z" suffix; a value without an offset is still read as UTC.
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`)
  return d.toLocaleString()
}

/** A variant chip's text: "presupported", "unsupported 32mm", "unknown 75mm bust" ("full" edition left out). */
/** A variant's chip text. On FDM models support means little, so only an explicit "presupported"
 * is shown; a chip with nothing else to say reads "fdm". */
export function chipLabel(
  v: { support: string; scale_mm: number | null; edition: string | null },
  fdm = false,
): string {
  const support = fdm && v.support !== 'presupported' ? null : v.support
  const label = [support, v.scale_mm ? `${v.scale_mm}mm` : null, v.edition && v.edition !== 'full' ? v.edition : null]
    .filter(Boolean)
    .join(' ')
  return label || 'fdm'
}

/** Letters and digits only, lower case: "Caleb-Makes" and "caleb makes" compare equal. */
function creatorKey(name: string): string {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, '')
}

function editDistance(a: string, b: string): number {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j)
  for (let i = 1; i <= a.length; i++) {
    const cur = [i]
    for (let j = 1; j <= b.length; j++) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
    }
    prev = cur
  }
  return prev[b.length]
}

/**
 * An existing creator that `text` looks like a misspelling of, or null. An exact match (any case)
 * is null: the server already reuses that record. Spacing and punctuation are ignored, and one
 * typo is allowed (two for names of 8+ letters).
 */
export function nearCreator(text: string, names: string[]): string | null {
  const t = text.trim()
  if (!t || names.some((n) => n.toLowerCase() === t.toLowerCase())) return null
  const key = creatorKey(t)
  if (key.length < 4) return null
  const limit = key.length >= 8 ? 2 : 1
  let best: string | null = null
  let bestDistance = Infinity
  for (const name of names) {
    const d = editDistance(key, creatorKey(name))
    if (d <= limit && d < bestDistance) {
      best = name
      bestDistance = d
    }
  }
  return best
}
