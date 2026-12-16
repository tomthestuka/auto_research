// Row E3b D2: the duplicate dialog says when that run started ("Started 5 minutes ago"), from its RunListItem.
import { screen, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { renderAt } from '@/test/render'
import { server } from '@/test/server'
import * as f from '@/test/fixtures'

const NOW = Date.parse('2026-12-07T12:00:00Z')

beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(NOW) })
afterEach(() => { vi.useRealTimers() })

async function dialogFor(started: string | null | undefined) {
  const run = { ...f.runs[2], id: 'r-dup', state: 'finished', started }
  server.use(
    http.get('*/api/runs', () => HttpResponse.json([run])),
    http.get('*/api/runs/r-dup', () => HttpResponse.json(run)),
    http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'finished', run_id: 'r-dup', run_state: 'finished' }, { status: 409 })),
  )
  const { user } = renderAt('/new')
  await user.type(await screen.findByRole('textbox', { name: 'Question' }), 'Is the line broadened?')
  await user.click(screen.getByRole('button', { name: 'Launch' }))
  return screen.findByRole('alertdialog')
}

describe('row E3b — duplicate dialog start time', () => {
  test('D2 a run started 5 minutes ago reads "Started 5 minutes ago" (row E3b)', async () => {
    const dialog = await dialogFor(new Date(NOW - 5 * 60_000 - 2_000).toISOString())
    expect(await within(dialog).findByText('Started 5 minutes ago')).toBeInTheDocument()
  })
  test('D2 a run with no start time shows no line (row E3b)', async () => {
    const dialog = await dialogFor(null)
    await within(dialog).findByText('Fit the spectrum of Cyg X-1')
    expect(within(dialog).queryByText(/^Started/)).not.toBeInTheDocument()
  })
})
