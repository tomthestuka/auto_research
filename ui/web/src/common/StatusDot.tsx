// A status or run-state dot (row F): role="img", aria-label = the value with spaces ("not started").
import { cn } from '@/lib/utils'
import type { RunState, UnitStatus } from '@/types/api'

/** The theme has a colour per unit status (contract D); a run state takes the status it reads as. */
const COLOUR: Record<UnitStatus | RunState, UnitStatus> = {
  not_started: 'not_started', working: 'working', waiting: 'waiting', filed: 'filed', failed: 'failed', stopped: 'stopped',
  running: 'working', finished: 'filed', died: 'failed',
}

/** The value in words: `not_started` → "not started". */
export function statusWords(value: UnitStatus | RunState): string {
  return value.replaceAll('_', ' ')
}

export function StatusDot({ value, className }: { value: UnitStatus | RunState; className?: string }) {
  const colour = COLOUR[value] ?? 'not_started'
  return (
    <span
      role="img"
      aria-label={statusWords(value)}
      title={statusWords(value)}
      data-status={value}
      className={cn('inline-block size-2.5 shrink-0 rounded-full', colour === 'working' && 'animate-status-pulse', className)}
      style={{ backgroundColor: `var(--status-${colour})` }}
    />
  )
}
