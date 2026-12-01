/**
 * The period picker on the admin overview: presets ("Last 30 days", "Last
 * month", "All time" …) and a custom date range, worked out in the admin's own
 * time zone and sent to the API as two instants.
 */

export type PeriodPreset =
  | 'last_7'
  | 'last_30'
  | 'last_90'
  | 'this_month'
  | 'last_month'
  | 'this_year'
  | 'last_year'
  | 'all'
  | 'custom'

export interface Period {
  preset: PeriodPreset
  /** Custom range only: local calendar days, `YYYY-MM-DD`, both inclusive. */
  from?: string
  to?: string
}

export const DEFAULT_PERIOD: Period = { preset: 'last_30' }

export const PERIOD_OPTIONS: { value: PeriodPreset; label: string }[] = [
  { value: 'last_7', label: 'Last 7 days' },
  { value: 'last_30', label: 'Last 30 days' },
  { value: 'last_90', label: 'Last 90 days' },
  { value: 'this_month', label: 'This month' },
  { value: 'last_month', label: 'Last month' },
  { value: 'this_year', label: 'This year' },
  { value: 'last_year', label: 'Last year' },
  { value: 'all', label: 'All time' },
  { value: 'custom', label: 'Custom range' },
]

const PRESETS = new Set(PERIOD_OPTIONS.map((o) => o.value))
const DAY = /^\d{4}-\d{2}-\d{2}$/

/** A local calendar day at local midnight. */
function localDay(value: string): Date | null {
  if (!DAY.test(value)) return null
  const [y, m, d] = value.split('-').map(Number)
  const date = new Date(y, m - 1, d)
  return date.getFullYear() === y && date.getMonth() === m - 1 && date.getDate() === d ? date : null
}

export function toDayString(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
}

/** The window as instants: `start` inclusive (null = all time), `end` exclusive (null = now). */
export function periodRange(period: Period, now: Date = new Date()): { start: Date | null; end: Date | null } {
  const y = now.getFullYear()
  const m = now.getMonth()
  const daysAgo = (n: number) => new Date(now.getTime() - n * 86_400_000)
  switch (period.preset) {
    case 'last_7':
      return { start: daysAgo(7), end: null }
    case 'last_90':
      return { start: daysAgo(90), end: null }
    case 'this_month':
      return { start: new Date(y, m, 1), end: null }
    case 'last_month':
      return { start: new Date(y, m - 1, 1), end: new Date(y, m, 1) }
    case 'this_year':
      return { start: new Date(y, 0, 1), end: null }
    case 'last_year':
      return { start: new Date(y - 1, 0, 1), end: new Date(y, 0, 1) }
    case 'all':
      return { start: null, end: null }
    case 'custom': {
      const from = period.from ? localDay(period.from) : null
      const to = period.to ? localDay(period.to) : null
      if (!from || !to || from > to) return periodRange(DEFAULT_PERIOD, now)
      return { start: from, end: new Date(to.getFullYear(), to.getMonth(), to.getDate() + 1) }
    }
    case 'last_30':
    default:
      return { start: daysAgo(30), end: null }
  }
}

/** Query parameters for `/admin/overview/period`. */
export function periodQuery(period: Period, now: Date = new Date()) {
  const { start, end } = periodRange(period, now)
  let tz = 'UTC'
  try {
    tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    // An old browser without time zone support: charts fall back to UTC days.
  }
  return { start: start?.toISOString(), end: end?.toISOString(), tz }
}

/** How the period reads in card titles: "Last 30 days", "November 2026", "All time". */
export function periodLabel(period: Period, now: Date = new Date()): string {
  const month = (d: Date) => d.toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
  switch (period.preset) {
    case 'this_month':
      return month(now)
    case 'last_month':
      return month(new Date(now.getFullYear(), now.getMonth() - 1, 1))
    case 'this_year':
      return String(now.getFullYear())
    case 'last_year':
      return String(now.getFullYear() - 1)
    case 'custom': {
      const from = period.from ? localDay(period.from) : null
      const to = period.to ? localDay(period.to) : null
      if (!from || !to || from > to) return periodLabel(DEFAULT_PERIOD, now)
      const short = (d: Date) => d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
      return from.getTime() === to.getTime() ? short(from) : `${short(from)} – ${short(to)}`
    }
    default:
      return PERIOD_OPTIONS.find((o) => o.value === period.preset)?.label ?? 'Last 30 days'
  }
}

/** Read the period from the address bar (`?range=last_month`, `?range=custom&from=…&to=…`). */
export function periodFromSearch(search: string): Period {
  const params = new URLSearchParams(search)
  const preset = params.get('range') as PeriodPreset | null
  if (!preset || !PRESETS.has(preset)) return DEFAULT_PERIOD
  if (preset !== 'custom') return { preset }
  const from = params.get('from') ?? ''
  const to = params.get('to') ?? ''
  const a = localDay(from)
  const b = localDay(to)
  return a && b && a <= b ? { preset, from, to } : DEFAULT_PERIOD
}

/** The address-bar query for a period; the default period leaves it clean. */
export function periodToSearch(period: Period): string {
  if (period.preset === DEFAULT_PERIOD.preset) return ''
  const params = new URLSearchParams({ range: period.preset })
  if (period.preset === 'custom' && period.from && period.to) {
    params.set('from', period.from)
    params.set('to', period.to)
  }
  return `?${params.toString()}`
}

/** Chart axis / tooltip text for a bucket: "Nov 3" per day, "Nov 2026" per month. */
export function bucketLabel(day: string, granularity: 'day' | 'month', long = false): string {
  const date = localDay(day)
  if (!date) return day
  if (granularity === 'month') {
    return date.toLocaleDateString(undefined, { month: long ? 'long' : 'short', year: 'numeric' })
  }
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...(long ? { year: 'numeric' } : {}) })
}
