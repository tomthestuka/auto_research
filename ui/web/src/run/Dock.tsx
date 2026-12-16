// The run's dock (module ui_attention, row A; on row R's conversation panel): the run level, always beside the map
// and never tabbed with a unit. Region "Conversation": the thread with the human in the ledger's order (the root's
// questions and reports, the human's replies with the front-end each came by, notices, and the run's own lines as
// dividers; a steer's lines stay with the unit, in its inspector), and one message box. While a question or a
// report awaits the human (`openQuery`), it is pinned at the top as region "Needs you", holding the message box;
// otherwise the box sits at the dock's foot: one box at a time (main's ruling 2). Plain text answers the pinned
// entry by its query id; "/" in the empty box opens the command palette holding "/" (call C-1: a command typed on
// lands there); a command sent from the box runs through `runCommand` (run/command.ts), the palette's handler too:
// `/status [q]` asks, `/stop` confirms, `/steer <agent> <text>` opens that agent's inspector with the words in its
// steer box, unsent (main's ruling 3); its hints show under the box. Which entry is open is the server's flag; the
// browser only picks the latest.
import { ArrowUp, CircleCheck, ExternalLink, MessageCircleQuestion, MessagesSquare, Pin, Scale, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { answer, reportUrl, status } from '@/api/client'
import { Segments } from '@/common/Segments'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import { usePalette } from '@/store/palette'
import type { ConversationEntry, RunListItem, TalkReply, UnitUpdate } from '@/types/api'
import { COMMAND_WORDS, runCommand } from './command'
import { clock, showError, showReply } from './notify'

const SOURCE: Record<string, string> = { ui: 'via this page', telegram: 'via Telegram', cli: 'via the terminal' }

/** The launch ping's asker (`hitl.router.PREFLIGHT`): its question proves the run's remote channel, so it is
 *  answered there only; the page shows it read-only and never answers it (row LV6b-P, the user's ruling). */
export const LAUNCH_PING = 'preflight'

/** A question or report the server marks open for the human, the launch ping excepted (answered on the run's
 *  channel only): what `waiting` counts on the runs list (row SV). */
export function awaitsHuman(e: ConversationEntry): boolean {
  return (e.kind === 'question' || e.kind === 'report') && e.open === true && e.sender !== LAUNCH_PING
}

/** The latest entry awaiting the human that can be answered (it has a query id). */
export function openQuery(entries: ConversationEntry[]): ConversationEntry | undefined {
  let found: ConversationEntry | undefined
  for (const e of entries) if (awaitsHuman(e) && e.query_id && (!found || e.seq > found.seq)) found = e
  return found
}

/** How many entries await the human (the open run's count, from its stream). */
export function waitingCount(entries: ConversationEntry[]): number {
  return entries.filter(awaitsHuman).length
}

function OnChannel() {
  return <span className="text-[10.5px]">answer it on the run's channel</span>
}

function Who({ name, at, extra }: { name: string; at: string; extra?: React.ReactNode }) {
  return (
    <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
      <span className="font-medium text-foreground/80">{name}</span>
      <span className="font-mono text-[10.5px] tabular-nums">{clock(at)}</span>
      {extra}
    </p>
  )
}

function Waiting() {
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-status-waiting-bg px-1.5 text-[10.5px] font-medium text-status-waiting-fg">
      <MessageCircleQuestion aria-hidden="true" className="size-3" /> waiting for you
    </span>
  )
}

const RUN_WORDS: Record<string, string> = {
  started: 'Run started', resumed: 'Run resumed', finished: 'Run finished', stopped: 'Run stopped', failed: 'Run failed',
}

/** A `run` entry (the run started, resumed or ended): a divider across the thread. */
function RunDivider({ e }: { e: ConversationEntry }) {
  const words = RUN_WORDS[e.run ?? ''] ?? 'Run'
  const at = clock(e.at)
  return (
    <div role="separator" aria-label={at ? `${words} at ${at}` : words} className="flex items-center gap-3 text-[11px] text-muted-foreground">
      <span aria-hidden="true" className="h-px flex-1 bg-border" />
      <span aria-hidden="true" className="shrink-0">
        {words} <span className="font-mono text-[10px] tabular-nums opacity-80">{at}</span>
      </span>
      <span aria-hidden="true" className="h-px flex-1 bg-border" />
    </div>
  )
}

/** Where the pinned entry stands in the thread: one line, its words in the "Needs you" card above. */
function PinnedMark({ e }: { e: ConversationEntry }) {
  return (
    <p className="flex items-center justify-center gap-1.5 text-[11.5px] text-muted-foreground">
      <Pin aria-hidden="true" className="size-3" />
      {e.sender ?? 'the root'}'s {e.kind === 'report' ? 'report' : 'question'} is pinned above
      <span className="font-mono text-[10px] opacity-70">{clock(e.at)}</span>
    </p>
  )
}

function ReportLink({ runId, version, className }: { runId: string; version: number; className?: string }) {
  return (
    <a
      href={reportUrl(runId, version)}
      target="_blank"
      rel="noopener noreferrer"
      className={cn('inline-flex items-center gap-1 text-[12px] text-muted-foreground hover:text-foreground', className)}
    >
      Open <ExternalLink aria-hidden="true" className="size-3" />
    </a>
  )
}

function Entry({ runId, e }: { runId: string; e: ConversationEntry }) {
  switch (e.kind) {
    case 'run':
      return <RunDivider e={e} />
    case 'notice':
      return (
        <div className="mx-auto flex max-w-[92%] items-start justify-center gap-1.5 text-center text-[11.5px] leading-snug text-muted-foreground">
          <Segments segments={e.text} className="min-w-0 text-[11.5px] leading-snug" />
          <span className="shrink-0 font-mono text-[10px] opacity-70">{clock(e.at)}</span>
        </div>
      )
    case 'question':
      return (
        <div className="flex gap-2.5">
          <span aria-hidden="true" className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full bg-muted">
            <Scale className="size-3.5" />
          </span>
          <div className="min-w-0 flex-1">
            <Who name={e.sender ?? 'unit'} at={e.at} extra={e.open ? (e.sender === LAUNCH_PING ? <OnChannel /> : <Waiting />) : e.open === false ? <span className="text-[10.5px]">answered</span> : null} />
            <div className={cn('rounded-2xl rounded-tl-md border bg-card px-3.5 py-2.5', e.open && 'border-status-waiting/60')}>
              <Segments segments={e.text} />
            </div>
          </div>
        </div>
      )
    case 'report':
      return (
        <div className="flex gap-2.5">
          <span aria-hidden="true" className="mt-0.5 grid size-7 shrink-0 place-items-center rounded-full bg-muted">
            <Scale className="size-3.5" />
          </span>
          <div className="min-w-0 flex-1">
            <Who name={e.sender ?? 'unit'} at={e.at} extra={e.open ? <Waiting /> : null} />
            <div className={cn('overflow-hidden rounded-2xl rounded-tl-md border bg-card', e.open && 'border-status-waiting/60')}>
              <div className="flex items-center gap-2 border-b bg-muted/40 px-3.5 py-2">
                <CircleCheck aria-hidden="true" className="size-4 text-status-filed" />
                <span className="text-[12px] font-medium">Report{e.version != null ? ` v${e.version}` : ''}</span>
                {e.version != null && <ReportLink runId={runId} version={e.version} className="ml-auto" />}
              </div>
              <Segments segments={e.text} className="px-3.5 py-2.5" />
            </div>
          </div>
        </div>
      )
    case 'reply':
      return (
        <div className="flex flex-col items-end">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
            <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 text-[10.5px] font-medium">
              <Send aria-hidden="true" className="size-3" /> {e.source ? (SOURCE[e.source] ?? `via ${e.source}`) : 'reply'}
            </span>
            {e.query_id && <span className="text-[10.5px]">· to {e.query_id}</span>}
            <span className="font-mono text-[10.5px] tabular-nums">{clock(e.at)}</span>
          </p>
          <div className="max-w-[85%] rounded-2xl rounded-tr-md bg-secondary px-3.5 py-2">
            <Segments segments={e.text} />
          </div>
        </div>
      )
  }
  return null
}

/** The pinned card: who waits, what they asked or filed, and the message box. */
function NeedsYou({ runId, e, children }: { runId: string; e: ConversationEntry; children: React.ReactNode }) {
  const report = e.kind === 'report'
  return (
    <section
      aria-label="Needs you"
      className="m-3 mb-0 flex max-h-[60%] shrink-0 flex-col overflow-hidden rounded-xl border border-status-waiting/60 bg-card shadow-[0_0_0_3px_var(--status-waiting-bg)]"
    >
      <div className="flex shrink-0 items-center gap-2 bg-status-waiting-bg px-3.5 py-2 text-[12px] text-status-waiting-fg">
        <MessageCircleQuestion aria-hidden="true" className="size-4 shrink-0" />
        <span className="shrink-0 font-semibold whitespace-nowrap">Needs you</span>
        <span aria-hidden="true">·</span>
        <span className="min-w-0 truncate">
          <span className="font-medium">{e.sender ?? 'the root'}</span> {report ? 'filed a report' : 'asks'}
        </span>
        <span className="ml-auto shrink-0 font-mono text-[10.5px] tabular-nums opacity-80">{clock(e.at)}</span>
      </div>
      {report && (
        <div className="flex shrink-0 items-center gap-2 border-b px-3.5 py-2">
          <CircleCheck aria-hidden="true" className="size-4 text-status-filed" />
          <span className="text-[12px] font-medium">Report{e.version != null ? ` v${e.version}` : ''}</span>
          {e.version != null && <ReportLink runId={runId} version={e.version} className="ml-auto" />}
        </div>
      )}
      {/* a report can run long: it scrolls inside the card, so the box stays in view */}
      <Segments segments={e.text} className="min-h-0 overflow-y-auto px-3.5 py-2.5 [overflow-wrap:anywhere]" />
      <div className="shrink-0 px-2.5 pb-2.5">{children}</div>
    </section>
  )
}

export interface DockProps {
  run: RunListItem
  entries: ConversationEntry[]
  /** The run's units by instance: a `/steer` must name one. */
  units: Record<string, UnitUpdate>
  /** The page's stop confirmation. */
  onStop(): void
  /** Opens `agent`'s inspector with `words` placed in its steer box, unsent. */
  onSteer(agent: string, words: string): void
  /** The line under the box (a command's hint), the page's so the palette's commands answer here too. */
  hint: string | null
  onHint(hint: string | null): void
  /** A text the palette handed over that names no command (its "Send <text>"): put in the box and sent as the box
   *  sends it, the answer to the open question (main's ruling, 2026-12-08); `seq` tells one hand-over from the next. */
  handed?: { text: string; seq: number } | null
}

export function Dock({ run, entries, units, onStop, onSteer, hint, onHint: setHint, handed = null }: DockProps) {
  const running = run.state === 'running'
  const open = openQuery(entries)
  // only a running run can take an answer: a run not running draws every entry in the thread
  const pinned = running ? open : undefined
  // a steer's lines go to the inspector of the unit it names; one naming no unit the run holds (refused, or its
  // target unknown) stays in the thread, so no words are lost (review ui_attention.md finding 2)
  const thread = entries.filter((e) => e.command !== 'steer' || !e.to || !Object.hasOwn(units, e.to))
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const dock = useRef<HTMLElement>(null)
  const end = useRef<HTMLDivElement>(null)
  /** The query the box's words were begun against (null: none was open), so words typed for one question never
   *  answer the next one that replaced it in the card. */
  const typedFor = useRef<string | null>(null)
  const placement = pinned ? 'card' : 'foot'
  const placed = useRef<string | null>(null)

  // a block body: Chromium's scrollIntoView answers a Promise, which an arrow would hand React as a cleanup
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [thread.length])

  // The box moves between the card and the foot (one box, remounted there; its words are this component's). It
  // takes focus entering the card when nothing else holds focus or focus was in the dock, and on moving back to
  // the foot when nothing holds focus (it was in the card that went); never on the page's first draw at the foot.
  useEffect(() => {
    const before = placed.current
    placed.current = placement
    if (before === placement) return
    const active = document.activeElement
    const idle = active === null || active === document.body
    const inDock = active !== null && dock.current?.contains(active) === true
    if (placement === 'card' ? idle || inDock : before !== null && idle) box.current?.focus()
  }, [placement])

  /** Sends `request` and shows the reply. The box is emptied only when the server took the request (`ok`) and the box still holds the text
   *  sent (`sent`), so a refused text stays to be resent and words typed meanwhile are kept. */
  const sending = async (request: () => Promise<TalkReply>, sent?: string) => {
    setBusy(true)
    try {
      const reply = await request()
      showReply(reply)
      if (reply.ok && sent !== undefined) setText((current) => (current === sent ? '' : current))
    } catch (error) {
      showError(error)
    } finally {
      setBusy(false)
    }
  }

  const send = () => submit(text)
  /** Sends `raw` as the box's words: a command runs; anything else answers the open question. */
  const submit = (raw: string) => {
    const text = raw
    const t = text.trim()
    if (!t || !running || busy) return
    const command = runCommand(t, {
      units,
      status: (question) => void sending(() => status(run.id, { question }), text),
      stop: () => {
        setText('')
        onStop()
      },
      steer: (agent, words) => {
        setText('')
        onSteer(agent, words)
      },
      hint: setHint,
    })
    if (command) return
    if (!open?.query_id) return setHint(`Nothing is waiting for your answer. ${COMMAND_WORDS}`)
    const queryId = open.query_id
    if (typedFor.current !== null && typedFor.current !== queryId) {
      // the question changed under the words: shown, not sent; the next Send answers the one now pinned
      typedFor.current = queryId
      return setHint(`${open.sender ?? 'The root'} ${open.kind === 'report' ? 'filed a new report' : 'asked a new question'} while you typed. Read it, then press Enter again to answer it.`)
    }
    void sending(() => answer(run.id, { query_id: queryId, text: t }), text)
  }

  // the palette's hand-over: once per `seq`, the words begun against the question open now
  const handedSeq = useRef<number | null>(null)
  useEffect(() => {
    if (!handed || handed.seq === handedSeq.current) return
    handedSeq.current = handed.seq
    typedFor.current = open?.query_id ?? null
    setText(handed.text)
    submit(handed.text)
  }, [handed])

  const placeholder = !running
    ? run.state === 'finished'
      ? 'This run has finished; its conversation is read-only. Start a new run to ask more.'
      : 'The run is not running. Resume it to answer, steer or ask its status.'
    : pinned
      ? `Answer ${pinned.sender ?? 'the question'}…`
      : 'Type / for commands'

  const composer = (
    <div className={cn(
      'rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40',
      pinned && 'border-status-waiting/60',
      // not running: the read-only text as a quiet strip, its disabled controls faint
      !running && 'border-transparent bg-transparent shadow-none [&_button:disabled]:opacity-35 [&_textarea]:min-h-0 [&_textarea]:px-1 [&_textarea]:py-0.5 [&_textarea]:text-[12.5px] [&_textarea:disabled]:cursor-default [&_textarea:disabled]:opacity-100',
    )}>
      <Textarea
        ref={box}
        aria-label="Message"
        aria-describedby={hint ? 'dock-hint' : undefined}
        value={text}
        disabled={!running}
        onChange={(e) => {
          const value = e.target.value
          if (text === '' && value !== '') typedFor.current = open?.query_id ?? null
          if (value === '') typedFor.current = null
          setText(value)
          setHint(null)
        }}
        onKeyDown={(e) => {
          if (e.key === '/' && text === '' && !e.metaKey && !e.ctrlKey && !e.altKey) {
            // "/" opens the palette holding it: the command typed on lands there, its first item runs it (C-1)
            e.preventDefault()
            usePalette.getState().setOpen(true, '/')
            return
          }
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            send()
          }
        }}
        placeholder={placeholder}
        rows={2}
        className="min-h-14 resize-none border-0 bg-transparent px-3 py-2.5 text-[13.5px] shadow-none focus-visible:ring-0 dark:bg-transparent"
      />
      <div className="flex items-center gap-1 px-2 pb-2">
        <span className="pl-1 text-[11px] text-muted-foreground">
          {running ? (pinned ? `Enter answers ${pinned.sender ?? 'the open question'}` : 'Type / for commands · ⌘K') : ''}
        </span>
        <Button size="icon-sm" className="ml-auto rounded-lg" disabled={!running || busy || !text.trim()} onClick={send} aria-label="Send">
          <ArrowUp />
        </Button>
      </div>
    </div>
  )
  const below = (
    <>
      {hint && (
        <p id="dock-hint" role="status" className="mt-1.5 px-1 text-[11.5px] leading-snug text-status-waiting-fg">{hint}</p>
      )}
      {running && run.channel === 'telegram' && (
        <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">Telegram is live too: the first answer wins; an answer here is echoed there.</p>
      )}
    </>
  )

  return (
    <aside ref={dock} className="flex w-[360px] shrink-0 flex-col border-l bg-background xl:w-[440px]">
      <section aria-label="Conversation" className="flex h-full min-h-0 flex-col">
        <h2 className="flex h-11 shrink-0 items-center gap-1.5 border-b px-4 text-[13px] font-medium">
          <MessagesSquare aria-hidden="true" className="size-4 text-muted-foreground" /> Conversation
        </h2>
        {pinned && (
          <NeedsYou runId={run.id} e={pinned}>
            {composer}
            {below}
          </NeedsYou>
        )}
        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
          {thread.every((e) => e.kind === 'run') && (
            // the scroller spaces its children by 1.25rem, the end marker included: the empty state leaves room for it
            <div className="grid h-[calc(100%-1.25rem)] place-items-center">
              <div className="max-w-72 text-center">
                <MessagesSquare aria-hidden="true" className="mx-auto size-5 text-muted-foreground" />
                <p className="mt-3 text-sm font-medium">No messages yet</p>
                <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">The root's questions and reports appear here, and you answer here.</p>
              </div>
            </div>
          )}
          {thread.map((e) => (pinned && e.seq === pinned.seq ? <PinnedMark key={e.seq} e={e} /> : <Entry key={e.seq} runId={run.id} e={e} />))}
          <div ref={end} />
        </div>
        {!pinned && (
          <div className={cn('border-t p-3', running ? 'bg-background' : 'bg-muted/30')}>
            {composer}
            {below}
          </div>
        )}
      </section>
    </aside>
  )
}
