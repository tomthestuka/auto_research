// Route `/new` (row D; module ui_attention row D: one level, one place): the header (team line; Load, Save, Check,
// Launch), the team map top-down with one dashed "may spawn" box per seat, and the dock on the right, the run level:
// the request, then the problems the last check found. A seat (the unit level) opens in a floating inspector over the
// map, never tabbed with the request. The browser decides nothing about validity: Check and Launch ask the server,
// and its problems (JSON pointers into what was sent) are listed and placed on their seats.
import { useQueryClient } from '@tanstack/react-query'
import { AlertCircle, Armchair, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, Download, Eye, FileUp, FlaskConical, History, LayoutTemplate, Loader2, Play, ShieldCheck } from 'lucide-react'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { ApiError, check as checkTeam, defaultTopology as fetchDefaultTopology, errorText, launchRun, resumeRun, runTopology } from '@/api/client'
import { queryKeys, useDefaultTopology, useRuns, useTemplates } from '@/api/queries'
import { CommandPalette, type PaletteGroup } from '@/common/CommandPalette'
import { FloatingPanel, useWide } from '@/common/FloatingPanel'
import { PanelSplit } from '@/common/PanelSplit'
import { StatusDot } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { AgentMap, DEFINITION_ICON } from '@/map/AgentMap'
import { cn } from '@/lib/utils'
import { useLaunched } from '@/store/launched'
import type { Duplicate, Problem, Problems, Topology } from '@/types/api'
import type { DesignLaunch } from '@/types/view'
import { DuplicateDialog } from './DuplicateDialog'
import { RequestPanel } from './RequestPanel'
import { SeatPanel } from './SeatPanel'
import { createDesignStore, DesignContext, useDesign, useDesignStore } from './store'
import { problemSeat, seatNodeId, sendable, teamMap, toRequest } from './team'

export function NewRunPage() {
  const [store] = useState(createDesignStore)
  return (
    <DesignContext.Provider value={store}>
      <DesignView />
    </DesignContext.Provider>
  )
}

const isDuplicate = (body: unknown): body is Duplicate =>
  typeof body === 'object' && body !== null && 'duplicate' in body && typeof (body as Duplicate).run_id === 'string'
const isProblems = (body: unknown): body is Problems =>
  typeof body === 'object' && body !== null && Array.isArray((body as Problems).problems)

/** A file's text as a topology, or why it is not one this page reads. */
function readTopologyFile(text: string): { topology: Topology } | { refused: string } {
  let data: unknown
  try {
    data = JSON.parse(text)
  } catch (error) {
    return { refused: `The file is not valid JSON: ${(error as Error).message}` }
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) return { refused: 'The file holds no topology: a JSON object is expected.' }
  const version = (data as { schema_version?: unknown }).schema_version
  if (version !== undefined && version !== 1) {
    return { refused: `The file's schema_version ${JSON.stringify(version)} is not one this page reads (1).` }
  }
  const seats = (data as { seats?: unknown }).seats
  if (!Array.isArray(seats)) return { refused: 'The file holds no topology: it has no seats list.' }
  const bad = seats.findIndex((seat) => typeof seat !== 'object' || seat === null || Array.isArray(seat))
  if (bad >= 0) return { refused: `The file's seat ${bad} is not an object.` }
  return { topology: data as Topology }
}

/** Check and Launch: both send what the page holds now; a result answered after a later edit is dropped. */
function useCheckAndLaunch() {
  const store = useDesignStore()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const [dup, setDup] = useState<{ duplicate: Duplicate; body: DesignLaunch } | null>(null)
  const [busy, setBusy] = useState(false)

  const body = useCallback((): DesignLaunch | null => {
    const s = store.getState()
    return s.topology ? { request: toRequest(s.request), topology: sendable(s.topology), channel: s.channel } : null
  }, [store])

  /** Posts the check: the problems it found, what was checked and whether the page still holds it (an answer to
   *  an older draft is not shown); null when it could not be asked (the reason shown). */
  const runCheck = useCallback(async (): Promise<{ problems: Problem[]; sent: DesignLaunch; current: boolean } | null> => {
    const sent = body()
    if (!sent) return null
    const revision = store.getState().revision
    store.getState().setCheck({ state: 'checking' })
    try {
      const problems = await checkTeam({ request: sent.request, topology: sent.topology, channel: sent.channel })
      const current = store.getState().revision === revision
      if (current) store.getState().setCheck({ state: 'done', problems })
      return { problems, sent, current }
    } catch (error) {
      if (store.getState().revision === revision) store.getState().setCheck({ state: 'idle' })
      toast.error('The check could not be run.', { description: errorText(error) })
      return null
    }
  }, [body, store])

  const opened = useCallback((runId: string) => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.runs, exact: true })
    navigate(`/runs/${encodeURIComponent(runId)}`)
  }, [navigate, queryClient])

  /** Posts the launch; 409 opens the duplicate dialog, 422 lists the problems as the check's. */
  const post = useCallback(async (launch: DesignLaunch) => {
    const revision = store.getState().revision
    try {
      const launched = await launchRun(launch)
      useLaunched.getState().put(launched.run_id, launch.request.question)
      setDup(null)
      opened(launched.run_id)
    } catch (error) {
      if (error instanceof ApiError && error.status === 409 && isDuplicate(error.body)) {
        setDup({ duplicate: error.body, body: launch })
      } else if (error instanceof ApiError && error.status === 422 && isProblems(error.body)) {
        setDup(null)
        if (store.getState().revision === revision) store.getState().setCheck({ state: 'done', problems: error.body.problems })
        toast.error('Launch refused: fix the problems listed.')
      } else {
        setDup(null)
        toast.error('The run could not be launched.', { description: errorText(error) })
        // a backend past its launch wait may still start (main's ruling F2): ask for the runs list now
        void queryClient.invalidateQueries({ queryKey: queryKeys.runs, exact: true })
      }
    }
  }, [opened, queryClient, store])

  const launch = useCallback(async () => {
    const s = store.getState()
    if (!s.request.question.trim()) {
      toast.error('Write a question first.')
      s.select(null)
      return
    }
    setBusy(true)
    try {
      const checked = await runCheck()
      if (checked === null) return
      if (!checked.current) {
        toast.error('The team or request changed while it was checked; press Launch again.')
        return
      }
      if (checked.problems.length > 0) {
        toast.error('Launch refused: fix the problems the check found.')
        return
      }
      // exactly what was checked
      await post(checked.sent)
    } finally {
      setBusy(false)
    }
  }, [body, post, runCheck, store])

  const dialog = (
    <DuplicateDialog
      dup={dup?.duplicate ?? null}
      busy={busy}
      onClose={() => setDup(null)}
      onOpen={(runId) => {
        setDup(null)
        opened(runId)
      }}
      onResume={async (runId) => {
        setBusy(true)
        try {
          await resumeRun(runId)
          setDup(null)
          opened(runId)
        } catch (error) {
          toast.error('The run could not be resumed.', { description: errorText(error) })
        } finally {
          setBusy(false)
        }
      }}
      onNew={async () => {
        if (!dup) return
        setBusy(true)
        try {
          await post({ ...dup.body, new_id: true })
        } finally {
          setBusy(false)
        }
      }}
    />
  )
  return { runCheck: async () => void (await runCheck()), launch, busy, dialog }
}

/** Load: the default team, a file, or a past run's recorded team and question. The past runs open in the same menu
 *  (a drill-down rather than a flyout submenu, which closes on its way to the pointer where no layout exists). */
function LoadMenu({ onFile, disabled }: { onFile(): void; disabled: boolean }) {
  const load = useDesign((s) => s.load)
  const queryClient = useQueryClient()
  const runs = useRuns()
  const [view, setView] = useState<'main' | 'runs'>('main')
  const fromDefault = async () => {
    try {
      const topology = await queryClient.fetchQuery({ queryKey: queryKeys.design('default-topology'), queryFn: fetchDefaultTopology, staleTime: Infinity })
      load(topology, 'the default team')
    } catch (error) {
      toast.error('The default team could not be read.', { description: errorText(error) })
    }
  }
  const fromRun = async (runId: string, question: string | null | undefined) => {
    try {
      const topology = await queryClient.fetchQuery({ queryKey: queryKeys.runTopology(runId), queryFn: () => runTopology(runId) })
      load(topology, `run ${runId}`, question ?? undefined)
    } catch (error) {
      toast.error(`The team of run ${runId} could not be read.`, { description: errorText(error) })
    }
  }
  return (
    <DropdownMenu onOpenChange={(open) => !open && setView('main')}>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" disabled={disabled}><LayoutTemplate /> Load <ChevronDown className="opacity-60" /></Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80">
        {view === 'main' ? (
          <>
            <DropdownMenuLabel className="text-xs text-muted-foreground">Load a team</DropdownMenuLabel>
            <DropdownMenuItem onSelect={() => void fromDefault()}><LayoutTemplate /> Default team</DropdownMenuItem>
            <DropdownMenuItem onSelect={onFile}><FileUp /> From a file…</DropdownMenuItem>
            <DropdownMenuItem
              onSelect={(event) => {
                // the menu stays open on the list of runs
                event.preventDefault()
                setView('runs')
              }}
            >
              <History /> From a past run <ChevronRight className="ml-auto opacity-60" />
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <p className="px-2 py-1 text-[11px] leading-snug text-muted-foreground">A past run loads its question and the team it recorded.</p>
          </>
        ) : (
          <>
            <DropdownMenuItem
              onSelect={(event) => {
                event.preventDefault()
                setView('main')
              }}
            >
              <ChevronLeft /> Back
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuLabel className="text-xs text-muted-foreground">A past run's team and question</DropdownMenuLabel>
            {runs.isError && <p className="px-2 py-1.5 text-[12px] text-destructive">{errorText(runs.error)}</p>}
            {runs.isPending && <p className="px-2 py-1.5 text-[12px] text-muted-foreground">Loading the runs…</p>}
            {runs.data?.length === 0 && <p className="px-2 py-1.5 text-[12px] text-muted-foreground">No runs yet</p>}
            {runs.data?.map((r) => (
              <DropdownMenuItem key={r.id} onSelect={() => void fromRun(r.id, r.question)}>
                <StatusDot value={r.state} live={false} />
                <span className="truncate">{r.question || r.id}</span>
              </DropdownMenuItem>
            ))}
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

function save(topology: Topology) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(topology, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${topology.name || 'topology'}.json`
  document.body.append(link)
  link.click()
  link.remove()
  // after the click has handed the download over
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

function ProblemsBar() {
  const check = useDesign((s) => s.check)
  const select = useDesign((s) => s.select)
  if (check.state === 'idle') return null
  if (check.state === 'checking') {
    return (
      <div role="status" className="flex items-center gap-2 border-t bg-background px-4 py-2.5 text-[13px] text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Checking the team against the run's configuration…
      </div>
    )
  }
  const { problems } = check
  return (
    <section aria-label="Problems" className={cn('max-h-[45%] shrink-0 overflow-y-auto border-t bg-background', problems.length > 0 && 'border-destructive/30')}>
      {problems.length === 0 ? (
        <p className="flex items-center gap-2 px-4 py-2.5 text-[13px]">
          <CheckCircle2 className="size-4 shrink-0 text-status-filed" />
          <span><span>No problems found</span><span className="text-muted-foreground">: the team is ready to launch.</span></span>
        </p>
      ) : (
        <>
          <p className="sticky top-0 flex items-center gap-2 border-b bg-background px-4 py-2 text-[13px] font-medium text-destructive">
            <AlertCircle className="size-4" /> {problems.length} problem{problems.length > 1 ? 's' : ''} to fix before launch
          </p>
          <ul className="divide-y">
            {problems.map((p, i) => (
              <li key={`${p.path}-${i}`}>
                <button type="button" className="flex w-full flex-col gap-0.5 px-4 py-2 text-left hover:bg-muted/60" onClick={() => select(problemSeat(p))}>
                  <span className="shrink-0 pt-px font-mono text-[11.5px] leading-snug text-muted-foreground">
                    {/* a long pointer wraps after a slash, never inside a name (the text stays the pointer) */}
                    {p.path.split('/').map((part, k) => <Fragment key={k}>{k > 0 && <>/<wbr /></>}{part}</Fragment>)}
                  </span>
                  <span className="text-[12.5px] leading-snug">{p.message}</span>
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}

function OverseerNote() {
  return (
    <div className="w-[210px] rounded-xl border bg-card/90 px-3 py-2 text-muted-foreground shadow-xs backdrop-blur">
      <div className="flex items-center gap-1.5 text-[12px] font-medium text-foreground/80"><Eye className="size-3.5" /> overseer</div>
      <p className="mt-0.5 text-[10.5px] leading-snug">every run · reviews each spawn before it starts</p>
    </div>
  )
}

function TeamMap() {
  const topology = useDesign((s) => s.topology)
  const check = useDesign((s) => s.check)
  const selected = useDesign((s) => s.selected)
  const select = useDesign((s) => s.select)
  // the panel takes the map's pane only from xl; below it the panel takes the request's place
  const wide = useWide()
  const templates = useTemplates()
  const problems = check.state === 'done' ? check.problems : NO_PROBLEMS
  const { nodes, edges } = useMemo(
    () => (topology ? teamMap(topology, templates.data, problems) : { nodes: [], edges: [] }),
    [topology, templates.data, problems],
  )
  const onSelect = useCallback((id: string | null) => {
    if (id === null) return select(null)
    const match = /^seat:(\d+)$/.exec(id)
    if (match) select(Number(match[1]))
  }, [select])
  return (
    <AgentMap nodes={nodes} edges={edges} selected={selected === null ? null : seatNodeId(selected)} onSelect={onSelect} label="Team map" direction="TB" live={false} beside={selected !== null && wide} />
  )
}
const NO_PROBLEMS: Problem[] = []

/** The open seat's panel (`PanelSplit` places it): "Close seat" and Escape close it. */
function SeatInspector() {
  const selected = useDesign((s) => s.selected)
  const seat = useDesign((s) => (s.selected === null ? undefined : s.topology?.seats[s.selected]))
  const select = useDesign((s) => s.select)
  const count = useDesign((s) => (s.check.state === 'done' && s.selected !== null
    ? s.check.problems.filter((p) => problemSeat(p) === s.selected).length
    : 0))
  if (selected === null || seat === undefined) return null
  const Icon = DEFINITION_ICON[seat.definition] ?? FlaskConical
  return (
    <FloatingPanel
      key={selected}
      label={`Seat ${seat.name}`}
      closeLabel="Close seat"
      backTo="Request"
      onClose={() => select(null)}
      title={(
        <>
          <Icon aria-hidden="true" className="size-3.5 shrink-0" />
          <span className="truncate text-foreground">{seat.name}</span>
          <span className="shrink-0 font-normal">· {seat.parent == null ? 'the root' : `under ${seat.parent}`}</span>
          {count > 0 && <span className="grid h-4 min-w-4 shrink-0 place-items-center rounded-full bg-destructive px-1 text-[10px] font-semibold text-primary-foreground">{count}</span>}
        </>
      )}
    >
      <SeatPanel index={selected} />
    </FloatingPanel>
  )
}

/** The dock: the run level, always (the request, then the last check's problems); never tabbed with a seat. */
function Dock() {
  return (
    <aside className="flex w-[340px] shrink-0 flex-col border-l bg-background xl:w-[400px]">
      <section aria-labelledby="request-heading" className="flex min-h-0 flex-1 flex-col">
        <h2 id="request-heading" className="flex h-11 shrink-0 items-center border-b px-5 text-[13px] font-medium">Request</h2>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5"><RequestPanel /></div>
      </section>
      <ProblemsBar />
    </aside>
  )
}

/** The page's palette groups (row P): "Seats" (each seat: its form) and "Team" (Check, Launch: the header's own). */
function DesignPalette({ onCheck, onLaunch, disabled }: { onCheck(): void; onLaunch(): void; disabled: boolean }) {
  const seats = useDesign((s) => s.topology?.seats)
  const select = useDesign((s) => s.select)
  const groups = useMemo<PaletteGroup[]>(() => [
    {
      heading: 'Seats',
      items: (seats ?? []).map((seat, i) => ({
        id: `seat-${i}`, label: seat.name, detail: seat.definition, icon: <Armchair />, onSelect: () => select(i),
      })),
    },
    {
      heading: 'Team',
      items: [
        { id: 'check', label: 'Check', icon: <ShieldCheck />, disabled: !seats || disabled, onSelect: onCheck },
        { id: 'launch', label: 'Launch', icon: <Play />, disabled: !seats || disabled, onSelect: onLaunch },
      ],
    },
  ], [disabled, onCheck, onLaunch, seats, select])
  return <CommandPalette groups={groups} />
}

function DesignView() {
  const store = useDesignStore()
  const topology = useDesign((s) => s.topology)
  const source = useDesign((s) => s.source)
  const loadError = useDesign((s) => s.loadError)
  const checking = useDesign((s) => s.check.state === 'checking')
  const seatOpen = useDesign((s) => s.selected !== null && s.topology?.seats[s.selected] !== undefined)
  const defaults = useDefaultTopology()
  const fileInput = useRef<HTMLInputElement>(null)
  const { runCheck, launch, busy, dialog } = useCheckAndLaunch()

  // the page opens on the default team
  useEffect(() => {
    if (defaults.data && store.getState().topology === null) store.getState().load(defaults.data, 'the default team')
  }, [defaults.data, store])

  const onFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const input = event.currentTarget
    const file = input.files?.[0]
    if (!file) return
    const text = await file.text()
    // the same file may be chosen again
    input.value = ''
    const read = readTopologyFile(text)
    if ('refused' in read) store.getState().setLoadError(read.refused)
    else store.getState().load(read.topology, file.name)
  }

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      {/* the page's header: no banner landmark (the shell has none; F2) */}
      <div className="flex h-14 shrink-0 items-center gap-3 border-b px-5">
        <div className="min-w-0">
          <h1 className="text-[15px] leading-5 font-semibold">New run</h1>
          <p className="truncate text-[12px] leading-4 text-muted-foreground">
            {topology
              ? <>Team: <span className="font-medium text-foreground/80">{topology.name}</span> · {topology.seats.length} seat{topology.seats.length === 1 ? '' : 's'} · from {source}</>
              : 'Loading the default team…'}
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <LoadMenu onFile={() => fileInput.current?.click()} disabled={checking || busy} />
          <input ref={fileInput} type="file" accept=".json,application/json" aria-label="Topology file" className="sr-only" tabIndex={-1} disabled={checking || busy} onChange={(e) => void onFile(e)} />
          <Button variant="outline" size="sm" disabled={!topology} onClick={() => topology && save(sendable(topology))}><Download /> Save</Button>
          <Button variant="outline" size="sm" disabled={!topology || checking || busy} onClick={() => void runCheck()}>
            {checking && !busy ? <Loader2 className="animate-spin" /> : <ShieldCheck />} Check
          </Button>
          <Button size="sm" disabled={!topology || checking || busy} onClick={() => void launch()}>
            {busy ? <Loader2 className="animate-spin" /> : <Play />} Launch
          </Button>
        </div>
      </div>
      {loadError && (
        <div role="alert" className="flex items-center gap-2 border-b border-destructive/30 bg-destructive/5 px-5 py-2 text-[13px] text-destructive">
          <AlertCircle className="size-4 shrink-0" /> <span className="min-w-0 flex-1">{loadError}</span>
          <Button variant="ghost" size="sm" onClick={() => store.getState().setLoadError(null)}>Dismiss</Button>
        </div>
      )}
      <PanelSplit
        id="new-run"
        map={(
          <section className="flex min-w-0 flex-1 flex-col bg-canvas">
            <div className="relative min-h-0 flex-1">
              {defaults.isError && !topology ? (
                <p role="alert" className="p-5 text-[13px] text-destructive">The default team could not be read: {errorText(defaults.error)}</p>
              ) : (
                <TeamMap />
              )}
              <div className="pointer-events-none absolute top-3 left-3 flex max-w-[calc(100%-250px)] flex-wrap items-center gap-x-4 gap-y-1 rounded-md bg-canvas/85 px-2 py-1 text-[11px] text-muted-foreground backdrop-blur">
                <span className="flex items-center gap-1.5">
                  <svg width="22" height="6" aria-hidden="true"><line x1="0" y1="3" x2="22" y2="3" stroke="currentColor" strokeWidth="1.5" /></svg>
                  starting child
                </span>
                <span className="flex items-center gap-1.5">
                  <svg width="22" height="6" aria-hidden="true"><line x1="0" y1="3" x2="22" y2="3" stroke="currentColor" strokeWidth="1.2" strokeDasharray="4 3" /></svg>
                  may spawn
                </span>
                <span>Click a seat to edit it.</span>
              </div>
              <div className="absolute top-3 right-3"><OverseerNote /></div>
            </div>
          </section>
        )}
        panel={seatOpen ? <SeatInspector /> : null}
        dock={<Dock />}
      />
      {dialog}
      <DesignPalette onCheck={() => void runCheck()} onLaunch={() => void launch()} disabled={checking || busy} />
    </div>
  )
}
