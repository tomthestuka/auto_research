// A status or run-state dot (row F): role="img", aria-label = the value with spaces ("not started").
import { cn } from '@/lib/utils'
import type { RunState, UnitStatus } from '@/types/view'

/** The theme has a colour per unit status (contract D); a run state takes the status it reads as. */
const COLOUR: Record<UnitStatus | RunState, UnitStatus> = {
  not_started: 'not_started', working: 'working', waiting: 'waiting', filed: 'filed', failed: 'failed', stopped: 'stopped',
  running: 'working', finished: 'filed', died: 'failed', absent: 'not_started',
}
/** Drawn as a ring, not a disc: a state that is not a plain outcome (the process died, the run's files are gone). */
const RING = new Set<string>(['died', 'absent'])

/** The value in words: `not_started` → "not started". */
export function statusWords(value: UnitStatus | RunState): string {
  return value.replaceAll('_', ' ')
}

/** CSS colour of a unit status from the theme: `--status-<value>[-fg|-bg]`. */
export const statusVar = (status: UnitStatus, part: '' | '-fg' | '-bg' = '') => `var(--status-${status}${part})`

export function StatusDot({ value, live = true, className }: { value: UnitStatus | RunState; live?: boolean; className?: string }) {
  const colour = COLOUR[value] ?? 'not_started'
  return (
    <span
      role="img"
      aria-label={statusWords(value)}
      title={statusWords(value)}
      data-status={value}
      className={cn('inline-block size-2 shrink-0 rounded-full', colour === 'working' && live && 'animate-status-pulse', className)}
      style={RING.has(value) ? { boxShadow: `inset 0 0 0 1.5px ${statusVar(colour)}` } : { backgroundColor: statusVar(colour) }}
    />
  )
}

/** A status in its tint with its dot: the words, or `children` in their place. */
export function StatusPill({ value, live = true, children, className }: { value: UnitStatus; live?: boolean; children?: React.ReactNode; className?: string }) {
  return (
    <span
      className={cn('inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] leading-4 font-medium', className)}
      style={{ background: statusVar(value, '-bg'), color: statusVar(value, '-fg') }}
    >
      <StatusDot value={value} live={live} className="size-1.5" />
      {children ?? statusWords(value)}
    </span>
  )
}

/** A run's state in its status's tint (the mockup's RunStatePill): the dot (its role and name as `StatusDot`) and the
 *  state in words (or `words` in their place, as "Launching" for a run still checking), capitalised by CSS only (the text stays the words). */
export function RunStatePill({ value, live = true, words, className }: { value: RunState; live?: boolean; words?: string; className?: string }) {
  const colour = COLOUR[value] ?? 'not_started'
  return (
    <span
      className={cn('inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 text-xs leading-4 font-medium', className)}
      style={{ background: statusVar(colour, '-bg'), color: statusVar(colour, '-fg') }}
    >
      <StatusDot value={value} live={live} className="size-1.5" />
      <span className="capitalize">{words ?? statusWords(value)}</span>
    </span>
  )
}
