// The human edge (row R, after ui/mockup's conversation-panel.tsx): the root's questions and reports, the
// human's replies (with the front-end each came by) and notices, in the ledger's order, and one message box.
// Plain text answers the latest question or report the server marks open, by its query id; "/" offers the
// commands /status, /steer and /stop. Which entry is open is the server's flag; the browser only picks the latest.
import { Activity, ArrowUp, CircleCheck, ExternalLink, MessageCircleQuestion, MessagesSquare, OctagonX, Scale, Send } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { answer, reportUrl, status, steer } from '@/api/client'
import { Segments } from '@/common/Segments'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { cn } from '@/lib/utils'
import type { ConversationEntry, RunSummary, TalkReply } from '@/types/api'
import { clock, showError, showReply } from './notify'

const SOURCE: Record<string, string> = { ui: 'via this page', telegram: 'via Telegram', cli: 'via the terminal' }

/** The launch ping's asker (`hitl.router.PREFLIGHT`): its question proves the run's remote channel, so it is
 *  answered there only; the page shows it read-only and never answers it (row LV6b-P, the user's ruling). */
export const LAUNCH_PING = 'preflight'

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

function Entry({ runId, e }: { runId: string; e: ConversationEntry }) {
  switch (e.kind) {
    case 'notice':
      return (
        <div className="mx-auto flex max-w-[92%] items-start justify-center gap-1.5 text-center text-[11.5px] leading-snug text-muted-foreground">
          <Segments segments={e.text} className="text-[11.5px] leading-snug" />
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
            <div className={cn('rounded-2xl rounded-tl-md border bg-card px-3.5 py-2.5', e.open && 'border-status-waiting/60 shadow-[0_0_0_3px_var(--status-waiting-bg)]')}>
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
                {e.version != null && (
                  <a
                    href={reportUrl(runId, e.version)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="ml-auto inline-flex items-center gap-1 text-[12px] text-muted-foreground hover:text-foreground"
                  >
                    Open <ExternalLink aria-hidden="true" className="size-3" />
                  </a>
                )}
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
}

const COMMANDS = [
  { cmd: '/status', text: 'Ask how the run stands (answered at once)', fill: '/status ' },
  { cmd: '/steer', text: '/steer <agent> <text>: direct one agent', fill: '/steer ' },
  { cmd: '/stop', text: 'Stop the run, leaf to root (asks first)', fill: '/stop' },
] as const

/** The latest question or report the server marks open (`open` true, with a query id), the launch ping excepted
 *  (answered on the run's channel only). */
export function openQuery(entries: ConversationEntry[]): ConversationEntry | undefined {
  let found: ConversationEntry | undefined
  for (const e of entries) {
    if ((e.kind === 'question' || e.kind === 'report') && e.open === true && e.query_id && e.sender !== LAUNCH_PING
        && (!found || e.seq > found.seq)) found = e
  }
  return found
}

export function ConversationPanel({ run, entries, onStop }: { run: RunSummary; entries: ConversationEntry[]; onStop(): void }) {
  const running = run.state === 'running'
  const open = openQuery(entries)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const box = useRef<HTMLTextAreaElement>(null)
  const end = useRef<HTMLDivElement>(null)
  // a block body: Chromium's scrollIntoView answers a Promise, which an arrow would hand React as a cleanup
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [entries.length])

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

  const askStatus = (question: string, sent?: string) => sending(() => status(run.id, { question }), sent)

  const send = () => {
    const t = text.trim()
    if (!t || !running || busy) return
    const word = /^\/([A-Za-z]+)(?=\s|$)/.exec(t)?.[1]
    if (word !== undefined) {
      if (word === 'status') return void askStatus(t.slice('/status'.length).trim(), text)
      if (word === 'stop') {
        if (t !== '/stop') return void toast.error('Usage: /stop')
        setText('')
        return onStop()
      }
      if (word === 'steer') {
        const m = /^\/steer\s+(\S+)\s+([\s\S]*\S)$/.exec(t)
        if (!m) return void toast.error('Usage: /steer <agent> <text>')
        const [, to, words] = m
        return void sending(() => steer(run.id, { to, text: words }), text)
      }
      return void toast.error(`Unknown command /${word}`, { description: 'The commands are /status, /steer and /stop.' })
    }
    if (!open?.query_id) {
      return void toast('No open question', { description: 'Nothing is waiting for your answer. Use /steer <agent> <text> to direct a unit.' })
    }
    const queryId = open.query_id
    void sending(() => answer(run.id, { query_id: queryId, text: t }), text)
  }

  const placeholder = !running
    ? run.state === 'finished'
      ? 'This run has finished; its conversation is read-only. Start a new run to ask more.'
      : 'The run is not running. Resume it to answer, steer or ask its status.'
    : open
      ? `Answer ${open.sender ?? 'the question'}…`
      : 'Type / for commands'
  const suggestions = running && text.startsWith('/') && !/\s/.test(text) ? COMMANDS.filter((c) => c.cmd.startsWith(text)) : []

  return (
    <section aria-label="Conversation" className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-4">
        {entries.length === 0 && (
          // the scroller spaces its children by 1.25rem, the end marker included: the empty state leaves room for it
          <div className="grid h-[calc(100%-1.25rem)] place-items-center">
            <div className="max-w-72 text-center">
              <MessagesSquare aria-hidden="true" className="mx-auto size-5 text-muted-foreground" />
              <p className="mt-3 text-sm font-medium">No messages yet</p>
              <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">The root's questions and reports appear here, and you answer here.</p>
            </div>
          </div>
        )}
        {entries.map((e) => <Entry key={e.seq} runId={run.id} e={e} />)}
        <div ref={end} />
      </div>
      <div className={cn('relative border-t p-3', running ? 'bg-background' : 'bg-muted/30')}>
        {suggestions.length > 0 && (
          <div className="absolute right-3 bottom-full left-3 mb-1 overflow-hidden rounded-lg border bg-popover shadow-md">
            {suggestions.map((c) => (
              <button
                key={c.cmd}
                type="button"
                className="flex w-full items-center gap-3 px-3 py-2 text-left hover:bg-muted"
                onClick={() => {
                  setText(c.fill)
                  box.current?.focus()
                }}
              >
                <span className="w-14 font-mono text-[12px] font-medium">{c.cmd}</span>
                <span className="text-[12px] text-muted-foreground">{c.text}</span>
              </button>
            ))}
          </div>
        )}
        <div className={cn(
          'rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40',
          open && running && 'border-status-waiting/60',
          // not running: the read-only text as a quiet strip, its disabled controls faint
          !running && 'border-transparent bg-transparent shadow-none [&_button:disabled]:opacity-35 [&_textarea]:min-h-0 [&_textarea]:px-1 [&_textarea]:py-0.5 [&_textarea]:text-[12.5px] [&_textarea:disabled]:cursor-default [&_textarea:disabled]:opacity-100',
        )}>
          <Textarea
            ref={box}
            aria-label="Message"
            value={text}
            disabled={!running}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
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
            <Button variant="ghost" size="xs" className="text-muted-foreground" disabled={!running || busy} onClick={() => void askStatus('')}>
              <Activity /> Status
            </Button>
            <Button variant="ghost" size="xs" className="text-muted-foreground hover:text-destructive" disabled={!running} onClick={onStop}>
              <OctagonX /> Stop
            </Button>
            <span className="ml-auto pr-1 text-[11px] text-muted-foreground">{running && open ? `Enter answers ${open.sender ?? 'the open question'}` : ''}</span>
            <Button size="icon-sm" className="rounded-lg" disabled={!running || busy || !text.trim()} onClick={send} aria-label="Send">
              <ArrowUp />
            </Button>
          </div>
        </div>
        {running && run.channel === 'telegram' && (
          <p className="mt-1.5 px-1 text-[11px] text-muted-foreground">Telegram is live too: the first answer wins; an answer here is echoed there.</p>
        )}
      </div>
    </section>
  )
}
