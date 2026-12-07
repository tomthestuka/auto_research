// Row F: the shell — runs list, one stream per open run, connection state, sign-in, errors (F1–F4, F6).
import { act, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { xtest } from '@/test/xfail'
import { renderAt } from '@/test/render'
import { server } from '@/test/server'
import { connections, openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'
import { queryKeys } from '@/api/queries'
import { RUNS_REFETCH_MS } from '@/api/client'
import { useRunView } from '@/store/runView'

const runsNav = () => screen.findByRole('navigation', { name: 'Runs' })

describe('row F — shell', () => {
  test('F1 runs listed in the server order with their state; "New run" first', async () => {
    renderAt('/new')
    const nav = await runsNav()
    const links = await within(nav).findAllByRole('link')
    expect(links.map((l) => l.textContent?.trim())).toEqual([
      expect.stringContaining('New run'),
      expect.stringContaining(f.runs[0].question!),
      expect.stringContaining(f.runs[1].question!),
      expect.stringContaining(f.runs[2].question!),
    ])
    expect(within(links[1]).getByRole('img', { name: 'running' })).toBeInTheDocument()
    expect(within(links[2]).getByRole('img', { name: 'stopped' })).toBeInTheDocument()
    expect(links[1]).toHaveAttribute('href', '/runs/r-live')
  })

  test('F1 no runs: "No runs yet"', async () => {
    server.use(http.get('*/api/runs', () => HttpResponse.json([])))
    renderAt('/new')
    expect(await within(await runsNav()).findByText('No runs yet')).toBeInTheDocument()
  })

  test('F1 the open run is marked current', async () => {
    renderAt('/runs/r-done')
    const link = await within(await runsNav()).findByRole('link', { name: new RegExp(f.runs[2].question!) })
    expect(link).toHaveAttribute('aria-current', 'page')
  })

  test('F1 the runs list refetches on its interval', async () => {
    expect(RUNS_REFETCH_MS).toBe(10_000)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { client } = renderAt('/new')
      await within(await runsNav()).findAllByRole('link')
      const before = client.getQueryState(queryKeys.runs)?.dataUpdateCount ?? 0
      await act(async () => { await vi.advanceTimersByTimeAsync(RUNS_REFETCH_MS + 100) })
      await waitFor(() => expect(client.getQueryState(queryKeys.runs)?.dataUpdateCount).toBeGreaterThan(before))
    } finally {
      vi.useRealTimers()
    }
  })

  test('F2 opening a run opens one stream; switching runs closes the old one', async () => {
    const { user } = renderAt('/runs/r-live')
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const nav = await runsNav()
    await user.click(within(nav).getByRole('link', { name: new RegExp(f.runs[2].question!) }))
    await waitFor(() => expect(openConnections('r-done')).toHaveLength(1))
    await waitFor(() => expect(openConnections()).toHaveLength(1))
    await user.click(within(nav).getByRole('link', { name: /New run/ }))
    await waitFor(() => expect(openConnections()).toHaveLength(0))
    expect(connections).toHaveLength(2)
  })

  test('F3 stream events reach the store; the open run\'s sidebar entry shows its live state and cost', async () => {
    renderAt('/runs/r-live')
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const conn = openConnections('r-live')[0]
    conn.send('run', 1, { state: 'running', cost_usd: 2.5 })
    conn.send('unit', 2, f.unitById('a1'))
    await waitFor(() => expect(useRunView.getState().runs['r-live']?.units.a1).toEqual(f.unitById('a1')))
    const entry = within(await runsNav()).getByRole('link', { name: new RegExp(f.runById('r-live').question!) })
    await waitFor(() => expect(entry).toHaveTextContent('$2.50'))
    expect(within(entry).getByRole('img', { name: 'running' })).toBeInTheDocument()
    expect(entry).toHaveTextContent(/listening/i)
  })

  test('F3 activity invalidates only that unit\'s session', async () => {
    const { client } = renderAt('/runs/r-live')
    client.setQueryData(queryKeys.session('r-live', 'a1'), f.session)
    client.setQueryData(queryKeys.session('r-live', 'a2'), { ...f.session, instance: 'a2' })
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    openConnections('r-live')[0].send('activity', 5, { instance: 'a1' })
    await waitFor(() => expect(client.getQueryState(queryKeys.session('r-live', 'a1'))?.isInvalidated).toBe(true))
    expect(client.getQueryState(queryKeys.session('r-live', 'a2'))?.isInvalidated).toBe(false)
  })

  test('F4 a dropped stream shows "Reconnecting…" until it is back, with no duplicate entries', async () => {
    renderAt('/runs/r-live')
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    openConnections('r-live')[0].send('conversation', 3, f.conversation[0])
    await waitFor(() => expect(useRunView.getState().runs['r-live']?.conversation).toHaveLength(1))
    openConnections('r-live')[0].drop()
    expect(await screen.findByText('Reconnecting…')).toBeInTheDocument()
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const again = openConnections('r-live')[0]
    expect(again.lastEventId).toBe('3')
    again.send('conversation', 3, f.conversation[0])
    again.send('conversation', 9, f.conversation[1])
    await waitFor(() => expect(useRunView.getState().runs['r-live']?.conversation.map((e) => e.seq)).toEqual([3, 9]))
    await waitFor(() => expect(screen.queryByText('Reconnecting…')).not.toBeInTheDocument())
  })

  test('F4 a 401 shows the sign-in page', async () => {
    server.use(http.get('*/api/runs', () => HttpResponse.json({ detail: 'sign in' }, { status: 401 })))
    renderAt('/new')
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
    expect(screen.getByText(/link the UI server printed/)).toBeInTheDocument()
  })

  test('F6 a failed runs list shows the server message', async () => {
    server.use(http.get('*/api/runs', () => HttpResponse.json({ detail: 'ledger unreadable' }, { status: 500 })))
    renderAt('/new')
    expect(await within(await runsNav()).findByRole('alert')).toHaveTextContent('ledger unreadable')
  })

  test('F1 "/" opens the new-run page', async () => {
    renderAt('/')
    await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('/new'))
  })
})

describe('row F2 — notices', () => {
  test('F2 the app shows notices (sonner) wherever a view raises one', async () => {
    const { toast } = await import('sonner')
    renderAt('/new')
    await runsNav()
    act(() => { toast('steer delivered') })
    expect(await screen.findByText('steer delivered')).toBeInTheDocument()
  })
})

describe('row F2 — the mockup\'s shell', () => {
  test('F2 no top bar: the page owns its header', async () => {
    renderAt('/new')
    await runsNav()
    expect(screen.queryByRole('banner')).not.toBeInTheDocument()
  })

  test('F2 the sidebar switches light and dark', async () => {
    const { user } = renderAt('/new')
    await runsNav()
    await user.click(screen.getByRole('button', { name: 'Dark theme' }))
    expect(document.documentElement).toHaveClass('dark')
    await user.click(screen.getByRole('button', { name: 'Light theme' }))
    expect(document.documentElement).not.toHaveClass('dark')
  })
})

describe('row F2 — a finished run\'s stream', () => {
  test('F2 a terminal `end` event closes the stream for good; the entry shows the end state', async () => {
    renderAt('/runs/r-done')
    await waitFor(() => expect(openConnections('r-done')).toHaveLength(1))
    const conn = openConnections('r-done')[0]
    conn.send('run', 1, { state: 'finished', cost_usd: 12 })
    conn.send('end', 2, { state: 'finished', cost_usd: 12 })
    conn.close()
    const entry = within(await runsNav()).getByRole('link', { name: new RegExp(f.runById('r-done').question!) })
    await waitFor(() => expect(within(entry).getByRole('img', { name: 'finished' })).toBeInTheDocument())
    await new Promise((r) => setTimeout(r, 200))
    expect(connections).toHaveLength(1)
    expect(screen.queryByText(/Reconnecting|Disconnected/)).not.toBeInTheDocument()
  })
})

describe('row F2 — a stream the server cannot follow', () => {
  test('F2 a terminal `error {reason}` shows the reason on the run and never reconnects', async () => {
    renderAt('/runs/r-live')
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const conn = openConnections('r-live')[0]
    conn.send('error', 4, { reason: 'the ledger cannot be read' })
    conn.close()
    expect(await screen.findByText('the ledger cannot be read')).toBeInTheDocument()
    await new Promise((r) => setTimeout(r, 200))
    expect(connections).toHaveLength(1)
  })
})

describe('row F3 — a finished stream keeps watching (main\'s ruling, ui_server S2b F1)', () => {
  xtest('F3 after `end`, a runs list that shows the run running again opens one fresh stream', async () => {
    const { client } = renderAt('/runs/r-stopped')
    await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
    const conn = openConnections('r-stopped')[0]
    conn.send('run', 1, { state: 'stopped', cost_usd: 3.5 })
    conn.send('end', 2, { state: 'stopped', cost_usd: 3.5 })
    conn.close()
    await new Promise((r) => setTimeout(r, 100))
    expect(connections).toHaveLength(1)
    const running = { ...f.runById('r-stopped'), state: 'running' as const, resumable: false }
    server.use(
      http.get('*/api/runs', () => HttpResponse.json(f.runs.map((r) => (r.id === 'r-stopped' ? running : r)))),
      http.get('*/api/runs/r-stopped', () => HttpResponse.json(running)),
    )
    await act(async () => { await client.invalidateQueries({ queryKey: queryKeys.runs }) })
    await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
    expect(connections).toHaveLength(2)
    expect(connections[1].lastEventId).toBeNull()
  })
})
