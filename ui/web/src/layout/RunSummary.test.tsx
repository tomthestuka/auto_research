// Row F, added after the code (review finding 2): the top bar keeps the run's question when the stream sends
// contract C's `run` update, which holds only its state and cost.
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'

test('a {state, cost_usd} run update changes the state and cost, the question stays', async () => {
  renderAt('/runs/r-live')
  await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
  const top = screen.getByRole('banner')
  await waitFor(() => expect(top).toHaveTextContent(f.runs[0].question))
  openConnections('r-live')[0].send('run', 5, { state: 'stopped', cost_usd: 2 })
  await waitFor(() => expect(within(top).getByRole('img', { name: 'stopped' })).toBeInTheDocument())
  expect(top).toHaveTextContent('$2.00')
  expect(top).toHaveTextContent(f.runs[0].question)
})
