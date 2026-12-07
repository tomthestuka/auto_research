// Row F, added after the code (review finding 2; the sidebar entry since F2): the open run's entry keeps the run's
// question when the stream sends contract C's `run` update, which holds only its state and cost.
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'

test('a {state, cost_usd} run update changes the state and cost, the question stays', async () => {
  renderAt('/runs/r-live')
  await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
  const nav = await screen.findByRole('navigation', { name: 'Runs' })
  const entry = await within(nav).findByRole('link', { name: new RegExp(f.runById('r-live').question!) })
  openConnections('r-live')[0].send('run', 5, { state: 'stopped', cost_usd: 2 })
  await waitFor(() => expect(within(entry).getByRole('img', { name: 'stopped' })).toBeInTheDocument())
  expect(entry).toHaveTextContent('$2.00')
  expect(entry).toHaveTextContent(f.runById('r-live').question!)
})
