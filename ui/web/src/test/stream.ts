// A controllable event stream for tests: every connection the app opens is recorded with its Last-Event-ID.
import { sse } from 'msw'

export interface StreamConnection {
  runId: string
  lastEventId: string | null
  closed: boolean
  send(type: 'run' | 'launch' | 'unit' | 'link' | 'stop' | 'conversation' | 'activity' | 'end' | 'error', seq: number, data: unknown): void
  /** Ends the stream as the server does after a finished run's terminal `end` event. */
  close(): void
  /** Drops the connection with an error, as a server restart would; the EventSource then reconnects. */
  drop(): void
}

export const connections: StreamConnection[] = []

export function openConnections(runId?: string): StreamConnection[] {
  return connections.filter((c) => !c.closed && (runId === undefined || c.runId === runId))
}

export const streamHandler = sse('*/api/runs/:runId/events', ({ client, request, params }) => {
  const conn: StreamConnection = {
    runId: String(params.runId),
    lastEventId: request.headers.get('last-event-id'),
    closed: false,
    send: (type, seq, data) => client.send({ event: type, id: String(seq), data: JSON.stringify(data) } as never),
    close: () => {
      conn.closed = true
      client.close()
    },
    drop: () => {
      conn.closed = true
      client.error()
    },
  }
  request.signal.addEventListener('abort', () => {
    conn.closed = true
  })
  connections.push(conn)
  client.send({ retry: 10 } as never)
})

export function resetStreams(): void {
  connections.length = 0
}
