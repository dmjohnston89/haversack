import { describe, expect, it } from 'vitest'
import { chipLabel, formatBytes } from './format'

describe('formatBytes', () => {
  it('uses binary units with one decimal', () => {
    expect(formatBytes(3221225472)).toBe('3.0 GB')
    expect(formatBytes(1536)).toBe('1.5 KB')
    expect(formatBytes(1048576)).toBe('1.0 MB')
    expect(formatBytes(1099511627776)).toBe('1.0 TB')
  })
  it('shows small values in bytes', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1023)).toBe('1023 B')
  })
})

describe('chipLabel', () => {
  it('names support, scale and a non-default edition', () => {
    expect(chipLabel({ support: 'presupported', scale_mm: null, edition: 'full' })).toBe('presupported')
    expect(chipLabel({ support: 'unsupported', scale_mm: 32, edition: null })).toBe('unsupported 32mm')
    expect(chipLabel({ support: 'unknown', scale_mm: 75, edition: 'bust' })).toBe('unknown 75mm bust')
  })

  it('drops support on FDM models unless presupported', () => {
    expect(chipLabel({ support: 'unknown', scale_mm: null, edition: null }, true)).toBe('fdm')
    expect(chipLabel({ support: 'unsupported', scale_mm: 32, edition: null }, true)).toBe('32mm')
    expect(chipLabel({ support: 'presupported', scale_mm: null, edition: null }, true)).toBe('presupported')
  })
})
