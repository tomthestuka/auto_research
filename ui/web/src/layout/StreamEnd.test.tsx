// Row F2, added after the code (review ui_web_F2 findings 1 and 2): the terminal `end` event's own state is what
// the entry shows, and a stream that ended opens again through reopenRunStream (after a resume).
import { act, screen, waitFor, within } from '@testing-library/react'
import { reopenRunStream } from '@/api/stream'
import { renderAt } from '@/test/render'
import { connections, openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'

const entry = async (id: string) =>
  within(await screen.findByRole('navigation', { name: 'Runs' })).findByRole('link', { name: new RegExp(f.runById(id).question!) })

test("the entry shows the end event's state and cost, not an earlier one", async () => {
  renderAt('/runs/r-live')
  await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
  const conn = openConnections('r-live')[0]
  conn.send('run', 1, { state: 'running', cost_usd: 1 })
  conn.send('end', 2, { state: 'stopped', cost_usd: 5 })
  conn.close()
  const link = await entry('r-live')
  await waitFor(() => expect(within(link).getByRole('img', { name: 'stopped' })).toBeInTheDocument())
  expect(link).toHaveTextContent('$5.00')
})

test('a stream that ended opens again on reopenRunStream, from a fresh snapshot', async () => {
  renderAt('/runs/r-stopped')
  await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
  const conn = openConnections('r-stopped')[0]
  conn.send('end', 2, { state: 'stopped', cost_usd: 3.5 })
  conn.close()
  await new Promise((r) => setTimeout(r, 100))
  expect(connections).toHaveLength(1)
  act(() => reopenRunStream('r-stopped'))
  await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
  expect(connections).toHaveLength(2)
  expect(openConnections('r-stopped')[0].lastEventId).toBeNull()
  openConnections('r-stopped')[0].send('run', 3, { state: 'running', cost_usd: 3.6 })
  await waitFor(async () => expect(within(await entry('r-stopped')).getByRole('img', { name: 'running' })).toBeInTheDocument())
})
