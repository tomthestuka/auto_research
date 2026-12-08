import { useEffect, useState } from 'react'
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

/** How long since `iso`, compact, for a status's time in state (module ui_attention): "12s", "4m", "2h 5m", "3d"
 *  (the largest unit, hours with their minutes); a missing or unreadable time reads null, a future one "0s". */
export function durationSince(iso: string | null | undefined, now: number = Date.now()): string | null {
  const then = iso ? Date.parse(iso) : NaN
  if (Number.isNaN(then)) return null
  const s = Math.max(0, Math.floor((now - then) / 1000))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) {
    const m = Math.floor((s % 3600) / 60)
    return `${Math.floor(s / 3600)}h${m ? ` ${m}m` : ''}`
  }
  return `${Math.floor(s / 86400)}d`
}

/** The clock, re-read every `everyMs` (default 30 s), so a shown duration moves on its own. */
export function useNow(everyMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs)
    return () => clearInterval(timer)
  }, [everyMs])
  return now
}
