// One unit's session (row R, after ui/mockup's session-panel.tsx and session-items.tsx): its turns as the server
// rebuilt them from the ledger, each entry drawn by its kind (texts it received, its model's text as markdown
// with server-drawn boxes, a tool call that opens on its arguments and its result), the session's cost, and the
// "Steer <unit>" box. Whether a steer can be sent is the server's flag (`can_steer`) and the run's state. Drawn
// inside the run page's FloatingPanel, which is the region "Session <instance>" (module ui_attention row A); a
// `/steer` typed in the thread leaves its words for the box in `store/steerDraft`.
import { ArrowUp, ChevronRight, CircleX, FileText, Navigation, Sparkles, Wrench } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { errorText, steer } from '@/api/client'
import { useSession } from '@/api/queries'
import { Cost } from '@/common/Cost'
import { Segments } from '@/common/Segments'
import { StatusPill, statusWords } from '@/common/StatusDot'
import { ValueBox } from '@/common/ValueBox'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import { useSteerDraft } from '@/store/steerDraft'
import type { UnitSessionEntry, UnitSessionTurn, UnitUpdate } from '@/types/api'
import { isBox, type Segment } from '@/types/view'
import { showError, showReply } from './notify'

/** Segments as preformatted text: plain words as they read, boxes drawn (a tool's output is not markdown). */
function Plain({ segments }: { segments: Segment[] }) {
  return <>{segments.map((s, i) => (isBox(s) ? <ValueBox key={i} box={s} /> : s.text))}</>
}

function Label({ children }: { children: React.ReactNode }) {
  return <p className="mb-1 text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">{children}</p>
}

const pre = 'overflow-x-auto rounded-md bg-muted/60 p-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all'

function ToolCall({ call, result }: { call: UnitSessionEntry; result: UnitSessionEntry | undefined }) {
  const [open, setOpen] = useState(false)
  const name = call.name ?? '(unnamed tool)'
  const toolkit = name.includes('.')
  const failed = result?.is_error === true
  return (
    <div className={cn('rounded-lg border bg-card', failed && 'border-destructive/50')}>
      <button type="button" className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left" onClick={() => setOpen(!open)} aria-expanded={open}>
        <ChevronRight aria-hidden="true" className={cn('size-3.5 shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')} />
        {toolkit
          ? <Wrench aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
          : <Navigation aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />}
        <span className="truncate font-mono text-[12px]">{name}</span>
        {failed && <span className="ml-auto shrink-0 text-[10.5px] font-medium text-destructive">error</span>}
        {!result && <span className="ml-auto shrink-0 text-[10.5px] text-muted-foreground">no result</span>}
      </button>
      {open && (
        <div className="space-y-2 border-t px-3 py-2.5">
          <div>
            <Label>Arguments</Label>
            <pre className={pre}>{JSON.stringify(call.arguments ?? {}, null, 2)}</pre>
          </div>
          <div>
            <Label>{failed ? 'Error' : 'Result'}</Label>
            {result
              ? <pre className={cn(pre, 'max-h-64 overflow-auto', failed && 'text-destructive')}><Plain segments={result.segments ?? []} /></pre>
              : <p className="text-[12px] text-muted-foreground">No result recorded for this call.</p>}
          </div>
        </div>
      )}
    </div>
  )
}

function SystemText({ segments }: { segments: Segment[] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="rounded-lg border bg-muted/30">
      <button type="button" className="flex w-full items-center gap-1.5 px-3 py-1.5 text-left text-[11.5px] font-medium text-muted-foreground" onClick={() => setOpen(!open)} aria-expanded={open}>
        <ChevronRight aria-hidden="true" className={cn('size-3.5 transition-transform', open && 'rotate-90')} /> System prompt
      </button>
      {open && <Segments segments={segments} className="border-t px-3 py-2.5" />}
    </div>
  )
}

/** One entry; a tool result is drawn inside its call (by `call_id`), so only a result with no call reaches here. */
function Entry({ entry, results }: { entry: UnitSessionEntry; results: Map<string, UnitSessionEntry> }) {
  const segments = entry.segments ?? []
  switch (entry.kind) {
    case 'system':
      return <SystemText segments={segments} />
    case 'user':
      return (
        <div className="rounded-lg border border-l-2 border-l-foreground/40 bg-muted/30 px-3 py-2.5">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium text-muted-foreground">
            <FileText aria-hidden="true" className="size-3.5" /> Received
          </p>
          {/* a brief can run to pages: it keeps its own scroll, so the turn's work stays in view */}
          <Segments segments={segments} className="max-h-72 overflow-y-auto pr-1 [overflow-wrap:anywhere]" />
        </div>
      )
    case 'assistant':
      return (
        <div className="flex gap-2.5">
          <Sparkles aria-hidden="true" className="mt-1 size-3.5 shrink-0 text-muted-foreground" />
          <Segments segments={segments} className="min-w-0 flex-1" />
        </div>
      )
    case 'tool_call':
      return <ToolCall call={entry} result={entry.call_id ? results.get(entry.call_id) : undefined} />
    case 'tool_result':
      return (
        <div className={cn('rounded-lg border bg-card px-3 py-2', entry.is_error && 'border-destructive/50')}>
          <Label>
            {entry.is_error && <CircleX aria-hidden="true" className="mr-1 inline size-3 text-destructive" />}
            {entry.is_error ? 'Error' : 'Result'} of {entry.name ?? 'a call'}
          </Label>
          <pre className={cn(pre, entry.is_error && 'text-destructive')}><Plain segments={segments} /></pre>
        </div>
      )
  }
}

function Turn({ turn }: { turn: UnitSessionTurn }) {
  const entries = turn.entries ?? []
  const calls = new Set(entries.filter((e) => e.kind === 'tool_call' && e.call_id).map((e) => e.call_id as string))
  const results = new Map<string, UnitSessionEntry>()
  for (const e of entries) if (e.kind === 'tool_result' && e.call_id && calls.has(e.call_id)) results.set(e.call_id, e)
  return (
    <section className="pb-2">
      <div className="sticky top-0 z-10 flex items-center gap-2 border-b bg-background/95 px-4 py-1.5 text-[11.5px] backdrop-blur">
        <span className="font-mono font-medium">{turn.id}</span>
        {turn.task_receipt && <span className="font-mono text-muted-foreground">{turn.task_receipt}</span>}
      </div>
      <div className="space-y-3 px-4 pt-3">
        {entries.map((entry, i) =>
          entry.kind === 'tool_result' && entry.call_id && results.get(entry.call_id) === entry
            ? null
            : <Entry key={i} entry={entry} results={results} />,
        )}
      </div>
    </section>
  )
}

/** Why the steer box is off, in words (the decision is `can_steer` and the run's state). */
function steerOff(unit: UnitUpdate, running: boolean): string {
  if (!running) return 'The run is not running; resume it to steer.'
  if (unit.status === 'stopped') return `${unit.instance} was stopped${unit.stopped_by ? ` by ${unit.stopped_by}` : ''}; a steer cannot reach it.`
  if (unit.kind === 'overseer') return 'The overseer takes no steer: it judges each spawn on its own.'
  if (unit.kind === 'colead') return 'A co-lead takes no steer: it reviews its link\'s submission.'
  return `${unit.instance} cannot be steered now.`
}

function SteerBox({ runId, unit, running }: { runId: string; unit: UnitUpdate; running: boolean }) {
  // words a `/steer` in the thread left for this unit: shown at once, taken from the store after the draw
  const [seeded] = useState(() => useSteerDraft.getState().drafts[unit.instance] ?? '')
  const [text, setText] = useState(seeded)
  const draft = useSteerDraft((s) => s.drafts[unit.instance])
  const box = useRef<HTMLTextAreaElement>(null)
  const fresh = useRef(true)
  // words not sent stay for the unit when the panel closes or another unit opens: given back to the store
  const unsent = useRef(text)
  unsent.current = text
  useEffect(() => () => {
    if (unsent.current.trim()) useSteerDraft.getState().put(unit.instance, unsent.current)
  }, [unit.instance])
  useEffect(() => {
    if (draft === undefined) return
    const words = useSteerDraft.getState().take(unit.instance)
    // the draft the box was drawn with is already in it; a later one (the inspector open, a `/steer` typed again)
    // is added after what the box holds, and a `/steer <agent>` with no words wipes nothing
    const drawnWith = fresh.current && words === seeded
    fresh.current = false
    // (a box already ending with the words, as React's development double mount hands them back, keeps them once)
    if (words && !drawnWith) setText((current) => (!current.trim() ? words : current.trimEnd().endsWith(words) ? current : `${current.trimEnd()}\n${words}`))
    box.current?.focus()
  }, [draft, unit.instance])
  const [busy, setBusy] = useState(false)
  const reachable = running && unit.can_steer
  const name = `Steer ${unit.instance}`
  const send = async () => {
    const sent = text
    const t = sent.trim()
    if (!t || !reachable || busy) return
    setBusy(true)
    try {
      const reply = await steer(runId, { to: unit.instance, text: t })
      showReply(reply)
      // emptied only when the server took it and the box still holds what was sent
      if (reply.ok) setText((current) => (current === sent ? '' : current))
    } catch (error) {
      // the words stay in the box
      showError(error)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="border-t bg-background p-3">
      <div className={cn('rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40', !reachable && 'opacity-60')}>
        <Textarea
          ref={box}
          aria-label={name}
          value={text}
          disabled={!reachable}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              void send()
            }
          }}
          placeholder={reachable ? `${name}…` : steerOff(unit, running)}
          rows={1}
          className="min-h-11 resize-none border-0 bg-transparent px-3 py-2.5 text-[13px] shadow-none focus-visible:ring-0 dark:bg-transparent"
        />
        <div className="flex items-center justify-between px-2 pb-2">
          <span className="pl-1 text-[11px] text-muted-foreground">{reachable ? 'Direction, not evidence: it mints no receipt.' : ''}</span>
          <Button size="icon-sm" className="rounded-lg" disabled={!reachable || busy || !text.trim()} onClick={() => void send()} aria-label={name}>
            <ArrowUp />
          </Button>
        </div>
      </div>
    </div>
  )
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10.5px] text-muted-foreground">{label}</p>
      <p className="text-[12px] font-medium whitespace-nowrap">{children}</p>
    </div>
  )
}

export function SessionPanel({ runId, unit, running }: { runId: string; unit: UnitUpdate; running: boolean }) {
  const session = useSession(runId, unit.instance)
  const turns = session.data?.turns ?? []
  const end = useRef<HTMLDivElement>(null)
  const count = turns.reduce((n, t) => n + (t.entries?.length ?? 0), 0)
  // a block body: Chromium's scrollIntoView answers a Promise, which an arrow would hand React as a cleanup
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [unit.instance, count])
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="border-b px-4 pt-3 pb-3">
        <div className="flex items-center gap-2">
          <h2 className="truncate text-[15px] font-semibold">{unit.instance}</h2>
          <StatusPill value={unit.status} live={running}>
            {unit.status === 'stopped' && unit.stopped_by
              ? `stopped by ${unit.stopped_by}`
              : <span className="inline-block first-letter:uppercase">{statusWords(unit.status)}</span>}
          </StatusPill>
          <Cost usd={session.data?.cost_usd ?? unit.cost_usd} className="ml-auto font-mono text-[13px] font-medium" />
        </div>
        <div className="mt-2.5 flex flex-wrap gap-x-6 gap-y-2">
          <Fact label="Definition">{unit.definition}</Fact>
          {unit.model && <Fact label="Model">{unit.model}</Fact>}
          <Fact label="Parent">{unit.parent ?? 'none'}</Fact>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto">
        {session.isPending && <p className="px-4 py-3 text-[13px] text-muted-foreground">Loading the session…</p>}
        {session.isError && <p role="alert" className="px-4 py-3 text-[13px] text-destructive">{errorText(session.error)}</p>}
        {session.isSuccess && turns.length === 0 && (
          <div className="grid h-full place-items-center px-8 text-center">
            <div>
              <p className="text-sm font-medium">No turns yet</p>
              <p className="mt-1 text-[13px] text-muted-foreground">{unit.instance} starts when its parent briefs it. Its turns appear here as they happen.</p>
            </div>
          </div>
        )}
        {turns.map((turn, i) => <Turn key={`${i}:${turn.id}`} turn={turn} />)}
        <div ref={end} className="h-2" />
      </div>
      <SteerBox key={unit.instance} runId={runId} unit={unit} running={running} />
    </div>
  )
}
