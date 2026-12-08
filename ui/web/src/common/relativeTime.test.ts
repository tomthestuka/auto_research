// Row E3b D2: the one relative-time helper, `now` a parameter.
import { relativeAgo } from './relativeTime'

const now = Date.parse('2026-12-07T12:00:00Z')
const at = (ms: number) => new Date(now - ms).toISOString()

describe('relativeAgo', () => {
  test('reads the largest whole unit, as English "… ago"', () => {
    expect(relativeAgo(at(5 * 60_000), now)).toBe('5 minutes ago')
    expect(relativeAgo(at(3 * 3600_000 + 59_000), now)).toBe('3 hours ago')
    expect(relativeAgo(at(2 * 86400_000), now)).toBe('2 days ago')
    expect(relativeAgo(at(20_000), now)).toBe('20 seconds ago')
  })
  test('a future start reads zero seconds; an unreadable or missing one reads null', () => {
    expect(relativeAgo(at(-60_000), now)).toBe('0 seconds ago')
    expect(relativeAgo('not a time', now)).toBeNull()
    expect(relativeAgo(null, now)).toBeNull()
  })
})
