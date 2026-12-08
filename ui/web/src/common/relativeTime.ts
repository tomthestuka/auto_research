// The one relative-time format ("5 minutes ago"): Intl.RelativeTimeFormat over the largest whole unit; `now` is a
// parameter so a test is deterministic. A missing or unreadable time reads null; a future one reads zero seconds.
const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [['day', 86400], ['hour', 3600], ['minute', 60], ['second', 1]]
const FORMAT = new Intl.RelativeTimeFormat('en', { numeric: 'always' })

export function relativeAgo(iso: string | null | undefined, now: number = Date.now()): string | null {
  const then = iso ? Date.parse(iso) : NaN
  if (Number.isNaN(then)) return null
  const seconds = Math.max(0, Math.floor((now - then) / 1000))
  const [unit, size] = UNITS.find(([, s]) => seconds >= s) ?? UNITS[3]
  return FORMAT.format(-Math.floor(seconds / size), unit)
}
