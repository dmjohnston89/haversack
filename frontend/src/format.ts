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
