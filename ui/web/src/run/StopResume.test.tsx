// Row S2 of ui_launch_nav, beyond the coordinator's tests: what the stream's stop and a thread's older divider do.
import { act, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { openRun } from '@/test/openRun'
import { server } from '@/test/server'
import { openConnections } from '@/test/stream'

const step = (kind: string, at: string, extra = {}) => ({ kind, at, text: null, unit: null, source: null, ...extra })
const divider = (seq: number) => ({ seq, kind: 'run', sender: 'run', at: '2026-12-07T11:00:00Z', text: [],
  query_id: null, open: null, source: null, version: null, run: 'resumed' })

describe('row S2 — the stream\'s stop and a resume', () => {
  test('S2 a stop the stream holds reads Stopping… on the button, in this tab or another; a resume clears it', async () => {
    const { conn } = await openRun('/runs/r-live')
    conn.send('stop', 400, { state: 'requested', steps: [step('requested', '2026-12-07T10:40:00Z', { source: 'telegram' })] })
    expect(await screen.findByRole('button', { name: 'Stopping…' })).toBeDisabled()
    expect(within(await screen.findByRole('region', { name: 'Stopping' })).getAllByRole('listitem')).toHaveLength(1)
    conn.send('stop', 401, { state: 'cleared', steps: [] })
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Stopping' })).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Stop' })).toBeEnabled()
  })

  test('S2 a "resumed" divider from before the resume does not end Resuming…', async () => {
    const { user, conn } = await openRun('/runs/r-stopped')
    conn.send('conversation', 5, divider(5))
    await user.click(screen.getByRole('button', { name: 'Resume' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    expect(await screen.findByText('Resuming…')).toBeInTheDocument()
    const again = openConnections('r-stopped').at(-1) ?? conn
    await act(async () => again.send('conversation', 5, divider(5))) // the new stream's snapshot holds the old divider
    expect(screen.getByText('Resuming…')).toBeInTheDocument()
    again.send('conversation', 500, divider(500))
    await waitFor(() => expect(screen.queryByText('Resuming…')).not.toBeInTheDocument())
  })
})

const notice = (seq: number, text: string, run: string | null = null) => ({ seq, kind: 'notice', sender: 'run', at: '2026-12-07T11:00:00Z',
  text: [{ type: 'plain', text }], query_id: null, open: null, source: null, version: null, run })

async function resumeSent(runId = 'r-stopped') {
  const opened = await openRun(`/runs/${runId}`)
  await opened.user.click(screen.getByRole('button', { name: 'Resume' }))
  await opened.user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
  expect(await screen.findByText('Resuming…')).toBeInTheDocument()
  return { ...opened, again: openConnections(runId).at(-1) ?? opened.conn }
}

describe('a resume the run refuses after its 202', () => {
  test('the wait ends when the stream says the run is not running after the resume was sent', async () => {
    const { again } = await resumeSent()
    await act(async () => again.send('run', 1, { state: 'stopped', cost_usd: 3.5 })) // the snapshot of the old end
    expect(screen.getByText('Resuming…')).toBeInTheDocument()
    again.send('run', 900, { state: 'stopped', cost_usd: 3.5 }) // a refusal or a dead process after the resume
    await waitFor(() => expect(screen.queryByText('Resuming…')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Resume' })).toBeEnabled()
  })

  test('the wait ends on the notice the server marks refused, shown in the run\'s words', async () => {
    const { again } = await resumeSent()
    again.send('conversation', 901, notice(901, 'Resume refused: the ledger is locked by another process', 'refused'))
    await waitFor(() => expect(screen.queryByText('Resuming…')).not.toBeInTheDocument())
    expect(await screen.findAllByText(/Resume refused: the ledger is locked/)).not.toHaveLength(0)
  })

  test('the mark ends the wait whatever the words, and the words alone do not', async () => {
    const { again } = await resumeSent()
    await act(async () => again.send('conversation', 901, notice(901, 'Resume refused: said by a notice with no mark')))
    expect(screen.getByText('Resuming…')).toBeInTheDocument()
    again.send('conversation', 902, notice(902, 'The ledger is locked by another process', 'refused'))
    await waitFor(() => expect(screen.queryByText('Resuming…')).not.toBeInTheDocument())
  })

  test('a run that is running again keeps the wait until its "resumed" divider', async () => {
    const { again } = await resumeSent()
    again.send('run', 900, { state: 'running', cost_usd: 3.5 })
    await act(async () => again.send('conversation', 901, notice(901, 'Something else the run said')))
    expect(screen.getByText('Resuming…')).toBeInTheDocument()
  })
})

describe('a stop that ended the run or that the run took', () => {
  const stepsOf = (...kinds: string[]) => kinds.map((kind, i) => step(kind, `2026-12-07T10:40:0${i}Z`))

  test('once the run has ended the button and the card stop saying Stopping', async () => {
    const { conn } = await openRun('/runs/r-live')
    conn.send('stop', 400, { state: 'stopping', steps: stepsOf('requested', 'accepted') })
    expect(await screen.findByRole('button', { name: 'Stopping…' })).toBeDisabled()
    conn.send('run', 401, { state: 'died', cost_usd: 1 })
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Stopping…' })).not.toBeInTheDocument())
    const card = screen.getByRole('region', { name: 'Stopping' })
    expect(card).not.toHaveTextContent(/Stopping/)
    expect(card).toHaveTextContent(/The run ended/)
  })

  test('the stream\'s stop hides the route\'s failure text and Retry stop', async () => {
    server.use(http.post('*/api/runs/r-live/stop', () => HttpResponse.json({ ok: false, text: 'run r-live did not answer /stop' }, { status: 504 })))
    const { user, conn } = await openRun('/runs/r-live')
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    await user.click(await screen.findByRole('button', { name: 'Stop run' }))
    expect(await screen.findByRole('button', { name: 'Retry stop' })).toBeInTheDocument()
    conn.send('stop', 400, { state: 'requested', steps: stepsOf('requested') })
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry stop' })).not.toBeInTheDocument())
    expect(screen.queryByRole('status', { name: 'Stop' })).not.toBeInTheDocument()
  })

  test('the reply to a stop is dropped when the stream\'s stop clears, and stays dropped', async () => {
    const { user, conn } = await openRun('/runs/r-live')
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    await user.click(await screen.findByRole('button', { name: 'Stop run' }))
    expect(await screen.findByRole('status', { name: 'Stop' })).toHaveTextContent('stop acknowledged')
    conn.send('stop', 400, { state: 'requested', steps: stepsOf('requested') })
    await waitFor(() => expect(screen.queryByRole('status', { name: 'Stop' })).not.toBeInTheDocument())
    conn.send('stop', 401, { state: 'cleared', steps: [] })
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Stopping' })).not.toBeInTheDocument())
    expect(screen.queryByRole('status', { name: 'Stop' })).not.toBeInTheDocument()
  })

  test('a failed stop reply is dropped when the thread shows the run resumed', async () => {
    server.use(http.post('*/api/runs/r-live/stop', () => HttpResponse.json({ ok: false, text: 'run r-live did not answer /stop' }, { status: 504 })))
    const { user, conn } = await openRun('/runs/r-live')
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    await user.click(await screen.findByRole('button', { name: 'Stop run' }))
    expect(await screen.findByRole('button', { name: 'Retry stop' })).toBeInTheDocument()
    conn.send('conversation', 900, divider(900))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry stop' })).not.toBeInTheDocument())
  })
})

describe('the Stopping card', () => {
  const steps = ['requested', 'accepted', 'unit_ended'].map((kind, i) => step(kind, `2026-12-07T10:40:0${i}Z`, { unit: 'a1' }))

  test('its list scrolls inside a card of bounded height', async () => {
    const { conn } = await openRun('/runs/r-live')
    conn.send('stop', 400, { state: 'stopping', steps })
    const card = await screen.findByRole('region', { name: 'Stopping' })
    expect(card.className).toMatch(/max-h-/)
    expect(within(card).getByRole('list').className).toMatch(/overflow-y-auto/)
  })

  test('a stop the run met with another end reads "The run ended", its steps behind the disclosure', async () => {
    const { user, conn } = await openRun('/runs/r-live')
    conn.send('run', 399, { state: 'failed', cost_usd: 1 })
    conn.send('stop', 400, { state: 'ended', steps: [...steps, step('ended', '2026-12-07T10:40:09Z', { text: 'the model API went away' })] })
    const card = await screen.findByRole('region', { name: 'Stopping' })
    expect(card).toHaveTextContent(/The run ended at/)
    expect(within(card).queryByRole('listitem')).not.toBeInTheDocument()
    await user.click(within(card).getByRole('button', { name: 'Show steps' }))
    expect(card).toHaveTextContent('The run ended: the model API went away')
  })

  test('once stopped it collapses to "Stopped at" with a disclosure for the steps', async () => {
    const { user, conn } = await openRun('/runs/r-live')
    conn.send('stop', 400, { state: 'stopped', steps: [...steps, step('ended', '2026-12-07T10:40:09Z')] })
    const card = await screen.findByRole('region', { name: 'Stopping' })
    expect(card).toHaveTextContent(/Stopped at/)
    expect(within(card).queryByRole('listitem')).not.toBeInTheDocument()
    await user.click(within(card).getByRole('button', { name: /steps/i }))
    expect(within(card).getAllByRole('listitem')).toHaveLength(4)
  })
})
