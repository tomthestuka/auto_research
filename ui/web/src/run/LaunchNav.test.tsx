// Module ui_launch_nav (tmp_plan_module_ui_launch_nav.md; the user's reports of 2026-12-16 and main's rulings):
// N1–N4 the way back from an agent's panel at every width (a named back control below xl, the pane and the selected
// node close it, Back closes it, focus returns to the node); M2 the model a unit runs, as the run recorded it; L3 the
// launching view from the run's first moment (no "no run"); K3 a coding link as one node holding its co-lead, its own
// panel; S2 a stop and a resume that say what they are doing; P1 the panels resized by a keyboard-movable handle,
// below xl the agent panel taking the dock's place (report 6: nothing of the dock drawn over it).
import { act, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { conversation, openRun, teamMap, unitNode } from '@/test/openRun'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import { openConnections } from '@/test/stream'
import { useLaunched } from '@/store/launched'
import { usePalette } from '@/store/palette'
import { viewport } from '@/test/viewport'
import * as f from '@/test/fixtures'

const location = () => screen.getByTestId('location').textContent
const panel = (instance: string) => screen.findByRole('region', { name: `Session ${instance}` })

// ── N1: a named way back ─────────────────────────────────────────────────────────────────────────

describe('row N1 — the way back is named at every width', () => {
  test('N1 below xl the panel covers the conversation: its header says "Conversation", with what waits there', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    const back = within(await panel('a1')).getByRole('button', { name: 'Back to conversation, 1 needs you' })
    expect(back).toHaveTextContent('Conversation')
    expect(back).toHaveTextContent('1')
    await user.click(back)
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
    expect(await conversation()).toBeInTheDocument()
  })

  test('N1 from xl the conversation stays beside it: the close button reads "Close"', async () => {
    viewport(1440)
    const { user } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    const close = within(await panel('a1')).getByRole('button', { name: 'Close session' })
    expect(close).toHaveTextContent('Close')
  })

  test('N1 the new-run page: below xl a seat names the request it covers', async () => {
    viewport(1024)
    const { user } = renderAt('/new')
    await user.click(await within(await teamMap()).findByRole('button', { name: /^analyst_lead\b/ }))
    const form = await screen.findByRole('region', { name: 'Seat analyst_lead' })
    await user.click(within(form).getByRole('button', { name: 'Back to request' }))
    expect(await screen.findByRole('region', { name: 'Request' })).toBeInTheDocument()
  })
})

// ── N2: the pointer closes it ───────────────────────────────────────────────────────────────────

describe('row N2 — the pane and the selected node close the panel', () => {
  test('N2 the selected node clicked again closes its panel', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    await user.click(await unitNode('a1'))
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('N2 a click on the empty map closes the panel', async () => {
    const { user, container } = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    const pane = container.querySelector('.react-flow__pane')
    expect(pane).not.toBeNull()
    await user.click(pane as Element)
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('N2 the new-run page: the selected seat clicked again closes its form', async () => {
    const { user } = renderAt('/new')
    const seat = async () => within(await teamMap()).findByRole('button', { name: /^librarian_io\b/ })
    await user.click(await seat())
    await screen.findByRole('region', { name: 'Seat librarian_io' })
    await user.click(await seat())
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Seat librarian_io' })).not.toBeInTheDocument())
  })
})

// ── N3: Back closes it ──────────────────────────────────────────────────────────────────────────

describe('row N3 — the browser\'s Back closes the panel, never walks through agents', () => {
  test('N3 open one agent, then another: one Back returns to the run', async () => {
    const { user, back } = await openRun('/runs/r-live', { before: ['/new'] })
    await user.click(await unitNode('a1'))
    await user.click(await unitNode('analyst_lead'))
    await panel('analyst_lead')
    back()
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('N3 a closed panel leaves no entry: Back after closing leaves the run page', async () => {
    const { user, back } = await openRun('/runs/r-live', { before: ['/new'] })
    await user.click(await unitNode('a1'))
    await panel('a1')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
    back()
    await waitFor(() => expect(location()).toBe('/new'))
  })

  test('N3 a panel opened by its link closes in place; Back then leaves the run page', async () => {
    const { user, back } = await openRun('/runs/r-live?unit=a1', { before: ['/new'] })
    await panel('a1')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
    back()
    await waitFor(() => expect(location()).toBe('/new'))
  })
})

// ── N4: focus returns ───────────────────────────────────────────────────────────────────────────

test('N4 closing the panel returns focus to the node that opened it', async () => {
  viewport(1440)
  const { user } = await openRun('/runs/r-live')
  const node = await unitNode('a1')
  await user.click(node)
  await user.click(within(await panel('a1')).getByRole('button', { name: 'Close session' }))
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument())
  expect(document.activeElement).toBe(await unitNode('a1'))
})

// ── M2: the model a unit runs ───────────────────────────────────────────────────────────────────

describe('row M2 — the panel names the model the run recorded', () => {
  const recorded = { ...f.unitById('a1'), provider: 'anthropic', model_id: 'claude-opus-5', runtime: 'auto_research' }

  test('M2 the header names the member and the model id', async () => {
    const { conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, recorded)
    const p = await panel('a1')
    await waitFor(() => expect(p).toHaveTextContent('analyst/m · claude-opus-5'))
  })

  test('M2 Details lists the provider and model, the member and the runtime; "not recorded" when the run has none', async () => {
    const { user, conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, recorded)
    const p = await panel('a1')
    await user.click(within(p).getByRole('tab', { name: 'Details' }))
    const details = within(p).getByRole('tabpanel')
    await waitFor(() => expect(details).toHaveTextContent(/Model\s*anthropic · claude-opus-5/))
    expect(details).toHaveTextContent(/Member\s*analyst\/m/)
    expect(details).toHaveTextContent(/Runtime\s*auto_research/)
    conn.send('unit', 201, { ...recorded, runtime: null })
    await waitFor(() => expect(details).toHaveTextContent(/Runtime\s*not recorded/))
  })
})

// ── L3: the launching view ──────────────────────────────────────────────────────────────────────

const LAUNCHING = { id: 'r-new', question: null, started: null, state: 'running', attended: null, channel: null,
  cost_usd: null, error: null, resumable: false, reports: [], waiting: 0, launching: true }
const check = (name: string, result: string, note: string | null = null) => ({ name, result, note })

describe('row L3 — a run streams its launch until it starts', () => {
  beforeEach(() => {
    server.use(http.get('*/api/runs/r-new', () => HttpResponse.json(LAUNCHING)))
  })

  test('L3 a launching run shows its launch from the first moment, never "no run"', async () => {
    renderAt('/runs/r-new')
    expect(await screen.findByRole('region', { name: 'Launch' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Launching run r-new')
    expect(screen.queryByText(/no run/)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /r-new/ })).toHaveTextContent(/Launching/)
  })

  test('L3 each check streams in with its result and note; the tally once summed; a refusal with its reason', async () => {
    renderAt('/runs/r-new')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    const conn = openConnections('r-new')[0]
    conn.send('run', 1, { state: 'running', cost_usd: 0 })
    conn.send('launch', 2, { state: 'checking', checks: [check('config_keys', 'passed')], passed: null, total: null, error: null })
    const launch = await screen.findByRole('region', { name: 'Launch' })
    expect(await within(launch).findByRole('listitem', { name: /config_keys/ })).toHaveTextContent(/passed/i)
    conn.send('launch', 3, { state: 'checking', checks: [check('config_keys', 'passed'),
      check('store_ci_leftovers', 'warning', '24 folders left'), check('toolkit_ci', 'failed', 'the CI did not start')],
    passed: 2, total: 3, error: null })
    expect(await within(launch).findByRole('listitem', { name: /toolkit_ci/ })).toHaveTextContent('the CI did not start')
    expect(within(launch).getByRole('listitem', { name: /store_ci_leftovers/ })).toHaveTextContent('24 folders left')
    expect(launch).toHaveTextContent('2 of 3 checks passed')
    conn.send('launch', 4, { state: 'refused', checks: [], passed: 2, total: 3, error: 'Launch preflight failed: toolkit_ci' })
    expect(await within(launch).findByRole('alert')).toHaveTextContent('Launch preflight failed: toolkit_ci')
  })

  test('L3 at the start the run view replaces the launch and the run is fetched again', async () => {
    renderAt('/runs/r-new')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    const conn = openConnections('r-new')[0]
    conn.send('launch', 2, { state: 'checking', checks: [], passed: null, total: null, error: null })
    await screen.findByRole('region', { name: 'Launch' })
    const fetched = requestsTo('GET', '/api/runs/r-new').length
    conn.send('launch', 3, { state: 'started', checks: [], passed: 44, total: 44, error: null })
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Launch' })).not.toBeInTheDocument())
    expect(await teamMap()).toBeInTheDocument()
    await waitFor(() => expect(requestsTo('GET', '/api/runs/r-new').length).toBeGreaterThan(fetched))
  })

  test('L3 a run that dies while launching stops spinning, says so, and is titled by its id', async () => {
    renderAt('/runs/r-new')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    const conn = openConnections('r-new')[0]
    conn.send('run', 1, { state: 'running', cost_usd: 0 })
    conn.send('launch', 2, { state: 'checking', checks: [check('config_keys', 'passed')], passed: null, total: null, error: null })
    const launch = await screen.findByRole('region', { name: 'Launch' })
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Launching run r-new')
    conn.send('run', 3, { state: 'died', cost_usd: 0 })
    expect(await within(launch).findByRole('alert')).toHaveTextContent("The run's process ended before it started.")
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^r-new$/)
    expect(screen.queryByText(/Launching/)).not.toBeInTheDocument()
    expect(launch.querySelector('.animate-spin')).toBeNull()
  })

  test('L3 a refused launch that ended the run keeps the Launch region with its error', async () => {
    renderAt('/runs/r-new')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    const conn = openConnections('r-new')[0]
    conn.send('launch', 2, { state: 'refused', checks: [], passed: 2, total: 3, error: 'Launch preflight failed: toolkit_ci' })
    conn.send('run', 3, { state: 'failed', cost_usd: 0 })
    const launch = await screen.findByRole('region', { name: 'Launch' })
    expect(await within(launch).findByRole('alert')).toHaveTextContent('Launch preflight failed: toolkit_ci')
    expect(launch).not.toHaveTextContent("process ended before it started")
    expect(screen.queryByText(/Launching/)).not.toBeInTheDocument()
  })

  test('L3 the question this browser launched titles the run until its start', async () => {
    const { user } = renderAt('/new')
    await user.type(await screen.findByRole('textbox', { name: 'Question' }), 'Is the line broadened?')
    await user.click(screen.getByRole('button', { name: 'Launch' }))
    await waitFor(() => expect(location()).toBe('/runs/r-new'))
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Is the line broadened?')
  })
})

// ── K3: a coding link is one node ───────────────────────────────────────────────────────────────

const LINK_ID = 'analyst_lead/c1#spec1'
const LINK = { id: LINK_ID, holder: 'analyst_lead', number: 1, tool: 'band_totals', toolkit: 'research_toolkit',
  coder: 'deepseek-flash', colead: 'analyst_lead_l1_colead', status: 'checking', cost_usd: 0.25, commit: null,
  submissions: [{ n: 1, gate: 'rejected', failing: ['tests'], review: null, issues: [] }] }

describe('row K3 — a coding link on the map', () => {
  test('K3 the link is one node under its holder and its co-lead hangs from it, never from the holder', async () => {
    const { treeOf } = await import('./RunMap')
    const colead = { ...f.unitById('analyst_lead_l1_colead'), link: LINK_ID }
    const { nodes, edges } = treeOf([...f.units.filter((u) => u.kind !== 'colead'), colead], true, null, [LINK as never])
    const node = nodes.find((n) => n.id === `link:${LINK_ID}`)
    expect(node?.label).toBe('link 1 · band_totals')
    expect(edges).toContainEqual(expect.objectContaining({ from: 'analyst_lead', to: `link:${LINK_ID}` }))
    expect(edges).toContainEqual(expect.objectContaining({ from: `link:${LINK_ID}`, to: 'analyst_lead_l1_colead' }))
    expect(edges.some((e) => e.from === 'analyst_lead' && e.to === 'analyst_lead_l1_colead')).toBe(false)
  })

  test('K3 the link panel: Brief, Coder, CI, Review, Commit; the coder\'s activity; no steer box', async () => {
    server.use(http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: LINK_ID, entries: [
      { seq: 50, at: '2026-12-07T10:05:00Z', kind: 'text', text: 'Reading the toolkit README.', tool: null, input: null, result: null, is_error: null },
      { seq: 51, at: '2026-12-07T10:05:01Z', kind: 'tool', text: null, tool: 'shell', input: 'cat README.md', result: '# research_toolkit', is_error: false },
    ] })))
    const { user, conn } = await openRun('/runs/r-live')
    conn.send('link', 300, LINK)
    await user.click(await within(await teamMap()).findByRole('button', { name: /^link 1 · band_totals\b/ }))
    const linkPanel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(within(linkPanel).getAllByRole('tab').map((t) => t.textContent?.trim())).toEqual(['Brief', 'Coder', 'CI', 'Review', 'Commit'])
    await user.click(within(linkPanel).getByRole('tab', { name: 'Coder' }))
    expect(await within(linkPanel).findByText('Reading the toolkit README.')).toBeInTheDocument()
    expect(within(linkPanel).getByRole('button', { name: /^shell\b/ })).toBeInTheDocument()
    await user.click(within(linkPanel).getByRole('tab', { name: 'CI' }))
    expect(within(linkPanel).getByRole('tabpanel')).toHaveTextContent(/rejected.*tests/)
    expect(within(linkPanel).queryByRole('textbox', { name: /steer/i })).not.toBeInTheDocument()
  })
})

// ── S2: Stop and Resume say what they are doing ─────────────────────────────────────────────────

describe('row S2 — a stop and a resume in progress', () => {
  test('S2 Stop: "Stopping…" at once, the wait in words, the route\'s outcome with Retry', async () => {
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    server.use(http.post('*/api/runs/r-live/stop', async () => {
      await held
      return HttpResponse.json({ ok: false, text: 'run r-live did not answer /stop within 300 s; it may still act on it' }, { status: 504 })
    }))
    const { user } = await openRun('/runs/r-live')
    await user.click(screen.getByRole('button', { name: 'Stop' }))
    await user.click(await screen.findByRole('button', { name: 'Stop run' }))
    expect(await screen.findByRole('button', { name: 'Stopping…' })).toBeDisabled()
    expect(screen.getByRole('status', { name: 'Stop' })).toHaveTextContent('Sent to the run; waiting for it to take /stop')
    await act(async () => release())
    await waitFor(() => expect(screen.getByRole('status', { name: 'Stop' })).toHaveTextContent('it may still act on it'))
    const posts = requestsTo('POST', '/api/runs/r-live/stop').length
    await user.click(screen.getByRole('button', { name: 'Retry stop' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/stop').length).toBe(posts + 1))
  })

  test('S2 the run\'s stop streams its steps on the map, then reads stopped', async () => {
    const { conn } = await openRun('/runs/r-live')
    const step = (kind: string, at: string, extra = {}) => ({ kind, at, text: null, unit: null, source: null, ...extra })
    conn.send('stop', 400, { state: 'stopping', steps: [step('requested', '2026-12-07T10:40:00Z', { source: 'ui' }),
      step('accepted', '2026-12-07T10:40:01Z'), step('unit_ended', '2026-12-07T10:40:05Z', { unit: 'a1' })] })
    const banner = await screen.findByRole('region', { name: 'Stopping' })
    expect(within(banner).getAllByRole('listitem')).toHaveLength(3)
    expect(banner).toHaveTextContent('a1')
    conn.send('stop', 401, { state: 'stopped', steps: [step('requested', '2026-12-07T10:40:00Z', { source: 'ui' }),
      step('ended', '2026-12-07T10:40:09Z')] })
    await waitFor(() => expect(screen.getByRole('region', { name: 'Stopping' })).toHaveTextContent(/Stopped at/))
  })

  test('S2 Resume reads "Resuming…" until the run says it resumed', async () => {
    const { user, conn } = await openRun('/runs/r-stopped')
    await user.click(screen.getByRole('button', { name: 'Resume' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    expect(await screen.findByText('Resuming…')).toBeInTheDocument()
    const again = openConnections('r-stopped').at(-1) ?? conn
    again.send('conversation', 500, { seq: 500, kind: 'run', sender: 'run', at: '2026-12-07T11:00:00Z', text: [],
      query_id: null, open: null, source: null, version: null, run: 'resumed' })
    await waitFor(() => expect(screen.queryByText('Resuming…')).not.toBeInTheDocument())
  })
})

// ── P1: resizable panels (main's ruling: one react-resizable-panels split per page) ─────────────

describe('row P1 — the agent panel is resized by its handle and keeps its width', () => {
  test('P1 from xl a keyboard-movable handle sizes the agent panel, and the width is kept', async () => {
    viewport(1440)
    const first = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    const handle = screen.getByRole('separator', { name: 'Resize agent panel' })
    const before = Number(handle.getAttribute('aria-valuenow'))
    act(() => handle.focus())
    await first.user.keyboard('{ArrowLeft}{ArrowLeft}')
    await waitFor(() => expect(Number(handle.getAttribute('aria-valuenow'))).not.toBe(before))
    const moved = handle.getAttribute('aria-valuenow')
    first.unmount()
    await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    expect(screen.getByRole('separator', { name: 'Resize agent panel' })).toHaveAttribute('aria-valuenow', moved)
  })

  test('P1 below xl the agent panel takes the conversation\'s place: the dock is not drawn under it (report 6)', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    await panel('a1')
    expect(screen.queryByRole('region', { name: 'Conversation' })).not.toBeInTheDocument()
  })
})

// ── review fixes: the panel and the map ─────────────────────────────────────────────────────────

describe('the panel, the dock and the map below xl', () => {
  const runCommandInPalette = async (user: Awaited<ReturnType<typeof openRun>>['user'], text: string) => {
    act(() => usePalette.getState().setOpen(true, text))
    await screen.findByRole('dialog')
    await user.keyboard('{Enter}')
  }

  test('a palette command whose hint belongs to the dock closes the panel so the hint shows', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    await runCommandInPalette(user, '/steer')
    expect(await screen.findByText(/Usage: \/steer/)).toBeVisible()
    expect(screen.queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument()
    expect(await conversation()).toBeInTheDocument()
  })

  test('words the palette hands to the dock close the panel so the dock shows them sent', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    await runCommandInPalette(user, '/later')
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument())
    expect(await conversation()).toBeInTheDocument()
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')[0]?.body).toMatchObject({ text: '/later' }))
  })

  test('a steer typed in the palette keeps the panel it opens', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    await runCommandInPalette(user, '/steer analyst_lead use 2-8 keV')
    expect(await panel('analyst_lead')).toBeInTheDocument()
  })

  test('Escape in the steer box holding words leaves the box, a second Escape closes the panel', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live?unit=a1')
    const p = await panel('a1')
    const box = within(p).getByRole('textbox', { name: 'Steer a1' })
    await user.type(box, 'use 2-8 keV')
    await user.keyboard('{Escape}')
    expect(box).not.toHaveFocus()
    expect(location()).toBe('/runs/r-live?unit=a1')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('words typed in the dock survive opening and closing a panel', async () => {
    viewport(1024)
    const { user } = await openRun('/runs/r-live')
    await user.type(await screen.findByRole('textbox', { name: 'Message' }), 'half a thought')
    await user.click(await unitNode('a1'))
    await panel('a1')
    await user.click(screen.getByRole('button', { name: /^Back to conversation/ }))
    expect(await screen.findByRole('textbox', { name: 'Message' })).toHaveValue('half a thought')
  })

  test('the back control counts a question that arrives while the panel covers the dock', async () => {
    viewport(1024)
    const { user, conn } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    const p = await panel('a1')
    expect(within(p).getByRole('button', { name: 'Back to conversation, 1 needs you' })).toBeInTheDocument()
    conn.send('conversation', 500, { seq: 500, kind: 'question', sender: 'a1', at: '2026-12-07T10:50:00Z',
      text: [{ type: 'plain', text: 'Is 2-8 keV right?' }], query_id: 'q2', open: true, source: null, version: null })
    expect(await within(p).findByRole('button', { name: 'Back to conversation, 2 needs you' })).toBeInTheDocument()
  })

  test('the map\'s pane does not narrow for a panel below xl, and does from xl', async () => {
    viewport(1024)
    const narrow = await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    expect(await teamMap()).toHaveAttribute('data-beside', 'false')
    narrow.unmount()
    viewport(1440)
    await openRun('/runs/r-live?unit=a1')
    await panel('a1')
    expect(await teamMap()).toHaveAttribute('data-beside', 'true')
  })

  test('the new-run map\'s pane does not narrow for a seat below xl', async () => {
    viewport(1024)
    const { user } = renderAt('/new')
    await user.click(await within(await teamMap()).findByRole('button', { name: /^analyst_lead\b/ }))
    await screen.findByRole('region', { name: 'Seat analyst_lead' })
    expect(await teamMap()).toHaveAttribute('data-beside', 'false')
  })
})

describe('the overseer chip and the focus', () => {
  test('the overseer chip clicked while selected closes its panel', async () => {
    const { user } = await openRun('/runs/r-live?unit=overseer')
    await panel('overseer')
    await user.click(within(screen.getByRole('region', { name: 'Overseer' })).getByRole('button'))
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('focus returns to the node that opened the current panel, not the first one opened', async () => {
    viewport(1440)
    const { user } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    await panel('a1')
    await user.click(await unitNode('analyst_lead'))
    await user.click(within(await panel('analyst_lead')).getByRole('button', { name: 'Close session' }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Session analyst_lead' })).not.toBeInTheDocument())
    expect(document.activeElement).toBe(await unitNode('analyst_lead'))
  })
})

describe('the question this browser launched', () => {
  const NEW = { id: 'r-new', question: null, started: null, state: 'running', attended: null, channel: null,
    cost_usd: null, error: null, resumable: false, reports: [], waiting: 0, launching: true }

  test('survives a reload of the page, and is dropped once the run\'s own summary carries the question', async () => {
    server.use(http.get('*/api/runs/r-new', () => HttpResponse.json(NEW)))
    const first = renderAt('/new')
    await first.user.type(await screen.findByRole('textbox', { name: 'Question' }), 'Is the line broadened?')
    await first.user.click(screen.getByRole('button', { name: 'Launch' }))
    await waitFor(() => expect(location()).toBe('/runs/r-new'))
    first.unmount()
    useLaunched.setState({ questions: {} }) // a reload: the page's memory is gone, the tab's session storage stays
    server.use(http.get('*/api/runs/r-new', () => HttpResponse.json(NEW)))
    renderAt('/runs/r-new')
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Is the line broadened?')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    server.use(http.get('*/api/runs/r-new', () => HttpResponse.json({ ...NEW, question: 'Is the line broadened?', launching: false })))
    const conn = openConnections('r-new')[0]
    conn.send('launch', 3, { state: 'started', checks: [], passed: 44, total: 44, error: null })
    await waitFor(() => expect(window.sessionStorage.length).toBe(0))
  })
})

describe('a run the first GET does not know yet', () => {
  test('the stream\'s launching snapshot after a 404 shows the launch, never "no run"', async () => {
    server.use(http.get('*/api/runs/r-new', () => HttpResponse.json({ reason: 'no run r-new' }, { status: 404 }), { once: true }))
    renderAt('/runs/r-new')
    await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
    await waitFor(() => expect(requestsTo('GET', '/api/runs/r-new').length).toBeGreaterThan(0))
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(screen.queryByText(/no run/)).not.toBeInTheDocument()
    const conn = openConnections('r-new')[0]
    conn.send('run', 1, { state: 'running', cost_usd: 0 })
    conn.send('launch', 2, { state: 'checking', checks: [check('config_keys', 'passed')], passed: null, total: null, error: null })
    expect(await screen.findByRole('region', { name: 'Launch' })).toBeInTheDocument()
    expect(screen.queryByText(/no run/)).not.toBeInTheDocument()
  })
})
