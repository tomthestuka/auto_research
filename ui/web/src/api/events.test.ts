// Row F: the event stream (F2, F4).
import { waitFor } from '@testing-library/react'
import { xtest } from '@/test/xfail'
import { connections, openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'
import { connectRunEvents, type Connection, type RunEvent } from './events'

describe('row F — event stream', () => {
  xtest('F3 named events reach the handler with their seq', async () => {
    const events: RunEvent[] = []
    const close = connectRunEvents('r-live', { onEvent: (e) => events.push(e), onConnection: () => {} })
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const conn = openConnections('r-live')[0]
    conn.send('run', 1, f.runs[0])
    conn.send('unit', 2, f.units[0])
    conn.send('conversation', 3, f.conversation[0])
    conn.send('activity', 4, { instance: 'a1' })
    await waitFor(() => expect(events).toHaveLength(4))
    expect(events.map((e) => [e.type, e.seq])).toEqual([['run', 1], ['unit', 2], ['conversation', 3], ['activity', 4]])
    expect(events[1].data).toEqual(f.units[0])
    close()
  })

  xtest('F4 a dropped stream reports reconnecting, then resumes after the last seq', async () => {
    const states: Connection[] = []
    const close = connectRunEvents('r-live', { onEvent: () => {}, onConnection: (c) => states.push(c) })
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    expect(openConnections('r-live')[0].lastEventId).toBeNull()
    openConnections('r-live')[0].send('unit', 7, f.units[0])
    await waitFor(() => expect(states).toContain('live'))
    openConnections('r-live')[0].drop()
    await waitFor(() => expect(states).toContain('reconnecting'))
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    expect(openConnections('r-live')[0].lastEventId).toBe('7')
    await waitFor(() => expect(states.at(-1)).toBe('live'))
    close()
  })

  xtest('F2 close ends the connection and reports closed', async () => {
    const states: Connection[] = []
    const close = connectRunEvents('r-live', { onEvent: () => {}, onConnection: (c) => states.push(c) })
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    close()
    await waitFor(() => expect(connections[0].closed).toBe(true))
    expect(states.at(-1)).toBe('closed')
  })
})
