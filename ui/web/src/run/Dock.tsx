// The run's dock (module ui_attention, row A; on row R's conversation panel): the run level, always beside the map
// and never tabbed with a unit. Region "Conversation": the thread with the human in the ledger's order (the root's
// questions and reports, the human's replies with the front-end each came by, notices, and the run's own lines as
// dividers; a steer's lines stay with the unit, in its inspector), and one message box, always at the dock's foot.
// While a question or a report awaits the human (`awaitsHuman`), it stays in the thread where it was asked, marked
// waiting, with a "Reply to <asker>" button that opens the asker's panel, its box addressed to that question (module
// announce, the user's ruling 2026-12-17: "replies in each agent's window"); scrolled out of view, a chip above the
// box leads back to it (module ui_dock). The box tells the whole team: plain text is announced to every live agent
// (`announce`), never an answer; "/" in the empty box opens the command palette holding "/" (call C-1: a command typed
// on lands there); a command sent from the box runs through `runCommand` (run/command.ts), the palette's handler too:
// `/status [q]` asks, `/stop` confirms, `/steer <agent> <text>` opens that agent's inspector with the words in its
// steer box, unsent (main's ruling 3); its hints show under the box. An announcement stands in the thread as the
// human's words "to the team". Which entry is open is the server's flag; the browser only picks the latest.
import { ArrowUp, CircleCheck, ExternalLink, Megaphone, MessageCircleQuestion, MessagesSquare, Reply, Scale, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { announce, reportUrl, status } from '@/api/client'
import { Segments } from '@/common/Segments'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import { usePalette } from '@/store/palette'
import type { ConversationEntry, RunListItem, TalkReply, UnitUpdate } from '@/types/api'
import { runCommand } from './command'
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

/** The entry `instance`'s panel answers (module announce): the one a Reply addressed (`addressed`, a query id)
 *  while it still awaits the human, else the latest of the unit's entries awaiting the human with a query id. */
export function questionOf(entries: ConversationEntry[], instance: string, addressed?: string | null): ConversationEntry | undefined {
  const mine = entries.filter((e) => e.sender === instance)
  return mine.find((e) => addressed && e.query_id === addressed && awaitsHuman(e)) ?? openQuery(mine)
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

/** An entry awaiting the human, answerable here: Reply opens its asker's panel, the box there addressed to it. */
function ReplyButton({ e, onReply }: { e: ConversationEntry; onReply(entry: ConversationEntry): void }) {
  const asker = e.sender ?? 'agent'
  return (
    <Button variant="outline" size="xs" className="mt-1.5 rounded-full text-[11.5px]" aria-label={`Reply to ${asker}`} onClick={() => onReply(e)}>
      <Reply aria-hidden="true" /> Reply
    </Button>
  )
}

/** The source a human's words came by, in words. */
const via = (source: string | null | undefined) => (source ? (SOURCE[source] ?? `via ${source}`) : null)

function Entry({ runId, e, onReply }: { runId: string; e: ConversationEntry; onReply?(entry: ConversationEntry): void }) {
  // the waiting emphasis: an entry awaiting the human, the launch ping excepted (answered on the run's channel)
  const waiting = awaitsHuman(e) && 'border-status-waiting bg-status-waiting-bg'
  // a Reply while the run can take one, for an entry with a query id to answer
  const reply = onReply && awaitsHuman(e) && e.query_id ? <ReplyButton e={e} onReply={onReply} /> : null
  switch (e.kind) {
    case 'run':
      return <RunDivider e={e} />
    case 'notice':
      if (e.sender === 'human' && e.command === 'announce') {
        // the human's words to the whole team (module announce): drawn as the human's, like a reply
        return (
          <div className="flex flex-col items-end">
            <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
              <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 text-[10.5px] font-medium">
                <Megaphone aria-hidden="true" className="size-3" /> to the team
              </span>
              {via(e.source) && <span className="text-[10.5px]">{via(e.source)}</span>}
              <span className="font-mono text-[10.5px] tabular-nums">{clock(e.at)}</span>
            </p>
            <div className="max-w-[85%] rounded-2xl rounded-tr-md bg-secondary px-3.5 py-2">
              <Segments segments={e.text} />
            </div>
          </div>
        )
      }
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
            <Who name={e.sender ?? 'agent'} at={e.at} extra={e.open ? (e.sender === LAUNCH_PING ? <OnChannel /> : <Waiting />) : e.open === false ? <span className="text-[10.5px]">answered</span> : null} />
            <div className={cn('rounded-2xl rounded-tl-md border bg-card px-3.5 py-2.5', waiting)}>
              <Segments segments={e.text} />
            </div>
            {reply}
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
            <div className={cn('overflow-hidden rounded-2xl rounded-tl-md border bg-card', waiting)}>
              <div className="flex items-center gap-2 border-b bg-muted/40 px-3.5 py-2">
                <CircleCheck aria-hidden="true" className="size-4 text-status-filed" />
                <span className="text-[12px] font-medium">Report{e.version != null ? ` v${e.version}` : ''}</span>
                {e.version != null && <ReportLink runId={runId} version={e.version} className="ml-auto" />}
              </div>
              <Segments segments={e.text} className="px-3.5 py-2.5" />
            </div>
            {reply}
          </div>
        </div>
      )
    case 'reply':
      return (
        <div className="flex flex-col items-end">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
            <span className="inline-flex items-center gap-1 rounded-full bg-muted px-1.5 text-[10.5px] font-medium">
              <Send aria-hidden="true" className="size-3" /> {via(e.source) ?? 'reply'}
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

export interface DockProps {
  run: RunListItem
  entries: ConversationEntry[]
  /** The run's units by instance: a `/steer` must name one. */
  units: Record<string, UnitUpdate>
  /** The page's stop confirmation. */
  onStop(): void
  /** Opens `agent`'s inspector with `words` placed in its steer box, unsent. */
  onSteer(agent: string, words: string): void
  /** Opens the asker's panel, its box focused and addressed to `entry` (a question or report awaiting the human). */
  onReply(entry: ConversationEntry): void
  /** The line under the box (a command's hint), the page's so the palette's commands answer here too. */
  hint: string | null
  onHint(hint: string | null): void
  /** A text the palette handed over that names no command (its "Send <text>"): put in the box and sent as the box
   *  sends it, announced to the team (module announce); `seq` tells one hand-over from the next. */
  handed?: { text: string; seq: number } | null
}

export function Dock({ run, entries, units, onStop, onSteer, onReply, hint, onHint: setHint, handed = null }: DockProps) {
  const running = run.state === 'running'
  // only a running run can take an answer: the entry the chip leads to
  const waiting = running ? openQuery(entries) : undefined
  // a steer's lines go to the inspector of the unit it names; one naming no unit the run holds (refused, or its
  // target unknown) stays in the thread, so no words are lost (review ui_attention.md finding 2)
  const thread = entries.filter((e) => e.command !== 'steer' || !e.to || !Object.hasOwn(units, e.to))
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const scroller = useRef<HTMLDivElement>(null)
  const end = useRef<HTMLDivElement>(null)
  /** The open entry's element in the thread, which the chip scrolls into view. */
  const openEntry = useRef<HTMLDivElement>(null)
  /** Whether the open entry is in the thread's view: no chip until the observer reports it out. */
  const [inView, setInView] = useState(true)

  // a block body: Chromium's scrollIntoView answers a Promise, which an arrow would hand React as a cleanup
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [thread.length])

  // one observer, on the open entry only, made anew when another entry opens
  useEffect(() => {
    setInView(true)
    const target = openEntry.current
    if (!target) return
    // one call may carry several records for the target, oldest first: the last is its view now
    const observer = new IntersectionObserver((seen) => setInView(seen[seen.length - 1].isIntersecting), { root: scroller.current })
    observer.observe(target)
    return () => observer.disconnect()
  }, [waiting?.seq])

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
  /** Sends `raw` as the box's words: a command runs; anything else is announced to the whole team. */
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
    void sending(() => announce(run.id, { text: t }), text)
  }

  // the palette's hand-over: once per `seq`, announced as the box announces
  const handedSeq = useRef<number | null>(null)
  useEffect(() => {
    if (!handed || handed.seq === handedSeq.current) return
    handedSeq.current = handed.seq
    setText(handed.text)
    submit(handed.text)
  }, [handed])

  const placeholder = !running
    ? run.state === 'finished'
      ? 'This run has finished; its conversation is read-only. Start a new run to ask more.'
      : 'The run is not running. Resume it to answer, steer or ask its status.'
    : 'Tell the team… (/ for commands)'

  const composer = (
    <div className={cn(
      'rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40',
      // not running: the read-only text as a quiet strip, its disabled controls faint
      !running && 'border-transparent bg-transparent shadow-none [&_button:disabled]:opacity-35 [&_textarea]:min-h-0 [&_textarea]:px-1 [&_textarea]:py-0.5 [&_textarea]:text-[12.5px] [&_textarea:disabled]:cursor-default [&_textarea:disabled]:opacity-100',
    )}>
      <Textarea
        aria-label="Message"
        aria-describedby={hint ? 'dock-hint' : undefined}
        value={text}
        disabled={!running}
        onChange={(e) => {
          setText(e.target.value)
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
          {running ? 'Enter tells every agent of the team · / for commands · ⌘K' : ''}
        </span>
        <Button size="icon-sm" className="ml-auto rounded-lg" disabled={!running || busy || !text.trim()} onClick={send} aria-label="Send">
          <ArrowUp />
        </Button>
      </div>
    </div>
  )
  return (
    <aside className="flex w-[360px] shrink-0 flex-col border-l bg-background xl:w-[440px]">
      <section aria-label="Conversation" className="flex h-full min-h-0 flex-col">
        <h2 className="flex h-11 shrink-0 items-center gap-1.5 border-b px-4 text-[13px] font-medium">
          <MessagesSquare aria-hidden="true" className="size-4 text-muted-foreground" /> Conversation
        </h2>
        <div ref={scroller} className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
          {thread.every((e) => e.kind === 'run') && (
            // the scroller spaces its children by 1.25rem, the end marker included: the empty state leaves room for it
            <div className="grid h-[calc(100%-1.25rem)] place-items-center">
              <div className="max-w-72 text-center">
                <MessagesSquare aria-hidden="true" className="mx-auto size-5 text-muted-foreground" />
                <p className="mt-3 text-sm font-medium">No messages yet</p>
                <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">Questions and reports from the run appear here.</p>
              </div>
            </div>
          )}
          {thread.map((e) => (
            <div key={e.seq} data-entry ref={e.seq === waiting?.seq ? openEntry : undefined}>
              <Entry runId={run.id} e={e} onReply={running ? onReply : undefined} />
            </div>
          ))}
          <div ref={end} />
        </div>
        <div className={cn('border-t p-3', running ? 'bg-background' : 'bg-muted/30')}>
          {waiting && !inView && (
            <button
              type="button"
              onClick={() => {
                openEntry.current?.scrollIntoView({ block: 'nearest' })
                // the chip goes once the entry shows: focus to the entry's Reply, the entry left where it was scrolled
                openEntry.current?.querySelector<HTMLButtonElement>('button[aria-label^="Reply to"]')?.focus({ preventScroll: true })
              }}
              className="mb-2 flex w-full items-center gap-1.5 rounded-lg border border-status-waiting/60 bg-status-waiting-bg px-2.5 py-1 text-left text-[12px] text-status-waiting-fg"
            >
              <MessageCircleQuestion aria-hidden="true" className="size-3.5 shrink-0" />
              <span className="min-w-0 truncate">
                <span className="font-medium">{waiting.sender ?? 'the root'}</span>
                {` ${waiting.kind === 'report' ? 'filed a report' : 'asks'} · jump`}
              </span>
            </button>
          )}
          {composer}
          {hint && (
            <p id="dock-hint" role="status" className="mt-1.5 px-1 text-[11.5px] leading-snug text-status-waiting-fg">{hint}</p>
          )}
          {running && run.channel === 'telegram' && (
            <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">On Telegram, reply to a question's message to answer it; any other message there tells the team. The first answer counts.</p>
          )}
        </div>
      </section>
    </aside>
  )
}
