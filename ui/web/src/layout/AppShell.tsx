// Sidebar + topbar + the routed page (row F). Sidebar: nav "Runs" with a "New run" link and one link per run
// (name = its question, a StatusDot of its state, aria-current="page" when open), "No runs yet" when empty.
// Topbar: role="status" reading "Reconnecting…" while the open run's stream reconnects.
// The shell opens the event stream of the run in the URL (useRunStream), so pages never open one.
import { PlusIcon } from 'lucide-react'
import type { ReactNode } from 'react'
import { NavLink, Outlet, useMatch } from 'react-router'
import { errorText } from '@/api/client'
import type { Connection } from '@/api/events'
import { useRuns } from '@/api/queries'
import { useRunStream } from '@/api/stream'
import { Cost } from '@/common/Cost'
import { StatusDot } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { useRunView } from '@/store/runView'
import { ErrorBoundary } from './ErrorBoundary'

export function AppShell({ children }: { children?: ReactNode }) {
  const runId = useMatch('/runs/:runId')?.params.runId
  const connection = useRunStream(runId)
  return (
    <div className="flex h-svh w-full overflow-hidden bg-background text-foreground">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar runId={runId} connection={connection} />
        <main className="min-h-0 flex-1 overflow-auto">
          <ErrorBoundary>{children ?? <Outlet />}</ErrorBoundary>
        </main>
      </div>
    </div>
  )
}

const navItem = ({ isActive }: { isActive: boolean }) =>
  cn(
    'flex items-center gap-2 rounded-md px-2 py-1.5 text-sm text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground',
    isActive && 'bg-sidebar-accent font-medium text-sidebar-accent-foreground',
  )

function Sidebar() {
  const runs = useRuns()
  return (
    <aside className="flex w-64 shrink-0 flex-col border-r border-sidebar-border bg-sidebar">
      <div className="px-4 pt-4 pb-2 text-sm font-semibold tracking-tight text-sidebar-foreground">auto_research</div>
      <nav aria-label="Runs" className="flex min-h-0 flex-1 flex-col gap-1 overflow-y-auto px-2 pb-4">
        {/* the links appear together, once the list has answered (or failed) */}
        {!runs.isPending && (
          <NavLink to="/new" className={navItem}>
            <PlusIcon aria-hidden="true" className="size-4" />
            New run
          </NavLink>
        )}
        <div className="mt-3 px-2 text-xs font-medium text-muted-foreground">Runs</div>
        {runs.isError && (
          <p role="alert" className="px-2 text-sm text-destructive">{errorText(runs.error)}</p>
        )}
        {runs.isPending && <p className="px-2 text-sm text-muted-foreground">Loading…</p>}
        {runs.data?.length === 0 && <p className="px-2 text-sm text-muted-foreground">No runs yet</p>}
        {runs.data && runs.data.length > 0 && (
          <ul className="flex flex-col gap-0.5">
            {runs.data.map((run) => (
              <li key={run.run_id}>
                <NavLink to={`/runs/${encodeURIComponent(run.run_id)}`} className={navItem} title={run.question}>
                  <StatusDot value={run.state} />
                  <span className="truncate">{run.question}</span>
                </NavLink>
              </li>
            ))}
          </ul>
        )}
      </nav>
    </aside>
  )
}

function Topbar({ runId, connection }: { runId: string | undefined; connection: Connection }) {
  const streamed = useRunView((s) => (runId === undefined ? null : (s.runs[runId]?.run ?? null)))
  const listed = useRuns().data?.find((r) => r.run_id === runId)
  // the stream's summary is newer than the list's; the list fills in until the stream has sent one
  const run = streamed ?? listed ?? null
  return (
    <header className="flex h-12 shrink-0 items-center gap-3 border-b px-4">
      {runId === undefined ? (
        <h1 className="text-sm font-semibold">New run</h1>
      ) : (
        <>
          {run && <StatusDot value={run.state} />}
          <h1 className="min-w-0 truncate text-sm font-semibold">{run?.question ?? runId}</h1>
          {run && <span className="text-xs text-muted-foreground">{run.state}</span>}
          <span className="ml-auto flex items-center gap-3">
            {connection === 'reconnecting' && (
              <span role="status" className="text-xs text-muted-foreground">Reconnecting…</span>
            )}
            {connection === 'closed' && (
              <span role="status" className="text-xs text-destructive">Disconnected</span>
            )}
            {run && <Cost usd={run.cost_usd} className="text-sm" />}
          </span>
        </>
      )}
    </header>
  )
}
