// The shell (row F; laid out as ui/mockup's, row F2): the sidebar beside the routed page, which owns its header.
// Sidebar (shadcn's `Sidebar collapsible="icon"`, module ui_attention row C): a header with the app's name and the
// button "Collapse sidebar" / "Expand sidebar"; nav "Runs" holding the "New run" link and one link per run (name =
// its question, a StatusDot of its state, aria-current="page" when open), grouped Today / Yesterday / Earlier,
// "No runs yet" when empty; the open run's entry shows its live state and cost from the stream, "listening" /
// "Reconnecting…" / "Disconnected" and the reason of a stream the server ended with an error; "needs you" on a run
// whose question or report waits for the human (row A, `Attention`), which also keeps the page title's count; a
// footer with the server's address and the light/dark switch. Collapsed to its icon rail, every link keeps its
// whole name (the words visually hidden): a run shows its state dot and a needs-you mark, its question in a
// tooltip. Open or closed: the person's choice (store/sidebar.ts), else open from 1280px (main's ruling 5).
// The shell opens the event stream of the run in the URL (useRunStream), so pages never open one.
import { CircleAlert, MessageCircleQuestion, Moon, Plus, Radio, Sun, Waypoints } from 'lucide-react'
import { useLayoutEffect, useSyncExternalStore, type ReactNode } from 'react'
import { NavLink, Outlet, useLocation, useMatch } from 'react-router'
import { errorText } from '@/api/client'
import type { Connection } from '@/api/events'
import { useRunSummary, useRuns } from '@/api/queries'
import { useRunStream } from '@/api/stream'
import { formatCost } from '@/common/Cost'
import { StatusDot, statusWords } from '@/common/StatusDot'
import {
  Sidebar, SidebarFooter, SidebarGroup, SidebarGroupLabel, SidebarHeader, SidebarMenu, SidebarMenuButton, SidebarMenuItem,
  SidebarProvider, SidebarTrigger, useSidebar,
} from '@/components/ui/sidebar'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { isLaunching, useRunView } from '@/store/runView'
import { useLaunched } from '@/store/launched'
import { WIDE, readSidebarChoice, useSidebarChoice } from '@/store/sidebar'
import { useTheme, type Theme } from '@/store/theme'
import type { RunListItem } from '@/types/api'
import { Attention, useWaiting } from './Attention'
import { ErrorBoundary } from './ErrorBoundary'

export function AppShell({ children }: { children?: ReactNode }) {
  const runId = useMatch('/runs/:runId')?.params.runId
  const connection = useRunStream(runId)
  const { pathname } = useLocation()
  const [open, setOpen] = useSidebarOpen()
  return (
    <SidebarProvider open={open} onOpenChange={setOpen} className="h-svh overflow-hidden bg-background text-foreground">
      <Attention openRun={runId} />
      <RunsSidebar openRun={runId} connection={connection} />
      <main className="flex min-w-0 flex-1 overflow-auto">
        <ErrorBoundary resetKey={pathname}>{children ?? <Outlet />}</ErrorBoundary>
      </main>
    </SidebarProvider>
  )
}

function subscribeWide(onChange: () => void): () => void {
  const query = window.matchMedia?.(WIDE)
  // Safari before 14 has only the older addListener
  if (query?.addEventListener) query.addEventListener('change', onChange)
  else query?.addListener?.(onChange)
  return () => {
    if (query?.removeEventListener) query.removeEventListener('change', onChange)
    else query?.removeListener?.(onChange)
  }
}

/** Whether the sidebar is open: folded while a floating panel is open (until the person opens it), else the person's
 *  choice, else whether the viewport is `xl` wide (followed live); and
 *  the setter, which keeps the choice. The kept choice is read again when the shell mounts. */
function useSidebarOpen(): [boolean, (open: boolean) => void] {
  const choice = useSidebarChoice((s) => s.open)
  const folded = useSidebarChoice((s) => s.folded)
  const setOpen = useSidebarChoice((s) => s.setOpen)
  const wide = useSyncExternalStore(subscribeWide, () => window.matchMedia?.(WIDE).matches ?? true)
  useLayoutEffect(() => {
    useSidebarChoice.setState({ open: readSidebarChoice() })
  }, [])
  return [!folded && (choice ?? wide), setOpen]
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
function grouped(runs: RunListItem[]): [Day, RunListItem[]][] {
  const groups: [Day, RunListItem[]][] = []
  for (const run of runs) {
    const day = dayOf(run.started)
    const last = groups.at(-1)
    if (last && last[0] === day) last[1].push(run)
    else groups.push([day, [run]])
  }
  return groups
}

/** Hidden from sight on the collapsed rail, still read (the links keep their whole names). */
const RAIL_HIDDEN = 'group-data-[collapsible=icon]:sr-only'

function RunsSidebar({ openRun, connection }: { openRun: string | undefined; connection: Connection }) {
  const runs = useRuns()
  const waiting = useWaiting(openRun)
  const { open } = useSidebar()
  const isNew = useMatch('/new') !== null
  return (
    <Sidebar collapsible="icon" className="border-sidebar-border">
      <SidebarHeader className="h-14 flex-row items-center gap-2.5 px-4 py-0 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0">
        <span aria-hidden="true" className="grid size-7 shrink-0 place-items-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground group-data-[collapsible=icon]:hidden">
          <Waypoints className="size-4" />
        </span>
        <span className="truncate text-[15px] font-semibold tracking-tight group-data-[collapsible=icon]:hidden">auto_research</span>
        <SidebarTrigger
          aria-label={open ? 'Collapse sidebar' : 'Expand sidebar'}
          title={open ? 'Collapse sidebar' : 'Expand sidebar'}
          className="ml-auto text-muted-foreground group-data-[collapsible=icon]:ml-0"
        />
      </SidebarHeader>
      <nav aria-label="Runs" className="flex min-h-0 flex-1 flex-col">
        {/* the links appear together, once the list has answered (or failed) */}
        {!runs.isPending && (
          <SidebarMenu className="px-3 pb-2 group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:px-2">
            <SidebarMenuItem className="w-full group-data-[collapsible=icon]:w-auto">
              <SidebarMenuButton
                asChild
                isActive={isNew}
                tooltip="New run"
                className="h-9 rounded-lg border border-sidebar-border bg-background px-3 font-medium shadow-xs data-[active=true]:border-transparent data-[active=true]:shadow-none"
              >
                <NavLink to="/new">
                  <Plus aria-hidden="true" />
                  <span>New run</span>
                </NavLink>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        )}
        {/* the rail scrolls without a scrollbar, which would squeeze its 32px links */}
        <div className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto px-3 pb-3 group-data-[collapsible=icon]:px-1.5 group-data-[collapsible=icon]:[scrollbar-width:none]">
          {runs.isPending && <p className={cn('px-2 py-6 text-center text-[13px] text-muted-foreground', RAIL_HIDDEN)}>Loading…</p>}
          {runs.isError && (
            <p role="alert" className="flex items-start gap-1.5 px-2 py-2 text-[13px] text-destructive group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0">
              <CircleAlert aria-hidden="true" className="mt-0.5 hidden size-4 shrink-0 group-data-[collapsible=icon]:block" />
              <span className={RAIL_HIDDEN}>{errorText(runs.error)}</span>
            </p>
          )}
          {runs.data?.length === 0 && <p className={cn('px-2 py-6 text-center text-[13px] text-muted-foreground', RAIL_HIDDEN)}>No runs yet</p>}
          {/* the open run before the list holds it (just launched): drawn on its own, so its state shows */}
          {runs.data && openRun !== undefined && !runs.data.some((r) => r.id === openRun) && (
            <div className="mt-3">
              <OpenRunEntry run={{ id: openRun, state: 'absent' }} connection={connection} waiting={waiting.of({ id: openRun })} />
            </div>
          )}
          {runs.data && grouped(runs.data).map(([day, list], i) => (
            <SidebarGroup key={`${day}-${i}`} className="mt-3 p-0">
              <SidebarGroupLabel className="h-auto px-2 pb-1 text-[11px] tracking-wide text-muted-foreground group-data-[collapsible=icon]:mt-0 group-data-[collapsible=icon]:hidden">{day}</SidebarGroupLabel>
              <ul className="space-y-px">
                {list.map((run) => (
                  <li key={run.id}>
                    {run.id === openRun
                      ? <OpenRunEntry run={run} connection={connection} waiting={waiting.of(run)} />
                      : <RunEntry run={run} waiting={waiting.of(run)} />}
                  </li>
                ))}
              </ul>
            </SidebarGroup>
          ))}
        </div>
      </nav>
      <SidebarFooter className="p-0">
        <Footer />
      </SidebarFooter>
    </Sidebar>
  )
}

/** The open run's entry: its state and cost as the stream last told them, and why its stream ended if the server
 *  ended it with an error. */
function OpenRunEntry({ run, connection, waiting }: { run: RunListItem; connection: Connection; waiting: number }) {
  const streamed = useRunView((s) => s.runs[run.id]?.run ?? null)
  const launch = useRunView((s) => s.runs[run.id]?.launch ?? null)
  const launchedQuestion = useLaunched((s) => s.questions[run.id] ?? null)
  const summary = useRunSummary(run.id) ?? { ...run, ...streamed }
  const launching = isLaunching(launch, summary)
  const live = { ...summary, launching, question: summary.question ?? (launching ? launchedQuestion : null) }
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
  run: RunListItem
  connection?: Connection
  streamError?: string | null
  /** Questions and reports of this run waiting for the human. */
  waiting?: number
}) {
  const { state } = useSidebar()
  const collapsed = state === 'collapsed'
  const active = useMatch('/runs/:runId')?.params.runId === run.id
  const question = run.question ?? run.id
  const note =
    connection === 'reconnecting' ? 'Reconnecting…'
      : connection === 'closed' ? 'Disconnected'
        : connection === 'live' && run.state === 'running' ? 'listening'
          : null
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        {/* a string className: the tooltip's trigger merges it (a function would be stringified) */}
        <NavLink
          to={`/runs/${encodeURIComponent(run.id)}`}
          title={collapsed ? undefined : question}
          className={cn(
            'group/run flex w-full items-start gap-2.5 rounded-lg px-2 py-1.5 text-left outline-none transition-colors hover:bg-sidebar-accent/70 focus-visible:ring-2 focus-visible:ring-sidebar-ring',
            'group-data-[collapsible=icon]:size-8 group-data-[collapsible=icon]:items-center group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:p-0',
            active && 'bg-sidebar-accent hover:bg-sidebar-accent',
          )}
        >
          <span className="relative mt-[7px] inline-flex group-data-[collapsible=icon]:mt-0">
            <StatusDot value={run.state} className="group-data-[collapsible=icon]:size-2.5" />
            {waiting > 0 && (
              // the rail's needs-you mark; the words stay in the link's name (NeedsYou below)
              <span aria-hidden="true" className="absolute -top-1 -right-1.5 hidden size-2 rounded-full bg-status-waiting ring-2 ring-sidebar group-data-[collapsible=icon]:block" />
            )}
          </span>
          <span className={cn('min-w-0 flex-1', RAIL_HIDDEN)}>
            <span className={cn('block truncate text-[13px] leading-5', active ? 'font-medium text-sidebar-accent-foreground' : 'text-sidebar-foreground/90')}>
              {question}
            </span>
            {/* wraps on a narrow sidebar: "needs you" and the stream's note keep whole */}
            <span className="flex flex-wrap items-center gap-x-1.5 text-[11px] leading-4 text-muted-foreground">
              <span className="capitalize">{run.launching && run.state === 'running' ? 'Launching' : statusWords(run.state)}</span>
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
        </NavLink>
      </TooltipTrigger>
      {/* on the rail only: the open sidebar shows the question itself */}
      <TooltipContent side="right" align="center" hidden={!collapsed} className="max-w-72">
        <p>{question}</p>
        {waiting > 0 && <p className="mt-0.5 font-medium">needs you{waiting > 1 ? ` (${waiting})` : ''}</p>}
        {streamError && <p className="mt-0.5">{streamError}</p>}
      </TooltipContent>
    </Tooltip>
  )
}

function Footer() {
  const { theme, setTheme } = useTheme()
  const themes: [Theme, typeof Sun, string][] = [['light', Sun, 'Light theme'], ['dark', Moon, 'Dark theme']]
  return (
    <div className="flex items-center justify-between border-t border-sidebar-border px-4 py-2.5 group-data-[collapsible=icon]:justify-center group-data-[collapsible=icon]:px-0">
      <span className={cn('inline-flex items-center gap-1.5 text-[11px] text-muted-foreground', RAIL_HIDDEN)} title="The UI server this page talks to">
        <span aria-hidden="true" className="size-1.5 rounded-full bg-status-filed" /> {window.location.host}
      </span>
      <div className="flex rounded-md border border-sidebar-border p-0.5 group-data-[collapsible=icon]:flex-col" role="group" aria-label="Theme">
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
