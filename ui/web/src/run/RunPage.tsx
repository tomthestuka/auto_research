// Route `/runs/:runId` (row R, on ui/mockup's run page): a header with the question, state, run id, start,
// channel and cost, the Report menu (every version, latest first), Resume (only when the server marks the run
// resumable) and Stop (while it runs), each behind a confirmation; the instance tree left to right with the
// overseer as a card beside it; a side panel holding the Conversation or the selected unit's session
// (`?unit=<instance>`). The shell opens the run's stream; this page reads the store and the run's summary.
import { useQueryClient } from '@tanstack/react-query'
import { ChevronDown, FileText, MessagesSquare, OctagonX, RotateCcw, X } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { useParams, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { errorText, resumeRun, stop } from '@/api/client'
import { queryKeys, useRun, useRunSummary } from '@/api/queries'
import { reopenRunStream } from '@/api/stream'
import { ConfirmPopover } from '@/common/ConfirmPopover'
import { Cost } from '@/common/Cost'
import { StatusDot, statusWords } from '@/common/StatusDot'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { cn } from '@/lib/utils'
import { useRunView } from '@/store/runView'
import type { ConversationEntry, RunSummary, UnitUpdate } from '@/types/api'
import { ConversationPanel } from './ConversationPanel'
import { REPORT_FILES, dateTime, reportFileUrl, showError, showReply } from './notify'
import { RunMap } from './RunMap'
import { SessionPanel } from './SessionPanel'

const NO_UNITS: Record<string, UnitUpdate> = {}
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
          <span className="inline-flex items-center gap-1.5 rounded-full border px-2 py-px text-[11px] font-medium text-foreground/80">
            <StatusDot value={run.state} live={running} />
            {statusWords(run.state)}
          </span>
          <span className="font-mono text-[11px]">{run.id}</span>
          {run.started && <><span aria-hidden="true">·</span><span>started {dateTime(run.started)}</span></>}
          <span aria-hidden="true">·</span>
          <span>{channelWords(run)}</span>
        </p>
      </div>
      <div className="text-right">
        <Cost usd={run.cost_usd ?? 0} className="block font-mono text-[15px] font-semibold" />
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
      </div>
    </header>
  )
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
  const summary = useRunSummary(runId)
  const fetched = useRun(runId)
  const client = useQueryClient()
  const unitsById = useRunView((s) => s.runs[runId]?.units ?? NO_UNITS)
  const entries = useRunView((s) => s.runs[runId]?.conversation ?? NO_ENTRIES)
  const units = useMemo(() => Object.values(unitsById), [unitsById])
  const [asking, setAsking] = useState<'stop' | 'resume' | null>(null)

  const select = useCallback((instance: string) => setParams({ unit: instance }), [setParams])
  const closeSession = () => setParams({})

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

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <Header run={summary} onStop={() => setAsking('stop')} onResume={() => setAsking('resume')} />
      <div className="flex min-h-0 flex-1">
        <RunMap run={summary} units={units} selected={selected} onSelect={select} />
        <aside className="flex w-[440px] shrink-0 flex-col border-l bg-background">
          <div className="flex h-11 shrink-0 items-end gap-1 border-b px-2">
            <button
              type="button"
              onClick={closeSession}
              aria-current={selected === null ? 'page' : undefined}
              className={cn(
                'flex h-9 items-center gap-1.5 rounded-t-md border-b-2 border-transparent px-3 text-[13px] text-muted-foreground transition-colors hover:text-foreground',
                selected === null && 'border-foreground font-medium text-foreground',
              )}
            >
              <MessagesSquare aria-hidden="true" className="size-4" /> Conversation
            </button>
            {selected !== null && (
              <span className="flex h-9 items-center gap-1.5 rounded-t-md border-b-2 border-foreground pr-1 pl-3 text-[13px] font-medium">
                {unit && <StatusDot value={unit.status} live={running} />}
                {selected}
                <button
                  type="button"
                  onClick={closeSession}
                  aria-label="Close session"
                  className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground"
                >
                  <X aria-hidden="true" className="size-3.5" />
                </button>
              </span>
            )}
          </div>
          <div className="min-h-0 flex-1">
            {selected === null ? (
              <ConversationPanel run={summary} entries={entries} onStop={() => setAsking('stop')} />
            ) : unit ? (
              <SessionPanel key={unit.instance} runId={runId} unit={unit} running={running} />
            ) : (
              <p className="px-4 py-3 text-[13px] text-muted-foreground">No unit named {selected} in this run yet.</p>
            )}
          </div>
        </aside>
      </div>
      <ConfirmPopover open={asking === 'stop'} title="Stop this run?" confirmLabel="Stop run" onConfirm={() => void confirmStop()} onCancel={() => setAsking(null)}>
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
