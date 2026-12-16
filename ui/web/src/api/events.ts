// The run's event stream (row F): native EventSource; its own reconnect sends Last-Event-ID.
import type {
  Activity, ConversationEntry, LaunchUpdate, LinkUpdate, RunUpdate, StopUpdate, StreamError, UnitUpdate,
} from '@/types/api'
import { apiUrl } from './client'

/** `ended`: the server sent the run's terminal `end` event (a finished run); `failed`: its terminal
 *  `error {reason}`; either way the stream is over for good. */
export type Connection = 'connecting' | 'live' | 'reconnecting' | 'ended' | 'failed' | 'closed'

export type RunEvent =
  | { type: 'run'; seq: number; data: RunUpdate }
  | { type: 'end'; seq: number; data: RunUpdate }
  | { type: 'launch'; seq: number; data: LaunchUpdate }
  | { type: 'unit'; seq: number; data: UnitUpdate }
  | { type: 'link'; seq: number; data: LinkUpdate }
  | { type: 'stop'; seq: number; data: StopUpdate }
  | { type: 'conversation'; seq: number; data: ConversationEntry }
  | { type: 'activity'; seq: number; data: Activity }
  | { type: 'error'; seq: number; data: StreamError }

export interface StreamHandlers {
  onEvent(event: RunEvent): void
  onConnection(connection: Connection): void
}

const EVENT_TYPES = ['run', 'launch', 'unit', 'link', 'stop', 'conversation', 'activity', 'end', 'error'] as const
/** The terminal events: the stream is over after either. */
const TERMINAL: Record<string, Connection> = { end: 'ended', error: 'failed' }

export function eventsUrl(runId: string): string {
  return apiUrl(`/api/runs/${encodeURIComponent(runId)}/events`)
}

/** Opens the stream; returns `close`. Every named event (`run`, `launch`, `unit`, `link`, `stop`, `conversation`, `activity`, `end`) is
 *  parsed and handed on with its `seq` (the SSE id). A dropped connection reports `reconnecting` while the browser
 *  retries (resuming after the last id it saw); one the browser gave up on (a non-200 answer) reports `closed`.
 *  A finished run's stream ends with `end` (its final `{state, cost_usd}`, S2): handed on, then the EventSource
 *  is closed for good (the server closes after it, which would otherwise start a reconnect) and `ended` reported.
 *  A stream the server cannot serve ends with `error {reason}` (S2): handed on, closed for good, `failed`. The
 *  server's `error` event shares its name with EventSource's own connection error; only a message event (one
 *  carrying data) is the server's. */
export function connectRunEvents(runId: string, handlers: StreamHandlers): () => void {
  const source = new EventSource(eventsUrl(runId))
  let closed = false
  const report = (connection: Connection) => {
    if (!closed) handlers.onConnection(connection)
  }
  report('connecting')
  source.onopen = () => report('live')
  source.onerror = (event) => {
    if (event instanceof MessageEvent) return // the server's named `error` event, read below
    if (source.readyState === EventSource.CLOSED) {
      report('closed')
      closed = true
    } else {
      report('reconnecting')
    }
  }
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (message: Event) => {
      if (closed || !(message instanceof MessageEvent)) return
      let data: unknown
      try {
        data = JSON.parse(message.data)
      } catch (error) {
        console.error(`run ${runId}: a "${type}" event that is not JSON`, message.data, error)
        return
      }
      handlers.onEvent({ type, seq: Number(message.lastEventId), data } as RunEvent)
      const terminal = TERMINAL[type]
      if (terminal) {
        source.close()
        report(terminal)
        closed = true
      }
    })
  }
  return () => {
    if (closed) return
    source.close()
    handlers.onConnection('closed')
    closed = true
  }
}
