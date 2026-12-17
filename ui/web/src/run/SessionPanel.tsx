// One unit's inspector (module ui_attention row I, after the Figma / tldraw inspector): drawn inside the run page's
// FloatingPanel, which is the region "Session <instance>" over the map's right part. A header (name, status, how
// long in it, cost, model); tabs "Activity" (the turns as the server rebuilt them from the ledger, in plain words:
// the model's text as markdown with server-drawn boxes, each tool call a collapsed line named by its short name,
// each task one line "Brief received" opening the Brief tab), "Brief" (a task's brief as its receiver read it, the
// text as sent behind "Show raw"; main's call C-3) and "Details" (definition, parent, instance, turns, the system
// prompt collapsed); and at its foot the unit's box, whose reply shows under it (never a toast, never in the
// thread). While the unit has a question or report open for the human (`question`: the one a Reply addressed, else
// its latest), the box is "Answer <unit>" and Enter answers it by its query id; words begun while one question was
// open never answer another (module announce, the user's ruling 2026-12-17). Otherwise it is "Steer <unit>":
// whether a steer can be sent is the server's flag (`can_steer`) and the run's state; a `/steer` typed in the
// thread leaves its words for the box in `store/steerDraft` (row A).
import { ArrowUp, ChevronRight, FileText, Megaphone, MessageSquare, Navigation, Sparkles, Wrench } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { answer, errorText, steer } from '@/api/client'
import { useSession } from '@/api/queries'
import { Cost } from '@/common/Cost'
import { withHarness } from '@/common/harness'
import { durationSince, relativeAgo, useNow } from '@/common/relativeTime'
import { Segments } from '@/common/Segments'
import { StatusPill, statusWords } from '@/common/StatusDot'
import { ValueBox } from '@/common/ValueBox'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import { draftKey, useSteerDraft } from '@/store/steerDraft'
import type { ConversationEntry, UnitSession, UnitSessionEntry, UnitSessionTurn, UnitSteer, UnitUpdate } from '@/types/api'
import { isBox, type Segment } from '@/types/view'

/** Segments as preformatted text: plain words as they read, boxes drawn (a tool's output is not markdown). */
function Plain({ segments }: { segments: Segment[] }) {
  return <>{segments.map((s, i) => (isBox(s) ? <ValueBox key={i} box={s} /> : s.text))}</>
}

function Label({ children }: { children: React.ReactNode }) {
  return <p className="mb-1 text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">{children}</p>
}

const pre = 'overflow-x-auto rounded-md bg-muted/60 p-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all'
const chevron = 'size-3.5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/row:rotate-90'

/** A task is a `user` entry the server read a brief from (row SV). */
const isTask = (e: UnitSessionEntry) => e.kind === 'user' && e.brief != null

/** A task with the turn it opened, numbered in the session's order (the Brief tab shows one of them). */
interface Task { index: number; turn: string; entry: UnitSessionEntry }

function tasksOf(session: UnitSession | undefined): Task[] {
  const out: Task[] = []
  for (const turn of session?.turns ?? []) {
    for (const entry of turn.entries ?? []) if (isTask(entry)) out.push({ index: out.length, turn: turn.id, entry })
  }
  return out
}

// ---------- Activity ----------

function ToolCall({ call, result }: { call: UnitSessionEntry; result: UnitSessionEntry | undefined }) {
  const name = call.name ?? '(unnamed tool)'
  const shown = call.title ?? name
  const toolkit = call.title != null || name.includes('.')
  const failed = result?.is_error === true
  return (
    <Collapsible className={cn('group/row rounded-lg border bg-card', failed && 'border-destructive/50')}>
      <CollapsibleTrigger className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring/50">
        <ChevronRight aria-hidden="true" className={chevron} />
        {toolkit
          ? <Wrench aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
          : <Navigation aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />}
        <span className="truncate font-mono text-[12px]">{shown}</span>
        {failed && <span className="ml-auto shrink-0 text-[10.5px] font-medium text-destructive">failed</span>}
        {!result && <span className="ml-auto shrink-0 text-[10.5px] text-muted-foreground">no result yet</span>}
      </CollapsibleTrigger>
      <CollapsibleContent className="space-y-2 border-t px-3 py-2.5">
        {shown !== name && (
          <div>
            <Label>Tool</Label>
            <p className="font-mono text-[11.5px] break-all text-muted-foreground">{name}</p>
          </div>
        )}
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
      </CollapsibleContent>
    </Collapsible>
  )
}

/** One Activity entry; a tool result is drawn inside its call (by `call_id`), so only a result with no call
 *  reaches here. A system prompt and a task's text never do (Details and Brief hold them). */
function Entry({ entry, results, task, onBrief }: {
  entry: UnitSessionEntry
  results: Map<string, UnitSessionEntry>
  task: Task | undefined
  onBrief(task: Task): void
}) {
  const segments = entry.segments ?? []
  if (task) {
    return (
      <button
        type="button"
        onClick={() => onBrief(task)}
        className="flex w-full items-center gap-2 rounded-lg border border-l-2 border-l-foreground/40 bg-muted/30 px-2.5 py-1.5 text-left text-[12px] font-medium outline-none hover:bg-muted/60 focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <FileText aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
        Brief received
        <ChevronRight aria-hidden="true" className="ml-auto size-3.5 shrink-0 text-muted-foreground" />
      </button>
    )
  }
  switch (entry.kind) {
    case 'system':
      return null
    case 'user':
      return (
        <div className="rounded-lg border bg-muted/30 px-3 py-2.5">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium text-muted-foreground">
            <MessageSquare aria-hidden="true" className="size-3.5" /> Received
          </p>
          {/* a text can run to pages: it keeps its own scroll, so the turn's work stays in view */}
          <Segments segments={segments} className="max-h-72 overflow-y-auto pr-1 [overflow-wrap:anywhere]" />
        </div>
      )
    case 'assistant':
      return (
        <div className="flex gap-2.5">
          <Sparkles aria-hidden="true" className="mt-1 size-3.5 shrink-0 text-muted-foreground" />
          <Segments segments={segments} className="min-w-0 flex-1 [overflow-wrap:anywhere]" />
        </div>
      )
    case 'tool_call':
      return <ToolCall call={entry} result={entry.call_id ? results.get(entry.call_id) : undefined} />
    case 'tool_result':
      return (
        <div className={cn('rounded-lg border bg-card px-3 py-2', entry.is_error && 'border-destructive/50')}>
          <Label>{entry.is_error ? 'Failed' : 'Result of'} {entry.title ?? entry.name ?? 'a call'}</Label>
          <pre className={cn(pre, 'max-h-64 overflow-auto', entry.is_error && 'text-destructive')}><Plain segments={segments} /></pre>
        </div>
      )
  }
}

function Turn({ turn, tasks, onBrief }: { turn: UnitSessionTurn; tasks: Map<UnitSessionEntry, Task>; onBrief(task: Task): void }) {
  const entries = turn.entries ?? []
  const calls = new Set(entries.filter((e) => e.kind === 'tool_call' && e.call_id).map((e) => e.call_id as string))
  const results = new Map<string, UnitSessionEntry>()
  for (const e of entries) if (e.kind === 'tool_result' && e.call_id && calls.has(e.call_id)) results.set(e.call_id, e)
  return (
    <section aria-label={`Turn ${turn.id}`} className="space-y-3 px-4 pt-3 pb-1">
      <div className="flex items-center gap-2 text-[10.5px] text-muted-foreground" aria-hidden="true">
        <span className="h-px flex-1 bg-border" />
        <span className="font-mono">{turn.id}</span>
        <span className="h-px flex-1 bg-border" />
      </div>
      {entries.map((entry, i) =>
        entry.kind === 'system' || (entry.kind === 'tool_result' && entry.call_id && results.get(entry.call_id) === entry)
          ? null
          : <Entry key={i} entry={entry} results={results} task={tasks.get(entry)} onBrief={onBrief} />,
      )}
    </section>
  )
}

/** A time as the app reads one ("5 minutes ago"), the exact time on hover; nothing when none was recorded. */
function Ago({ iso, now }: { iso: string | null; now: number }) {
  const ago = relativeAgo(iso, now)
  return ago && iso ? <time dateTime={iso} title={new Date(iso).toLocaleString()}>{ago}</time> : null
}

/** Where a steer stands, in words: its state from the ledger (row H5), with the turn that read it. */
function steerState(steer: UnitSteer): string {
  if (steer.state === 'queued') return 'Queued: delivered at the agent\'s next step'
  if (steer.state === 'delivered') return steer.turn ? `Delivered in turn ${steer.turn}` : 'Delivered'
  return steer.reason ? `Not delivered: ${steer.reason}` : 'Not delivered'
}

/** One message the human sent this agent: its text, when it was sent, and where it stands (row H5); an
 *  announcement reads as told to the whole team (module announce). */
function SteerLine({ steer, now }: { steer: UnitSteer; now: number }) {
  const told = steer.kind === 'announcement'
  return (
    <li className="rounded-lg border border-l-2 border-l-primary/50 bg-muted/30 px-3 py-2.5">
      <p className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium text-muted-foreground">
        {told
          ? <><Megaphone aria-hidden="true" className="size-3.5" /> You told the team <Ago iso={steer.sent_at} now={now} /></>
          : <><ArrowUp aria-hidden="true" className="size-3.5" /> You sent <Ago iso={steer.sent_at} now={now} /></>}
      </p>
      <p className="text-[13px] whitespace-pre-wrap [overflow-wrap:anywhere]">{steer.text}</p>
      <p className={cn('mt-1.5 text-[11.5px]', steer.state === 'not_delivered' ? 'text-destructive' : 'text-muted-foreground')}>
        {steerState(steer)}
        {steer.state !== 'queued' && steer.state_at && <> · <Ago iso={steer.state_at} now={now} /></>}
      </p>
    </li>
  )
}

/** What the human sent this agent (its steers, its copies of announcements), in the order sent, from the run's
 *  stream (the ledger): they stay when the panel closes or the page reloads. */
function Steers({ steers }: { steers: UnitSteer[] }) {
  const now = useNow()
  return (
    <section aria-label="What you sent" className="space-y-3 px-4 pt-3 pb-1">
      <div className="flex items-center gap-2 text-[10.5px] text-muted-foreground" aria-hidden="true">
        <span className="h-px flex-1 bg-border" />
        <span>What you sent</span>
        <span className="h-px flex-1 bg-border" />
      </div>
      <ul className="space-y-3">
        {steers.map((steer) => <SteerLine key={steer.msg_id} steer={steer} now={now} />)}
      </ul>
    </section>
  )
}

/** Within this many pixels of the end, the reader is at the end, and new entries keep it there. */
const AT_END_PX = 24

function Activity({ unit, session, tasks, onBrief, shown }: {
  unit: UnitUpdate
  session: ReturnType<typeof useSession>
  tasks: Task[]
  onBrief(task: Task): void
  /** Whether its tab is the one shown: it stays mounted behind the others, so opened calls stay open. */
  shown: boolean
}) {
  const turns = session.data?.turns ?? []
  const steers = unit.steers ?? []
  const byEntry = new Map(tasks.map((t) => [t.entry, t]))
  const scroller = useRef<HTMLDivElement>(null)
  const count = turns.reduce((n, t) => n + (t.entries?.length ?? 0), steers.length)
  // where the reader is: at the end (new entries keep them there), else the offset they scrolled to, kept while
  // the tab is hidden (a hidden box forgets its offset)
  const place = useRef({ atEnd: true, top: 0 })
  const onScroll = () => {
    const box = scroller.current
    if (!box || box.clientHeight === 0) return
    place.current = { atEnd: box.scrollHeight - box.scrollTop - box.clientHeight <= AT_END_PX, top: box.scrollTop }
  }
  // to the end on new entries, unless the reader scrolled up; back where they were when the tab shows again. A
  // block body (DOCS "Effects return nothing"), and the scroller itself moved, so no ancestor (the map's box) is
  useLayoutEffect(() => {
    const box = scroller.current
    if (!box || !shown) return
    box.scrollTop = place.current.atEnd ? box.scrollHeight : place.current.top
  }, [unit.instance, count, shown])
  return (
    <div ref={scroller} onScroll={onScroll} className="h-full overflow-y-auto pb-3">
      {session.isPending && <p className="px-4 py-3 text-[13px] text-muted-foreground">Loading the session…</p>}
      {session.isError && <p role="alert" className="px-4 py-3 text-[13px] text-destructive">{errorText(session.error)}</p>}
      {session.isSuccess && turns.length === 0 && (
        <div className={cn('grid place-items-center px-8 text-center', steers.length ? 'py-6' : 'h-full')}>
          <div>
            <p className="text-sm font-medium">No turns yet</p>
            <p className="mt-1 text-[13px] text-muted-foreground">{unit.instance} starts when its parent briefs it. Its turns appear here as they happen.</p>
          </div>
        </div>
      )}
      {turns.map((turn, i) => <Turn key={`${i}:${turn.id}`} turn={turn} tasks={byEntry} onBrief={onBrief} />)}
      {steers.length > 0 && <Steers steers={steers} />}
    </div>
  )
}

// ---------- Brief ----------

function Brief({ unit, session, task }: { unit: UnitUpdate; session: ReturnType<typeof useSession>; task: Task | undefined }) {
  const [raw, setRaw] = useState(false)
  if (!task) {
    return (
      <p className="px-4 py-3 text-[13px] text-muted-foreground">
        {session.isPending ? 'Loading the session…' : `No brief yet: ${unit.instance} has not been briefed.`}
      </p>
    )
  }
  return (
    <div className="h-full overflow-y-auto px-4 py-3">
      <div className="mb-2 flex items-center gap-2">
        <p className="min-w-0 flex-1 truncate text-[11.5px] text-muted-foreground">
          Received in turn <span className="font-mono">{task.turn}</span>
        </p>
        <Button variant="outline" size="sm" className="h-6 px-2 text-[11px]" aria-pressed={raw} onClick={() => setRaw(!raw)}>
          Show raw
        </Button>
      </div>
      {raw
        ? <pre className={pre}><Plain segments={task.entry.segments ?? []} /></pre>
        : <Segments segments={task.entry.brief ?? []} className="[overflow-wrap:anywhere]" />}
    </div>
  )
}

// ---------- Details ----------

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[6.5rem_1fr] gap-2 py-1">
      <dt className="text-[11.5px] text-muted-foreground">{label}</dt>
      <dd className="min-w-0 text-[12px] font-medium break-all">{children}</dd>
    </div>
  )
}

function Details({ unit, session }: { unit: UnitUpdate; session: ReturnType<typeof useSession> }) {
  const turns = session.data?.turns ?? []
  // the latest turn's system prompt: what the unit reads now
  const system = turns.flatMap((t) => t.entries ?? []).filter((e) => e.kind === 'system').at(-1)
  return (
    <div className="h-full space-y-3 overflow-y-auto px-4 py-3">
      <dl>
        <Fact label="Definition">{unit.definition}</Fact>
        <Fact label="Model">
          {unit.model_id
            ? withHarness([unit.provider, unit.model_id].filter(Boolean).join(' · '), unit.runtime)
            : <><span className="font-normal text-muted-foreground">not recorded</span>{unit.runtime && ` · ${unit.runtime}`}</>}
        </Fact>
        <Fact label="Member">{unit.model ?? <span className="font-normal text-muted-foreground">none</span>}</Fact>
        <Fact label="Parent">{unit.parent ?? 'none'}</Fact>
        <Fact label="Instance"><span className="font-mono">{unit.instance}</span></Fact>
        <Fact label="Turns">
          {turns.length === 0
            ? <span className="font-normal text-muted-foreground">{session.isPending ? 'loading…' : 'none yet'}</span>
            : (
              <ul className="space-y-0.5 font-mono font-normal">
                {turns.map((t, i) => (
                  <li key={`${i}:${t.id}`}>{t.id}{t.task_receipt && <span className="text-muted-foreground"> · {t.task_receipt}</span>}</li>
                ))}
              </ul>
            )}
        </Fact>
      </dl>
      {system && (
        <Collapsible className="group/row rounded-lg border bg-muted/30">
          <CollapsibleTrigger className="flex w-full items-center gap-1.5 rounded-lg px-3 py-1.5 text-left text-[11.5px] font-medium text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50">
            <ChevronRight aria-hidden="true" className={chevron} /> System prompt
          </CollapsibleTrigger>
          <CollapsibleContent className="border-t px-3 py-2.5">
            <Segments segments={system.segments ?? []} className="[overflow-wrap:anywhere]" />
          </CollapsibleContent>
        </Collapsible>
      )}
    </div>
  )
}

// ---------- Steer ----------

/** Why the steer box is off, in words (the decision is `can_steer` and the run's state). */
function steerOff(unit: UnitUpdate, running: boolean): string {
  if (!running) return 'The run is not running; resume it to steer.'
  if (unit.status === 'stopped') return `${unit.instance} was stopped${unit.stopped_by ? ` by ${unit.stopped_by}` : ''}; a steer cannot reach it.`
  if (unit.kind === 'overseer') return 'The overseer takes no steer: it judges each spawn on its own.'
  if (unit.kind === 'colead') return 'A co-lead takes no steer: it reviews its link\'s submission.'
  return `${unit.instance} cannot be steered now.`
}

/** The words under the box: the run's reply to what it sent, or why nothing was sent. */
type Said = { tone: 'ok' | 'error' | 'hint'; text: string }

/** The unit's box: answers `question` (this unit's question or report awaiting the human) by its query id while
 *  there is one, else steers the unit. `focus` changes when a Reply in the thread addressed this panel. */
function SteerBox({ runId, unit, running, question, focus }: {
  runId: string
  unit: UnitUpdate
  running: boolean
  question?: ConversationEntry
  focus?: number
}) {
  const key = draftKey(runId, unit.instance)
  const queryId = question?.query_id ?? null
  // words a `/steer` in the thread left for this unit: shown at once, taken from the store after the draw
  const [seeded] = useState(() => useSteerDraft.getState().drafts[key] ?? '')
  const [text, setText] = useState(seeded)
  /** The question the box's words were begun against (null: none was open, or a `/steer` placed them), so words
   *  answer only the question they were begun for. */
  const typedFor = useRef<string | null>(null)
  const draft = useSteerDraft((s) => s.drafts[key])
  const box = useRef<HTMLTextAreaElement>(null)
  const fresh = useRef(true)
  // words not sent stay for the unit when the panel closes or another unit opens: given back to the store
  const unsent = useRef(text)
  unsent.current = text
  useEffect(() => () => {
    if (unsent.current.trim()) useSteerDraft.getState().put(key, unsent.current)
  }, [key])
  useEffect(() => {
    if (draft === undefined) return
    const words = useSteerDraft.getState().take(key)
    // the draft the box was drawn with is already in it; a later one (the inspector open, a `/steer` typed again)
    // is added after what the box holds, and a `/steer <agent>` with no words wipes nothing
    const drawnWith = fresh.current && words === seeded
    fresh.current = false
    // words a `/steer` placed were begun for no question
    if (words && !drawnWith) typedFor.current = null
    // (a box already ending with the words, as React's development double mount hands them back, keeps them once)
    if (words && !drawnWith) setText((current) => (!current.trim() ? words : current.trimEnd().endsWith(words) ? current : `${current.trimEnd()}\n${words}`))
    box.current?.focus()
  }, [draft, key])
  // a Reply in the thread addressed this box
  useEffect(() => {
    if (focus !== undefined) box.current?.focus()
  }, [focus])
  const [busy, setBusy] = useState(false)
  // the server's answer to the last answer or steer, or why nothing was sent, shown under the box
  const [said, setSaid] = useState<Said | null>(null)
  const report = question?.kind === 'report'
  const reachable = queryId !== null || (running && unit.can_steer)
  const name = `${queryId !== null ? 'Answer' : 'Steer'} ${unit.instance}`
  const send = async () => {
    const sent = text
    const t = sent.trim()
    if (!t || !reachable || busy) return
    if (queryId !== null && typedFor.current !== queryId) {
      // words begun for another question, or for none (a steer, a `/steer` draft): kept, not sent; the next Enter
      // answers the one now open (review F3)
      const another = typedFor.current !== null ? 'a new' : 'a'
      typedFor.current = queryId
      return setSaid({ tone: 'hint', text: report
        ? `${unit.instance} filed ${another} report while you typed. Read it, then press Enter again to reply to it.`
        : `${unit.instance} asked ${another} question while you typed. Read it, then press Enter again to answer it.` })
    }
    setBusy(true)
    setSaid(null)
    try {
      const reply = queryId !== null
        ? await answer(runId, { query_id: queryId, text: t })
        : await steer(runId, { to: unit.instance, text: t })
      setSaid({ tone: reply.ok ? 'ok' : 'error', text: reply.text })
      // emptied only when the server took it and the box still holds what was sent
      if (reply.ok) setText((current) => (current === sent ? '' : current))
    } catch (error) {
      // the words stay in the box
      setSaid({ tone: 'error', text: errorText(error) })
    } finally {
      setBusy(false)
    }
  }
  const placeholder = queryId !== null
    ? report ? `Reply to ${unit.instance}'s report…` : `Answer ${unit.instance}'s question…`
    : reachable ? `${name}…` : steerOff(unit, running)
  const footer = queryId !== null
    ? report ? `Enter replies to ${unit.instance}'s report${question?.version != null ? ` v${question.version}` : ''}` : `Enter answers ${unit.instance}'s question`
    : reachable ? 'Guides the agent. It cannot be cited.' : ''
  return (
    <div className="shrink-0 border-t bg-background p-3">
      <div className={cn(
        'rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40',
        queryId !== null && 'border-status-waiting/60',
        !reachable && 'opacity-60',
      )}>
        <Textarea
          ref={box}
          aria-label={name}
          value={text}
          disabled={!reachable}
          onChange={(e) => {
            const value = e.target.value
            if (text === '' && value !== '') typedFor.current = queryId
            if (value === '') typedFor.current = null
            setText(value)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              void send()
            }
          }}
          placeholder={placeholder}
          rows={1}
          className="max-h-32 min-h-11 resize-none border-0 bg-transparent px-3 py-2.5 text-[13px] shadow-none focus-visible:ring-0 dark:bg-transparent"
        />
        <div className="flex items-center justify-between px-2 pb-2">
          <span className="pl-1 text-[11px] text-muted-foreground">{footer}</span>
          <Button size="icon-sm" className="rounded-lg" disabled={!reachable || busy || !text.trim()} onClick={() => void send()} aria-label={name}>
            <ArrowUp />
          </Button>
        </div>
      </div>
      {said && (
        <p role="status" className={cn('mt-1.5 px-1 text-[12px] [overflow-wrap:anywhere]',
          said.tone === 'ok' ? 'text-muted-foreground' : said.tone === 'hint' ? 'text-status-waiting-fg' : 'text-destructive')}>
          {said.text}
        </p>
      )}
    </div>
  )
}

// ---------- the inspector ----------

type Tab = 'activity' | 'brief' | 'details'

function Header({ unit, running, cost }: { unit: UnitUpdate; running: boolean; cost: number }) {
  // every 5 s, so a time in seconds moves too
  const now = useNow(5_000)
  // a stopped unit shows no time: a unit read stopped because the run died keeps its last working row's time (row SV)
  const since = unit.status === 'stopped' ? null : durationSince(unit.since, now)
  return (
    <div className="shrink-0 border-b px-4 pt-3 pb-2.5">
      <div className="flex items-center gap-2">
        <h2 className="min-w-0 truncate text-[15px] font-semibold">{unit.instance}</h2>
        <StatusPill value={unit.status} live={running}>
          {unit.status === 'stopped' && unit.stopped_by
            ? `stopped by ${unit.stopped_by}`
            : <span className="inline-block first-letter:uppercase">{statusWords(unit.status)}</span>}
        </StatusPill>
        {since && <span className="shrink-0 text-[11.5px] text-muted-foreground tabular-nums">for {since}</span>}
        <Cost usd={cost} className="ml-auto shrink-0 font-mono text-[13px] font-medium" />
      </div>
      {(unit.model || unit.model_id) && (
        <p className="mt-1 truncate font-mono text-[11.5px] text-muted-foreground" title="Model">
          {[unit.model, unit.model_id].filter(Boolean).join(' · ')}
        </p>
      )}
    </div>
  )
}

export function SessionPanel({ runId, unit, running, question, focus }: {
  runId: string
  unit: UnitUpdate
  running: boolean
  /** This unit's question or report awaiting the human, which the box answers (`questionOf`); none: it steers. */
  question?: ConversationEntry
  /** Changes when a Reply in the thread opened or addressed this panel: the box takes the focus. */
  focus?: number
}) {
  const session = useSession(runId, unit.instance)
  const tasks = tasksOf(session.data)
  const [tab, setTab] = useState<Tab>('activity')
  // the task the Brief tab shows: the one a "Brief received" line opened, else the latest
  const [chosen, setChosen] = useState<number | null>(null)
  const task = (chosen === null ? undefined : tasks[chosen]) ?? tasks.at(-1)
  const trigger = 'flex-none px-2.5 text-[12.5px]'
  return (
    <div className="flex h-full min-h-0 flex-col">
      <Header unit={unit} running={running} cost={session.data?.cost_usd ?? unit.cost_usd} />
      <Tabs
        value={tab}
        onValueChange={(value) => {
          // a tab chosen by hand shows the latest brief
          setChosen(null)
          setTab(value as Tab)
        }}
        className="min-h-0 flex-1 gap-0"
      >
        <TabsList variant="line" className="h-9 w-full shrink-0 justify-start rounded-none border-b px-2">
          <TabsTrigger value="activity" className={trigger}>Activity</TabsTrigger>
          <TabsTrigger value="brief" className={trigger}>Brief</TabsTrigger>
          <TabsTrigger value="details" className={trigger}>Details</TabsTrigger>
        </TabsList>
        {/* kept mounted (hidden when another tab shows), so calls opened and the place read survive a tab switch */}
        <TabsContent value="activity" forceMount hidden={tab !== 'activity'} className="min-h-0">
          <Activity
            unit={unit}
            session={session}
            tasks={tasks}
            shown={tab === 'activity'}
            onBrief={(t) => {
              setChosen(t.index)
              setTab('brief')
            }}
          />
        </TabsContent>
        <TabsContent value="brief" className="min-h-0">
          <Brief key={task?.index ?? -1} unit={unit} session={session} task={task} />
        </TabsContent>
        <TabsContent value="details" className="min-h-0">
          <Details unit={unit} session={session} />
        </TabsContent>
      </Tabs>
      <SteerBox key={unit.instance} runId={runId} unit={unit} running={running} question={question} focus={focus} />
    </div>
  )
}
