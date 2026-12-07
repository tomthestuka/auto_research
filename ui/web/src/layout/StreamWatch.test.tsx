// Row F3, added after the code: the watch after `end` and Resume's reopenRunStream never open two streams, and a
// "running" the runs list said before the stream ended again cannot reopen it in a loop.
import { act, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { queryKeys } from '@/api/queries'
import { reopenRunStream } from '@/api/stream'
import { renderAt } from '@/test/render'
import { server } from '@/test/server'
import { connections, openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'

const running = { ...f.runById('r-stopped'), state: 'running' as const, resumable: false }
const showRunning = () => server.use(
  http.get('*/api/runs', () => HttpResponse.json(f.runs.map((r) => (r.id === 'r-stopped' ? running : r)))),
  http.get('*/api/runs/r-stopped', () => HttpResponse.json(running)),
)
const settle = () => new Promise((r) => setTimeout(r, 150))

async function ended() {
  const view = renderAt('/runs/r-stopped')
  await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
  const conn = openConnections('r-stopped')[0]
  conn.send('end', 2, { state: 'stopped', cost_usd: 3.5 })
  conn.close()
  await settle()
  expect(connections).toHaveLength(1)
  return view
}

test("Resume's reopen and a list showing the run running open one stream between them", async () => {
  const { client } = await ended()
  showRunning()
  // both in one render: the list's new data and Resume's reopen
  act(() => {
    client.setQueryData(queryKeys.runs, f.runs.map((r) => (r.id === 'r-stopped' ? running : r)))
    reopenRunStream('r-stopped')
  })
  await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
  await settle()
  expect(connections).toHaveLength(2)
})

test('a stream that ends again stays closed until a list fetched after that end shows the run running', async () => {
  const { client } = await ended()
  showRunning()
  await act(async () => { await client.invalidateQueries({ queryKey: queryKeys.runs }) })
  await waitFor(() => expect(connections).toHaveLength(2))
  // the reopened stream ends at once (the run had not started yet); the list held still says running
  const again = openConnections('r-stopped')[0]
  again.send('end', 3, { state: 'stopped', cost_usd: 3.5 })
  again.close()
  await settle()
  expect(connections).toHaveLength(2)
  // the next fetch after that end shows it running: one more stream
  await act(async () => { await client.invalidateQueries({ queryKey: queryKeys.runs }) })
  await waitFor(() => expect(connections).toHaveLength(3))
  await settle()
  expect(connections).toHaveLength(3)
})
