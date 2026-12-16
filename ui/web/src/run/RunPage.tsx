// Route `/runs/:runId` (row R, on ui/mockup's run page; laid out by module ui_attention row A: "one level, one
// place"). The run level lives in fixed chrome: the top bar (the question, state, run id, start, channel and
// cost, the Report menu, Resume (only when the server marks the run resumable) or Stop (while it runs), each behind
// a confirmation, and "Commands" opening the palette) and the dock on the right (`Dock`: the thread with the human
// and what needs the human). The unit level floats over the map: the selected unit's session (`?unit=<instance>`)
// in a `FloatingPanel`. The command palette (row P) holds the run's commands: Ask status, Stop run or Resume run
// (behind the same confirmations), its reports, each agent, Steer <agent>…, and a typed "/" command run through the
// dock's handler (`runCommand`), its hints under the dock's box. The shell opens the run's stream; this page reads
// the store and the run's summary.
import { useQueryClient } from '@tanstack/react-query'
import { Bot, ChevronDown, FileText, MessageSquareShare, OctagonX, RotateCcw, Activity } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { useParams, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { errorText, resumeRun, status, stop } from '@/api/client'
import { queryKeys, useRun, useRunSummary } from '@/api/queries'
import { reopenRunStream } from '@/api/stream'
import { CommandPalette, type PaletteGroup } from '@/common/CommandPalette'
import { ConfirmPopover } from '@/common/ConfirmPopover'
import { Cost } from '@/common/Cost'
import { FloatingPanel } from '@/common/FloatingPanel'
import { RunStatePill, StatusDot } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { usePalette } from '@/store/palette'
import { useRunView } from '@/store/runView'
import { draftKey, useSteerDraft } from '@/store/steerDraft'
import type { ConversationEntry, LinkUpdate, RunSummary, UnitUpdate } from '@/types/api'
import { commandOf, runCommand } from './command'
import { Dock, openQuery } from './Dock'
import { REPORT_FILES, dateTime, reportFileUrl, showError, showReply } from './notify'
import { LinkPanel, linkPanelLabel } from './LinkPanel'
import { linkLabel, linkNodeId, RunMap } from './RunMap'
import { SessionPanel } from './SessionPanel'

const NO_UNITS: Record<string, UnitUpdate> = {}
const NO_LINKS: Record<string, LinkUpdate> = {}
const NO_ENTRIES: ConversationEntry[] = []

/** The human channel in words. */
function channelWords(run: RunSummary): string {
  if (run.attended === false || run.channel === 'none') return 'unattended'
  switch (run.channel) {
    case 'ui': return 'this page'
    case 'telegram': return 'Telegram + this page'
    case 'cli': return 'terminal + this page'
    default: return run.channel ?? ''
  }
}

function ReportMenu({ run }: { run: RunSummary }) {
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

function Header({ run, onStop, onResume }: { run: RunSummary; onStop(): void; onResume(): void }) {
  const running = run.state === 'running'
  return (
    <header className="flex min-h-14 shrink-0 items-center gap-4 border-b px-5 py-2">
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-[15px] leading-5 font-semibold" title={run.question ?? undefined}>
          {run.question ?? run.id}
        </h1>
        <p className="mt-0.5 flex flex-wrap items-center gap-2 text-[12px] text-muted-foreground">
          <RunStatePill value={run.state} live={running} />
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
        {run.resumable === true && (
          <Button size="sm" onClick={onResume}>
            <RotateCcw /> Resume
          </Button>
        )}
        {running && (
          <Button variant="outline" size="sm" className="hover:border-destructive/40 hover:text-destructive" onClick={onStop}>
            <OctagonX /> Stop
          </Button>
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
function paletteGroups(run: RunSummary, units: UnitUpdate[], act: {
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
  // the line under the dock's box: a command's hint, from the box or the palette
  const [hint, setHint] = useState<string | null>(null)
  // a "/" text the palette handed to the dock that names no command (the dock sends it as its answer)
  const [handed, setHanded] = useState<{ text: string; seq: number } | null>(null)

  // a link's node is `link:<id>` (`linkNodeId`): it opens `?link=<id>`, any other node `?unit=<instance>`
  const select = useCallback((id: string) => setParams(id.startsWith('link:') ? { link: id.slice('link:'.length) } : { unit: id }), [setParams])
  const closeSession = useCallback(() => setParams({}), [setParams])
  /** A `/steer <agent> <text>` typed in the thread: the agent's inspector opens with the words in its steer box. */
  const steerDraft = useCallback((agent: string, words: string) => {
    useSteerDraft.getState().put(draftKey(runId, agent), words)
    setParams({ unit: agent })
  }, [runId, setParams])

  /** Asks the run's status (the palette's Ask status and a `/status` run from it); the reply as a toast. */
  const askStatus = useCallback(async (question: string) => {
    try {
      showReply(await status(runId, { question }))
    } catch (error) {
      showError(error)
    }
  }, [runId])
  /** A "/" command typed in the palette, through the dock's own handler; a text that is no command is said so
   *  under the box (the palette has closed, so it never passes silently). */
  const command = useCallback((text: string) => {
    setHint(null)
    const ran = runCommand(text, {
      units: unitsById,
      status: (question) => void askStatus(question),
      stop: () => setAsking('stop'),
      steer: steerDraft,
      hint: setHint,
    })
    // no command: the box's words, sent as the box sends them (main's ruling, 2026-12-08)
    if (!ran) setHanded((last) => ({ text, seq: (last?.seq ?? 0) + 1 }))
  }, [askStatus, steerDraft, unitsById])
  const groups = useMemo(
    () => (summary ? paletteGroups(summary, units, {
      askStatus: () => void askStatus(''),
      stop: () => setAsking('stop'),
      resume: () => setAsking('resume'),
      select,
      steer: (instance) => steerDraft(instance, ''),
    }) : []),
    [askStatus, select, steerDraft, summary, units],
  )

  const confirmStop = async () => {
    setAsking(null)
    try {
      showReply(await stop(runId))
    } catch (error) {
      showError(error)
    }
  }
  const confirmResume = async () => {
    setAsking(null)
    try {
      await resumeRun(runId)
      // the stream ended with the run; open it again for the resumed run's snapshot, and refetch its summary
      reopenRunStream(runId)
      void client.invalidateQueries({ queryKey: queryKeys.run(runId), exact: true })
      void client.invalidateQueries({ queryKey: queryKeys.runs, exact: true })
      toast('Resume started', { description: 'The run restarts from its ledger.' })
    } catch (error) {
      showError(error)
    }
  }

  if (!summary) {
    return (
      <div className="grid flex-1 place-items-center px-8 text-center text-sm text-muted-foreground">
        {fetched.isError ? <p role="alert" className="text-destructive">{errorText(fetched.error)}</p> : <p>Loading the run…</p>}
      </div>
    )
  }
  const running = summary.state === 'running'
  const unit = selected === null ? undefined : unitsById[selected]
  const link = linkId === null ? undefined : linksById[linkId]
  // the unit whose question or report waits for the human, while the run can take an answer
  const asker = running ? (openQuery(entries)?.sender ?? null) : null

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <Header run={summary} onStop={() => setAsking('stop')} onResume={() => setAsking('resume')} />
      <div className="flex min-h-0 flex-1">
        <RunMap run={summary} units={units} links={links} selected={link ? linkNodeId(link.id) : selected} onSelect={select} asker={asker}>
          {link && (
            <FloatingPanel
              label={linkPanelLabel(link)}
              closeLabel="Close link"
              onClose={closeSession}
              title={<span className="truncate text-foreground">{linkLabel(link)}</span>}
            >
              <LinkPanel key={link.id} runId={runId} link={link} running={running} onOpenUnit={select} />
            </FloatingPanel>
          )}
          {linkId !== null && !link && (
            <FloatingPanel label="Link" closeLabel="Close link" onClose={closeSession} title={<span className="truncate text-foreground">{linkId}</span>}>
              <p className="px-4 py-3 text-[13px] text-muted-foreground">No coding link {linkId} in this run yet.</p>
            </FloatingPanel>
          )}
          {linkId === null && selected !== null && (
            <FloatingPanel
              label={`Session ${selected}`}
              closeLabel="Close session"
              onClose={closeSession}
              title={<>{unit && <StatusDot value={unit.status} live={running} />}<span className="truncate text-foreground">{selected}</span></>}
            >
              {unit ? (
                <SessionPanel key={unit.instance} runId={runId} unit={unit} running={running} />
              ) : (
                <p className="px-4 py-3 text-[13px] text-muted-foreground">No unit named {selected} in this run yet.</p>
              )}
            </FloatingPanel>
          )}
        </RunMap>
        <Dock run={summary} entries={entries} units={unitsById} onStop={() => setAsking('stop')} onSteer={steerDraft} hint={hint} onHint={setHint} handed={handed} />
      </div>
      <CommandPalette groups={groups} onCommand={running ? command : undefined} verb={(text) => (commandOf(text) ? 'Run' : 'Send')} />
      <ConfirmPopover open={asking === 'stop'} title="Stop this run?" confirmLabel="Stop run" destructive onConfirm={() => void confirmStop()} onCancel={() => setAsking(null)}>
        Every unit stops, leaf to root; a report already accepted is still delivered. Nothing new starts. You can resume
        it later from its ledger.
      </ConfirmPopover>
      <ConfirmPopover open={asking === 'resume'} title="Resume this run?" confirmLabel="Resume" onConfirm={() => void confirmResume()} onCancel={() => setAsking(null)}>
        It restarts from its ledger: units continue mid-turn, calls in flight are answered as interrupted, stopped units
        stay stopped. Spend continues from <Cost usd={summary.cost_usd ?? 0} className="font-medium text-foreground" />.
      </ConfirmPopover>
    </div>
  )
}
