// The shell (row F; laid out as ui/mockup's, row F2): the sidebar beside the routed page, which owns its header.
// Sidebar: nav "Runs" holding the "New run" link and one link per run (name = its question, a StatusDot of its
// state, aria-current="page" when open), grouped Today / Yesterday / Earlier, "No runs yet" when empty; the open
// run's entry shows its live state and cost from the stream, "listening" / "Reconnecting…" / "Disconnected" and
// the reason of a stream the server ended with an error; "needs you" on a run whose question or report waits for
// the human (module ui_attention row A, `Attention`), which also keeps the page title's count; a footer with the
// server's address and the light/dark switch.
// The shell opens the event stream of the run in the URL (useRunStream), so pages never open one.
import { MessageCircleQuestion, Moon, Plus, Radio, Sun, Waypoints } from 'lucide-react'
import type { ReactNode } from 'react'
import { NavLink, Outlet, useLocation, useMatch } from 'react-router'
import { errorText } from '@/api/client'
import type { Connection } from '@/api/events'
import { useRunSummary, useRuns } from '@/api/queries'
import { useRunStream } from '@/api/stream'
import { formatCost } from '@/common/Cost'
import { StatusDot, statusWords } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { useRunView } from '@/store/runView'
import { useTheme, type Theme } from '@/store/theme'
import type { RunSummary } from '@/types/api'
import { Attention, useWaiting } from './Attention'
import { ErrorBoundary } from './ErrorBoundary'

export function AppShell({ children }: { children?: ReactNode }) {
  const runId = useMatch('/runs/:runId')?.params.runId
  const connection = useRunStream(runId)
  const { pathname } = useLocation()
  return (
    <div className="flex h-svh w-full overflow-hidden bg-background text-foreground">
      <Attention openRun={runId} />
      <Sidebar openRun={runId} connection={connection} />
      <main className="flex min-w-0 flex-1 overflow-auto">
        <ErrorBoundary resetKey={pathname}>{children ?? <Outlet />}</ErrorBoundary>
      </main>
    </div>
  )
}

export type Day = 'Today' | 'Yesterday' | 'Earlier'

/** The sidebar group of a run started at `iso` (local calendar days; unknown → Earlier). */
export function dayOf(iso: string | null | undefined, now = new Date()): Day {
  if (!iso) return 'Earlier'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return 'Earlier'
  const midnight = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const days = Math.round((midnight(now) - midnight(d)) / 86_400_000)
  return days <= 0 ? 'Today' : days === 1 ? 'Yesterday' : 'Earlier'
}

/** Runs in the server's order (newest first), cut where the day group changes. */
function grouped(runs: RunSummary[]): [Day, RunSummary[]][] {
  const groups: [Day, RunSummary[]][] = []
  for (const run of runs) {
    const day = dayOf(run.started)
    const last = groups.at(-1)
    if (last && last[0] === day) last[1].push(run)
    else groups.push([day, [run]])
  }
  return groups
}

function Sidebar({ openRun, connection }: { openRun: string | undefined; connection: Connection }) {
  const runs = useRuns()
  const waiting = useWaiting(openRun)
  return (
    <aside className="flex h-full w-[232px] shrink-0 flex-col xl:w-[264px] border-r border-sidebar-border bg-sidebar text-sidebar-foreground">
      <div className="flex h-14 items-center gap-2.5 px-4">
        <span className="grid size-7 place-items-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
          <Waypoints aria-hidden="true" className="size-4" />
        </span>
        <span className="text-[15px] font-semibold tracking-tight">auto_research</span>
      </div>
      <nav aria-label="Runs" className="flex min-h-0 flex-1 flex-col">
        {/* the links appear together, once the list has answered (or failed) */}
        {!runs.isPending && (
          <div className="px-3 pb-2">
            <NavLink
              to="/new"
              className={({ isActive }) => cn(
                'flex h-9 w-full items-center gap-2 rounded-lg border border-sidebar-border bg-background px-3 text-sm font-medium shadow-xs transition-colors hover:bg-sidebar-accent',
                isActive && 'border-transparent bg-sidebar-accent shadow-none',
              )}
            >
              <Plus aria-hidden="true" className="size-4" />
              New run
            </NavLink>
          </div>
        )}
        <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-3">
          {runs.isPending && <p className="px-2 py-6 text-center text-[13px] text-muted-foreground">Loading…</p>}
          {runs.isError && <p role="alert" className="px-2 py-2 text-[13px] text-destructive">{errorText(runs.error)}</p>}
          {runs.data?.length === 0 && <p className="px-2 py-6 text-center text-[13px] text-muted-foreground">No runs yet</p>}
          {/* the open run before the list holds it (just launched): drawn on its own, so its state shows */}
          {runs.data && openRun !== undefined && !runs.data.some((r) => r.id === openRun) && (
            <div className="mt-3">
              <OpenRunEntry run={{ id: openRun, state: 'absent' }} connection={connection} waiting={waiting.of({ id: openRun })} />
            </div>
          )}
          {runs.data && grouped(runs.data).map(([day, list], i) => (
            <div key={`${day}-${i}`} className="mt-3">
              <p className="px-2 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground">{day}</p>
              <ul className="space-y-px">
                {list.map((run) => (
                  <li key={run.id}>
                    {run.id === openRun
                      ? <OpenRunEntry run={run} connection={connection} waiting={waiting.of(run)} />
                      : <RunEntry run={run} waiting={waiting.of(run)} />}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </nav>
      <Footer />
    </aside>
  )
}

/** The open run's entry: its state and cost as the stream last told them, and why its stream ended if the server
 *  ended it with an error. */
function OpenRunEntry({ run, connection, waiting }: { run: RunSummary; connection: Connection; waiting: number }) {
  const streamed = useRunView((s) => s.runs[run.id]?.run ?? null)
  const live = useRunSummary(run.id) ?? { ...run, ...streamed }
  const streamError = useRunView((s) => s.runs[run.id]?.streamError ?? null)
  return <RunEntry run={live} connection={connection} streamError={streamError} waiting={waiting} />
}

/** "needs you" on a run's entry: part of the link's name, so a screen reader hears it with the question. */
function NeedsYou({ count }: { count: number }) {
  return (
    <span className="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-status-waiting-bg px-1.5 text-[10.5px] leading-4 font-medium text-status-waiting-fg">
      <MessageCircleQuestion aria-hidden="true" className="size-3" />
      needs you{count > 1 ? ` (${count})` : ''}
    </span>
  )
}

function RunEntry({ run, connection, streamError, waiting = 0 }: {
  run: RunSummary
  connection?: Connection
  streamError?: string | null
  /** Questions and reports of this run waiting for the human. */
  waiting?: number
}) {
  const note =
    connection === 'reconnecting' ? 'Reconnecting…'
      : connection === 'closed' ? 'Disconnected'
        : connection === 'live' && run.state === 'running' ? 'listening'
          : null
  return (
    <NavLink
      to={`/runs/${encodeURIComponent(run.id)}`}
      title={run.question ?? run.id}
      className={({ isActive }) => cn(
        'group flex w-full items-start gap-2.5 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-sidebar-accent/70',
        isActive && 'bg-sidebar-accent hover:bg-sidebar-accent',
      )}
    >
      {({ isActive }) => (
        <>
          <StatusDot value={run.state} className="mt-[7px]" />
          <span className="min-w-0 flex-1">
            <span className={cn('block truncate text-[13px] leading-5', isActive ? 'font-medium text-sidebar-accent-foreground' : 'text-sidebar-foreground/90')}>
              {run.question ?? run.id}
            </span>
            {/* wraps on a narrow sidebar: "needs you" and the stream's note keep whole */}
            <span className="flex flex-wrap items-center gap-x-1.5 text-[11px] leading-4 text-muted-foreground">
              <span className="capitalize">{statusWords(run.state)}</span>
              {run.cost_usd != null && (
                <>
                  <span aria-hidden="true">·</span>
                  <span className="tabular-nums">{formatCost(run.cost_usd)}</span>
                </>
              )}
              {waiting > 0 && <NeedsYou count={waiting} />}
              {note && (
                <span
                  role={note === 'listening' ? undefined : 'status'}
                  className={cn('ml-auto inline-flex items-center gap-1', note === 'Disconnected' ? 'text-destructive' : 'text-status-working-fg')}
                >
                  {note === 'listening' && <Radio aria-hidden="true" className="size-3" />}
                  {note}
                </span>
              )}
            </span>
            {streamError && (
              <span role="alert" className="mt-0.5 block text-[11px] leading-4 text-destructive">{streamError}</span>
            )}
          </span>
        </>
      )}
    </NavLink>
  )
}

function Footer() {
  const { theme, setTheme } = useTheme()
  const themes: [Theme, typeof Sun, string][] = [['light', Sun, 'Light theme'], ['dark', Moon, 'Dark theme']]
  return (
    <div className="flex items-center justify-between border-t border-sidebar-border px-4 py-2.5">
      <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground" title="The UI server this page talks to">
        <span aria-hidden="true" className="size-1.5 rounded-full bg-status-filed" /> {window.location.host}
      </span>
      <div className="flex rounded-md border border-sidebar-border p-0.5" role="group" aria-label="Theme">
        {themes.map(([value, Icon, name]) => (
          <button
            key={value}
            type="button"
            aria-label={name}
            aria-pressed={theme === value}
            onClick={() => setTheme(value)}
            className={cn('grid size-6 place-items-center rounded text-muted-foreground transition-colors', theme === value && 'bg-background text-foreground shadow-xs dark:bg-sidebar-accent')}
          >
            <Icon aria-hidden="true" className="size-3.5" />
          </button>
        ))}
      </div>
    </div>
  )
}
