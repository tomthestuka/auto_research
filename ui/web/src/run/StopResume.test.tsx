// Row S2 of ui_launch_nav, beyond the coordinator's tests: what the stream's stop and a thread's older divider do.
import { act, screen, waitFor, within } from '@testing-library/react'
import { openRun } from '@/test/openRun'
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
