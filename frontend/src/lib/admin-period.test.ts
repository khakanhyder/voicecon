import { describe, expect, it } from 'vitest'
import {
  DEFAULT_PERIOD,
  periodFromSearch,
  periodLabel,
  periodRange,
  periodToSearch,
} from './admin-period'

// Local time, mid-month, so month and year edges are easy to read.
const NOW = new Date(2026, 11, 2, 15, 30) // 2 Dec 2026, 15:30 local

describe('periodRange', () => {
  it('rolls the "last N days" presets back from now', () => {
    expect(periodRange({ preset: 'last_30' }, NOW)).toEqual({
      start: new Date(NOW.getTime() - 30 * 86_400_000),
      end: null,
    })
  })

  it('starts calendar presets at local midnight', () => {
    expect(periodRange({ preset: 'this_month' }, NOW)).toEqual({ start: new Date(2026, 11, 1), end: null })
    expect(periodRange({ preset: 'this_year' }, NOW)).toEqual({ start: new Date(2026, 0, 1), end: null })
  })

  it('closes "last month" and "last year" at the start of the current one', () => {
    expect(periodRange({ preset: 'last_month' }, NOW)).toEqual({
      start: new Date(2026, 10, 1),
      end: new Date(2026, 11, 1),
    })
    expect(periodRange({ preset: 'last_month' }, new Date(2026, 0, 15))).toEqual({
      start: new Date(2025, 11, 1),
      end: new Date(2026, 0, 1),
    })
    expect(periodRange({ preset: 'last_year' }, NOW)).toEqual({
      start: new Date(2025, 0, 1),
      end: new Date(2026, 0, 1),
    })
  })

  it('has no start for all time', () => {
    expect(periodRange({ preset: 'all' }, NOW)).toEqual({ start: null, end: null })
  })

  it('includes the whole last day of a custom range', () => {
    expect(periodRange({ preset: 'custom', from: '2026-11-01', to: '2026-11-20' }, NOW)).toEqual({
      start: new Date(2026, 10, 1),
      end: new Date(2026, 10, 21),
    })
  })

  it('falls back to the default for a broken custom range', () => {
    const fallback = periodRange(DEFAULT_PERIOD, NOW)
    expect(periodRange({ preset: 'custom', from: '2026-11-20', to: '2026-11-01' }, NOW)).toEqual(fallback)
    expect(periodRange({ preset: 'custom', from: '2026-02-30', to: '2026-03-01' }, NOW)).toEqual(fallback)
  })
})

describe('periodLabel', () => {
  it('names the period the way the cards show it', () => {
    expect(periodLabel({ preset: 'last_30' }, NOW)).toBe('Last 30 days')
    expect(periodLabel({ preset: 'all' }, NOW)).toBe('All time')
    expect(periodLabel({ preset: 'this_year' }, NOW)).toBe('2026')
    expect(periodLabel({ preset: 'last_year' }, NOW)).toBe('2025')
    expect(periodLabel({ preset: 'last_month' }, NOW)).toContain('2026')
  })
})

describe('address bar', () => {
  it('round-trips every period', () => {
    for (const period of [
      { preset: 'last_month' as const },
      { preset: 'all' as const },
      { preset: 'custom' as const, from: '2026-11-01', to: '2026-11-20' },
    ]) {
      expect(periodFromSearch(periodToSearch(period))).toEqual(period)
    }
  })

  it('keeps the default period out of the URL', () => {
    expect(periodToSearch(DEFAULT_PERIOD)).toBe('')
    expect(periodFromSearch('')).toEqual(DEFAULT_PERIOD)
  })

  it('ignores junk', () => {
    expect(periodFromSearch('?range=forever')).toEqual(DEFAULT_PERIOD)
    expect(periodFromSearch('?range=custom&from=x&to=y')).toEqual(DEFAULT_PERIOD)
  })
})
