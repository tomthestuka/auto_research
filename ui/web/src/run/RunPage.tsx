// Route `/runs/:runId` (row R, on ui/mockup's run page; laid out by module ui_attention row A: "one level, one
// place"). The run level lives in fixed chrome: the top bar (the question, state, run id, start, channel and
// cost, the Report menu, Resume (only when the server marks the run resumable) or Stop (while it runs), each behind
// a confirmation, and "Commands" opening the palette) and the dock on the right (`Dock`: the thread with the human
// and what needs the human). The unit level is a pane between them (module ui_launch_nav row P1, `PanelSplit`): the
// selected unit's session (`?unit=<instance>`) in a `FloatingPanel`, beside the map from xl and in the dock's place below. The command palette (row P) holds the run's commands: Ask status, Stop run or Resume run
// (behind the same confirmations), its reports, each agent, Steer <agent>…, and a typed "/" command run through the
// dock's handler (`runCommand`), its hints under the dock's box. A Reply in the thread opens the asker's panel, its
// box focused and addressed to that entry (module announce). The shell opens the run's stream; this page reads
// the store and the run's summary.
import { useQueryClient } from '@tanstack/react-query'
import { Bot, ChevronDown, FileText, Loader2, MessageSquareShare, OctagonX, RotateCcw, Activity } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate, useParams, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { errorText, resumeRun, status, stop } from '@/api/client'
import { queryKeys, useRun, useRunSummary } from '@/api/queries'
import { reopenRunStream } from '@/api/stream'
import { CommandPalette, type PaletteGroup } from '@/common/CommandPalette'
import { ConfirmPopover } from '@/common/ConfirmPopover'
import { Cost } from '@/common/Cost'
import { FloatingPanel, useWide } from '@/common/FloatingPanel'
import { PanelSplit } from '@/common/PanelSplit'
import { RunStatePill, StatusDot } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useLaunched, useLaunchedQuestion } from '@/store/launched'
import { usePalette } from '@/store/palette'
import { isLaunching, neverStarted, useRunView } from '@/store/runView'
import { draftKey, useSteerDraft } from '@/store/steerDraft'
import type { ConversationEntry, LinkUpdate, RunListItem, StopUpdate, UnitUpdate } from '@/types/api'
import { commandOf, runCommand } from './command'
import { Dock, openQuery, questionOf, waitingCount } from './Dock'
import { Launching } from './Launching'
import { REPORT_FILES, dateTime, reportFileUrl, showError, showReply } from './notify'
import { LinkPanel, linkPanelLabel } from './LinkPanel'
import { linkLabel, linkNodeId, RunMap } from './RunMap'
import { SessionPanel } from './SessionPanel'
import { Stopping } from './Stopping'

const NO_UNITS: Record<string, UnitUpdate> = {}
const NO_LINKS: Record<string, LinkUpdate> = {}
const NO_ENTRIES: ConversationEntry[] = []

/** The human channel in words. */
function channelWords(run: RunListItem): string {
  if (run.attended === false || run.channel === 'none') return 'unattended'
  switch (run.channel) {
    case 'ui': return 'this page'
    case 'telegram': return 'Telegram + this page'
    case 'cli': return 'terminal + this page'
    default: return run.channel ?? ''
  }
}

function ReportMenu({ run }: { run: RunListItem }) {
  const versions = [...(run.reports ?? [])].sort((a, b) => b - a)
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" disabled={versions.length === 0}>
          <FileText /> Report{versions.length ? ` v${versions[0]}` : ''} <ChevronDown className="opacity-60" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        {versions.map((v, i) => (
          <div key={v}>
            {i > 0 && <DropdownMenuSeparator />}
            <DropdownMenuLabel className="text-xs text-muted-foreground">Version {v}{i === 0 ? ' · latest' : ''}</DropdownMenuLabel>
            {REPORT_FILES.map((file) => (
              <DropdownMenuItem key={file} asChild>
                {/* a new tab, never framed; noopener: the report cannot reach this page */}
                <a href={reportFileUrl(run.id, v, file)} target="_blank" rel="noopener noreferrer" className="font-mono text-[12px]">
                  {file}
                </a>
              </DropdownMenuItem>
            ))}
          </div>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** A thread entry's words as plain text (a box reads as its shown value). */
const plainText = (entry: ConversationEntry) => entry.text.map((s) => ('shown' in s ? s.shown : s.text)).join('')

/** The stop request in this tab: in flight, or answered (`ok` false: the route's own words, with Retry). */
type StopRequest = { phase: 'sending'; from: number } | { phase: 'answered'; from: number; ok: boolean; text: string }

function Header({ run, launching, launchedQuestion, stopRequest, stopState, resuming, onStop, onRetryStop, onResume }: {
  run: RunListItem
  /** The run has not started: its launch is streaming. */
  launching: boolean
  /** The question this browser launched, until the run's own summary carries it. */
  launchedQuestion: string | null
  stopRequest: StopRequest | null
  /** The stream's stop (`stop.state`), null before one. */
  stopState: StopUpdate['state'] | null
  resuming: boolean
  onStop(): void
  onRetryStop(): void
  onResume(): void
}) {
  const running = run.state === 'running'
  const title = run.question ?? (launching ? (launchedQuestion ?? `Launching run ${run.id}`) : run.id)
  const failed = stopRequest?.phase === 'answered' && !stopRequest.ok
  // the stream says the run is closing: its card has the steps, this button the state
  const closing = stopState === 'requested' || stopState === 'stopping'
  // in flight, or the stream says the run is closing; a run that ended is not stopping
  const stopping = running && (stopRequest?.phase === 'sending' || closing)
  return (
    <header className="flex min-h-14 shrink-0 items-center gap-4 border-b px-5 py-2">
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-[15px] leading-5 font-semibold" title={title}>
          {title}
        </h1>
        <p className="mt-0.5 flex flex-wrap items-center gap-2 text-[12px] text-muted-foreground">
          <RunStatePill value={run.state} live={running} words={launching ? 'Launching' : undefined} />
          {/* a run id is a 32-character hash: its head identifies it at a glance, the whole id on hover */}
          <span className="max-w-[12ch] truncate font-mono text-[11px]" title={run.id}>{run.id}</span>
          {run.started && <><span aria-hidden="true">·</span><span>started {dateTime(run.started)}</span></>}
          <span aria-hidden="true">·</span>
          <span>{channelWords(run)}</span>
        </p>
      </div>
      <div className="text-right">
        <Cost usd={run.cost_usd ?? 0} className="block font-mono text-[15px] font-semibold tabular-nums" />
        <p className="text-[11px] text-muted-foreground">spent</p>
      </div>
      <div className="flex items-center gap-2">
        <ReportMenu run={run} />
        {(run.resumable === true || resuming) && (
          <Button size="sm" disabled={resuming} onClick={onResume}>
            {resuming ? <Loader2 className="animate-spin" /> : <RotateCcw />} {resuming ? 'Resuming…' : 'Resume'}
          </Button>
        )}
        {(running || stopping) && (
          <Button variant="outline" size="sm" className="hover:border-destructive/40 hover:text-destructive" disabled={stopping} onClick={onStop}>
            {stopping ? <Loader2 className="animate-spin" /> : <OctagonX />} {stopping ? 'Stopping…' : 'Stop'}
          </Button>
        )}
        {/* what the stop request is doing, in the route's own words; once the run answers the map says the rest */}
        {stopRequest && !closing && (stopRequest.phase === 'sending' || failed || stopState === null) && (
          <div role="status" aria-label="Stop" className={`flex max-w-72 items-center gap-2 text-[12px] leading-4 ${failed ? 'text-destructive' : 'text-muted-foreground'}`}>
            <span>{stopRequest.phase === 'sending' ? 'Stop sent. Waiting for the run to confirm.' : stopRequest.text}</span>
            {failed && <Button variant="outline" size="sm" className="h-6 shrink-0" onClick={onRetryStop}>Retry stop</Button>}
          </div>
        )}
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground"
          aria-keyshortcuts="Meta+K Control+K"
          onClick={() => usePalette.getState().setOpen(true)}
        >
          {/* the word only from xl: a narrow top bar keeps the hint; the name stays "Commands" */}
          <span className="sr-only xl:not-sr-only">Commands</span>
          <kbd aria-hidden="true" className="ml-0.5 rounded border bg-muted px-1 font-mono text-[10.5px] leading-4">⌘K</kbd>
        </Button>
      </div>
    </header>
  )
}

/** The run's palette groups: "Run" (Ask status and Stop run while it runs, Resume run when resumable, each report
 *  version latest first), "Agents" (every unit, the overseer included: its inspector) and "Steer" (each unit that
 *  takes a steer now: its inspector with the steer box focused). */
function paletteGroups(run: RunListItem, units: UnitUpdate[], act: {
  askStatus(): void
  stop(): void
  resume(): void
  select(instance: string): void
  steer(instance: string): void
}): PaletteGroup[] {
  const running = run.state === 'running'
  const versions = [...(run.reports ?? [])].sort((a, b) => b - a)
  const runItems: PaletteGroup['items'] = [
    ...(running ? [
      { id: 'status', label: 'Ask status', icon: <Activity />, keywords: ['/status'], onSelect: act.askStatus },
      { id: 'stop', label: 'Stop run', icon: <OctagonX />, keywords: ['/stop'], onSelect: act.stop },
    ] : []),
    ...(run.resumable === true ? [{ id: 'resume', label: 'Resume run', icon: <RotateCcw />, onSelect: act.resume }] : []),
    ...versions.map((v) => ({
      id: `report-${v}`,
      label: `Open report v${v}`,
      icon: <FileText />,
      keywords: ['report.html'],
      // a new tab, never framed; noopener: the report cannot reach this page
      onSelect: () => void window.open(reportFileUrl(run.id, v, 'report.html'), '_blank', 'noopener,noreferrer'),
    })),
  ]
  return [
    { heading: 'Run', items: runItems },
    {
      heading: 'Agents',
      items: units.map((u) => ({
        id: `agent-${u.instance}`,
        label: u.instance,
        detail: `${u.definition} · ${u.status}`,
        icon: <Bot />,
        keywords: [u.definition],
        onSelect: () => act.select(u.instance),
      })),
    },
    {
      heading: 'Steer',
      items: (running ? units.filter((u) => u.can_steer) : []).map((u) => ({
        id: `steer-${u.instance}`,
        label: `Steer ${u.instance}…`,
        icon: <MessageSquareShare />,
        keywords: ['/steer'],
        onSelect: () => act.steer(u.instance),
      })),
    },
  ]
}

/** The page, remounted per run: typed words, a selection, an open confirmation or a request in flight never carry
 *  over to another run. */
export function RunPage() {
  const runId = useParams().runId as string
  return <RunView key={runId} runId={runId} />
}

function RunView({ runId }: { runId: string }) {
  const [params, setParams] = useSearchParams()
  const selected = params.get('unit')
  const linkId = params.get('link')
  const summary = useRunSummary(runId)
  const fetched = useRun(runId)
  const client = useQueryClient()
  const unitsById = useRunView((s) => s.runs[runId]?.units ?? NO_UNITS)
  const entries = useRunView((s) => s.runs[runId]?.conversation ?? NO_ENTRIES)
  const units = useMemo(() => Object.values(unitsById), [unitsById])
  const linksById = useRunView((s) => s.runs[runId]?.links ?? NO_LINKS)
  const links = useMemo(() => Object.values(linksById), [linksById])
  const [asking, setAsking] = useState<'stop' | 'resume' | null>(null)
  const [stopRequest, setStopRequest] = useState<StopRequest | null>(null)
  // the stream's last seq when Resume was sent: the thread's "resumed" divider after it ends the wait
  const [resumeFrom, setResumeFrom] = useState<number | null>(null)
  const launch = useRunView((s) => s.runs[runId]?.launch ?? null)
  // the stream is still opening or open: a run the first fetch did not know yet (a launch) may be about to speak on it
  const streaming = useRunView((s) => ['connecting', 'live', 'reconnecting'].includes(s.runs[runId]?.connection ?? 'connecting'))
  const stopState = useRunView((s) => s.runs[runId]?.stop?.state ?? null)
  const streamState = useRunView((s) => s.runs[runId]?.run?.state ?? null)
  const runSeq = useRunView((s) => s.runs[runId]?.runSeq ?? 0)
  const launchedQuestion = useLaunchedQuestion(runId)

  // a stop's local reply is dropped when the stream's stop clears (a resume, from here or elsewhere), and when the thread
  // shows the run resumed after the stop was sent
  const stopSeen = useRef(stopState)
  useEffect(() => {
    if (stopSeen.current !== null && stopState === null) setStopRequest(null)
    stopSeen.current = stopState
  }, [stopState])
  useEffect(() => {
    if (stopRequest && entries.some((e) => e.kind === 'run' && e.run === 'resumed' && e.seq > stopRequest.from)) setStopRequest(null)
  }, [entries, stopRequest])
  // a resume refused after its 202 (`run.resume.refused`) or a process that died before `run.resume`: the wait ends when
  // the stream reports the run not running after Resume was sent, or the notice the server marks `refused` shows in the thread
  const refusal = resumeFrom === null ? undefined
    : entries.find((e) => e.kind === 'notice' && e.run === 'refused' && e.seq > resumeFrom)
  const resumeEnded = resumeFrom !== null && streamState !== null && streamState !== 'running' && runSeq > resumeFrom
  useEffect(() => {
    if (!refusal && !resumeEnded) return
    setResumeFrom(null)
    toast.error(refusal ? plainText(refusal) : 'The run did not resume.')
  }, [refusal, resumeEnded])
  // the run's own summary carries the question now: the one this browser kept is done
  const summaryQuestion = summary?.question ?? null
  useEffect(() => {
    if (summaryQuestion) useLaunched.getState().drop(runId)
  }, [runId, summaryQuestion])
  // the line under the dock's box: a command's hint, from the box or the palette
  const [hint, setHint] = useState<string | null>(null)
  // a "/" text the palette handed to the dock that names no command (the dock sends it as its answer)
  const [handed, setHanded] = useState<{ text: string; seq: number } | null>(null)

  // History (module ui_launch_nav row N3): opening a panel from none pushes one entry (marked `state.panel`), choosing
  // another agent or link replaces it, closing goes back one when the panel's entry was pushed, else replaces the URL:
  // Back never walks through the panels opened, and a closed panel leaves no entry. A link's node is `link:<id>`
  // (`linkNodeId`, row K3): it opens `?link=<id>`, any other node `?unit=<instance>`.
  const navigate = useNavigate()
  const entryState = useLocation().state as { panel?: boolean } | null
  const pushed = entryState?.panel === true
  const selecting = selected !== null || linkId !== null
  const wide = useWide()
  const select = useCallback((id: string | null) => {
    if (id !== null) {
      const next: Record<string, string> = id.startsWith('link:') ? { link: id.slice('link:'.length) } : { unit: id }
      return setParams(next, selecting ? { replace: true, state: entryState } : { state: { panel: true } })
    }
    if (pushed) void navigate(-1)
    else setParams({}, { replace: true })
  }, [entryState, navigate, pushed, selecting, setParams])
  const closeSession = useCallback(() => select(null), [select])
  /** The last Reply clicked in the thread: the asker's panel opens, its box focused and addressed to that entry
   *  (module announce); `seq` tells one click from the next. */
  const [replying, setReplying] = useState<{ instance: string; queryId: string; seq: number } | null>(null)
  const reply = useCallback((entry: ConversationEntry) => {
    if (!entry.sender || !entry.query_id) return
    const { sender, query_id: queryId } = entry
    setReplying((last) => ({ instance: sender, queryId, seq: (last?.seq ?? 0) + 1 }))
    select(sender)
  }, [select])
  /** A `/steer <agent> <text>` typed in the thread: the agent's inspector opens with the words in its steer box. */
  const steerDraft = useCallback((agent: string, words: string) => {
    useSteerDraft.getState().put(draftKey(runId, agent), words)
    select(agent)
  }, [runId, select])

  /** Asks the run's status (the palette's Ask status and a `/status` run from it); the reply as a toast. */
  const askStatus = useCallback(async (question: string) => {
    try {
      showReply(await status(runId, { question }))
    } catch (error) {
      showError(error)
    }
  }, [runId])
  /** A "/" command typed in the palette, through the dock's own handler; a text that is no command is said so
   *  under the box (the palette has closed, so it never passes silently). Below xl an open panel covers the dock: what
   *  belongs to the dock (a hint, words handed over) closes the panel first, so the dock shows it. */
  const command = useCallback((text: string) => {
    const dock = () => { if (!wide && selecting) select(null) }
    setHint(null)
    const ran = runCommand(text, {
      units: unitsById,
      status: (question) => void askStatus(question),
      stop: () => setAsking('stop'),
      steer: steerDraft,
      hint: (words) => { setHint(words); dock() },
    })
    // no command: the box's words, sent as the box sends them (main's ruling, 2026-12-08)
    if (!ran) {
      setHanded((last) => ({ text, seq: (last?.seq ?? 0) + 1 }))
      dock()
    }
  }, [askStatus, select, selecting, steerDraft, unitsById, wide])
  const groups = useMemo(
    () => (summary ? paletteGroups(summary, units, {
      askStatus: () => void askStatus(''),
      stop: () => setAsking('stop'),
      resume: () => setAsking('resume'),
      select: (instance) => select(instance),
      steer: (instance) => steerDraft(instance, ''),
    }) : []),
    [askStatus, select, steerDraft, summary, units],
  )

  /** Sends /stop and shows the route's outcome plainly: its words under the button, "Retry stop" after a failure. */
  const sendStop = async () => {
    const from = useRunView.getState().runs[runId]?.lastSeq ?? 0
    setStopRequest({ phase: 'sending', from })
    try {
      const reply = await stop(runId)
      setStopRequest({ phase: 'answered', from, ok: reply.ok, text: reply.text })
    } catch (error) {
      setStopRequest({ phase: 'answered', from, ok: false, text: errorText(error) })
    }
  }
  const confirmStop = () => {
    setAsking(null)
    void sendStop()
  }
  const confirmResume = async () => {
    setAsking(null)
    setStopRequest(null)
    setResumeFrom(useRunView.getState().runs[runId]?.lastSeq ?? 0)
    try {
      await resumeRun(runId)
      // the stream ended with the run; open it again for the resumed run's snapshot, and refetch its summary
      reopenRunStream(runId)
      void client.invalidateQueries({ queryKey: queryKeys.run(runId), exact: true })
      void client.invalidateQueries({ queryKey: queryKeys.runs, exact: true })
      toast('Resume started', { description: 'The run restarts from its ledger.' })
    } catch (error) {
      setResumeFrom(null)
      showError(error)
    }
  }

  if (!summary) {
    return (
      <div className="grid flex-1 place-items-center px-8 text-center text-sm text-muted-foreground">
        {fetched.isError && !streaming ? <p role="alert" className="text-destructive">{errorText(fetched.error)}</p> : <p>Loading the run…</p>}
      </div>
    )
  }
  const running = summary.state === 'running'
  const unstarted = neverStarted(launch, summary)
  const launching = isLaunching(launch, summary)
  // Resume was sent and the thread has not yet shown the run's "resumed" divider
  const resuming = resumeFrom !== null && !entries.some((e) => e.kind === 'run' && e.run === 'resumed' && e.seq > resumeFrom)
  const unit = selected === null ? undefined : unitsById[selected]
  const link = linkId === null ? undefined : linksById[linkId]
  // the unit whose question or report waits for the human, while the run can take an answer
  const asker = running ? (openQuery(entries)?.sender ?? null) : null

  // the panel area renders what the selection chooses: a coding link's panel (row K3), else the selected unit's
  // session; one `FloatingPanel` at a time, placed by `PanelSplit`
  const waiting = waitingCount(entries)
  const panel = linkId !== null ? (
    <FloatingPanel
      key={`link:${linkId}`}
      label={link ? linkPanelLabel(link) : 'Link'}
      closeLabel="Close link"
      backTo="Conversation"
      waiting={waiting}
      onClose={closeSession}
      title={<span className="truncate text-foreground">{link ? linkLabel(link) : linkId}</span>}
    >
      {link ? (
        <LinkPanel key={link.id} runId={runId} link={link} running={running} onOpenUnit={select} />
      ) : (
        <p className="px-4 py-3 text-[13px] text-muted-foreground">No coding link {linkId} in this run yet.</p>
      )}
    </FloatingPanel>
  ) : selected === null ? null : (
    <FloatingPanel
      key={`unit:${selected}`}
      label={`Session ${selected}`}
      closeLabel="Close session"
      backTo="Conversation"
      waiting={waiting}
      onClose={closeSession}
      title={<>{unit && <StatusDot value={unit.status} live={running} />}<span className="truncate text-foreground">{selected}</span></>}
    >
      {unit ? (
        <SessionPanel
          key={unit.instance} runId={runId} unit={unit} running={running}
          question={running ? questionOf(entries, unit.instance, replying?.instance === unit.instance ? replying.queryId : null) : undefined}
          focus={replying?.instance === unit.instance ? replying.seq : undefined}
        />
      ) : (
        <p className="px-4 py-3 text-[13px] text-muted-foreground">No agent named {selected} in this run yet.</p>
      )}
    </FloatingPanel>
  )

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <Header
        run={summary} launching={launching} launchedQuestion={launchedQuestion} stopRequest={stopRequest}
        stopState={stopState} resuming={resuming} onStop={() => setAsking('stop')} onRetryStop={() => void sendStop()}
        onResume={() => setAsking('resume')}
      />
      <PanelSplit
        id="run"
        map={unstarted ? <Launching runId={runId} running={running} /> : (
          <div className="relative flex min-h-0 min-w-0 flex-1">
            <RunMap run={summary} units={units} links={links} selected={link ? linkNodeId(link.id) : selected} onSelect={select} asker={asker} beside={panel !== null && wide} />
            <Stopping runId={runId} running={running} />
          </div>
        )}
        panel={unstarted ? null : panel}
        dock={<Dock run={summary} entries={entries} units={unitsById} onStop={() => setAsking('stop')} onSteer={steerDraft} onReply={reply} hint={hint} onHint={setHint} handed={handed} />}
      />
      <CommandPalette groups={groups} onCommand={running ? command : undefined} verb={(text) => (commandOf(text) ? 'Run' : 'Send')} />
      <ConfirmPopover open={asking === 'stop'} title="Stop this run?" confirmLabel="Stop run" destructive onConfirm={confirmStop} onCancel={() => setAsking(null)}>
        Agents stop, children first. Reports already accepted are still delivered. You can resume the run later.
      </ConfirmPopover>
      <ConfirmPopover open={asking === 'resume'} title="Resume this run?" confirmLabel="Resume" onConfirm={() => void confirmResume()} onCancel={() => setAsking(null)}>
        The run continues where it stopped. Agents stopped by hand stay stopped. Spent so far:{' '}
        <Cost usd={summary.cost_usd ?? 0} className="font-medium text-foreground" />.
      </ConfirmPopover>
    </div>
  )
}
