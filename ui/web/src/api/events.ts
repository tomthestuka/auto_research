// The run's event stream (row F): native EventSource; its own reconnect sends Last-Event-ID.
import type { ActivityUpdate, ConversationEntry, RunSummary, UnitView } from '@/types/api'

export type Connection = 'connecting' | 'live' | 'reconnecting' | 'closed'

export type RunEvent =
  | { type: 'run'; seq: number; data: RunSummary }
  | { type: 'unit'; seq: number; data: UnitView }
  | { type: 'conversation'; seq: number; data: ConversationEntry }
  | { type: 'activity'; seq: number; data: ActivityUpdate }

export interface StreamHandlers {
  onEvent(event: RunEvent): void
  onConnection(connection: Connection): void
}

export function eventsUrl(runId: string): string {
  throw new Error('not implemented (row F)')
}

/** Opens the stream; returns `close`. Every named event (`run`, `unit`, `conversation`, `activity`) is parsed and
 *  handed on with its `seq` (the SSE id). */
export function connectRunEvents(runId: string, handlers: StreamHandlers): () => void {
  throw new Error('not implemented (row F)')
}
