// Row R: the run page (R1–R8), on the mockup's layout (ui/mockup, approved 2026-12-07): a header with the question,
// state, cost, Report (a menu of versions), Resume (when the server marks the run resumable) and Stop; the instance
// tree left to right with the overseer as a card beside it; a side panel showing the Conversation or, once a unit
// is clicked, that unit's session as a tab with "Steer <unit>". The conversation has one message box: plain text
// answers the open question; "/" opens the commands /status, /steer, /stop. Driven through the app at
// /runs/<id>; the stream sends the server's snapshot.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import { openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'

async function open(path: string) {
  const runId = path.split('/')[2].split('?')[0]
  const view = renderAt(path)
  await waitFor(() => expect(openConnections(runId)).toHaveLength(1))
  const conn = openConnections(runId)[0]
  let seq = 0
  conn.send('run', ++seq, f.runUpdate(runId))
  for (const u of f.units) conn.send('unit', ++seq, u)
  for (const c of f.conversation) conn.send('conversation', c.seq + 100, c)
  return { ...view, conn }
}

const map = () => screen.findByRole('region', { name: 'Team map' })
const unitNode = async (name: string) => within(await map()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
const sessionGets = (instance: string) => requestsTo('GET', `/api/runs/r-live/units/${instance}/session`)
const conversation = () => screen.findByRole('region', { name: 'Conversation' })
const message = async () => within(await conversation()).findByRole('textbox', { name: 'Message' })

describe('row R — run view', () => {
  test('R1 the header names the question, state and cost', async () => {
    await open('/runs/r-live')
    expect(await screen.findByRole('heading', { name: f.runById('r-live').question! })).toBeInTheDocument()
    const main = screen.getByRole('main')
    expect(within(main).getAllByRole('img', { name: 'running' }).length).toBeGreaterThan(0)
    expect(main).toHaveTextContent('$1.23')
  })

  test('R1 the instance tree with status, cost and who stopped a unit; a co-lead under its holder', async () => {
    await open('/runs/r-live')
    for (const u of f.units.filter((u) => u.kind !== 'overseer')) expect(await unitNode(u.instance)).toHaveAttribute('data-status', u.status)
    expect(await unitNode('a2')).toHaveTextContent('stopped by analyst_lead')
    expect(await unitNode('a1')).toHaveTextContent('$0.42')
  })

  test('R1 the overseer is a card beside the tree, not a node in it', async () => {
    await open('/runs/r-live')
    await unitNode('a1')
    expect(within(await map()).queryByRole('button', { name: /^overseer\b/ })).not.toBeInTheDocument()
    const card = screen.getByRole('region', { name: 'Overseer' })
    expect(within(card).getByRole('img', { name: 'filed' })).toBeInTheDocument()
    expect(card).toHaveTextContent('$0.30')
  })

  test('R1 a spawned unit appears live; a status change redraws its node', async () => {
    const { conn } = await open('/runs/r-live')
    await unitNode('a1')
    conn.send('unit', 50, { ...f.unitById('a1'), instance: 'a3', status: 'not_started' })
    conn.send('unit', 51, { ...f.unitById('a1'), status: 'filed' })
    expect(await unitNode('a3')).toHaveAttribute('data-status', 'not_started')
    await waitFor(async () => expect(await unitNode('a1')).toHaveAttribute('data-status', 'filed'))
  })

  test('R2 a click opens the unit\'s session as a tab; closing it returns to the conversation', async () => {
    const { user } = await open('/runs/r-live')
    await user.click(await unitNode('a1'))
    expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/runs/r-live?unit=a1')
    await user.click(screen.getByRole('button', { name: 'Close session' }))
    expect(await conversation()).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/runs\/r-live$/)
  })

  test('R2 activity for the open unit refetches its session; others do not', async () => {
    const { conn } = await open('/runs/r-live?unit=a1')
    await screen.findByRole('region', { name: 'Session a1' })
    await waitFor(() => expect(sessionGets('a1')).toHaveLength(1))
    conn.send('activity', 60, { instance: 'a2', seq: 60 })
    conn.send('activity', 61, { instance: 'a1', seq: 61 })
    await waitFor(() => expect(sessionGets('a1')).toHaveLength(2))
    expect(sessionGets('a2')).toHaveLength(0)
  })

  test('R3 the session in order: texts, model text as markdown, a tool call that opens on its result, boxes, cost', async () => {
    const { user } = await open('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await within(panel).findByText('Fit the line width.')
    const text = panel.textContent ?? ''
    const order = ['Fit the line width.', 'fit', 'research_toolkit.xspec_utils.run_fit', 'Record: the fit converged.', 'Width']
    const at = order.map((s) => text.indexOf(s))
    expect(at.every((i) => i >= 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(within(panel).getByText('fit').tagName).toBe('STRONG')
    expect(panel.querySelector('[data-box="evidence"]')).toHaveTextContent('0.21')
    expect(panel).toHaveTextContent('$0.42')
    const call = within(panel).getByRole('button', { name: /research_toolkit\.xspec_utils\.run_fit/ })
    expect(call).toHaveAttribute('aria-expanded', 'false')
    expect(within(panel).queryByText('fit converged, chi2 1.02')).not.toBeInTheDocument()
    await user.click(call)
    expect(within(panel).getByText('fit converged, chi2 1.02')).toBeInTheDocument()
    expect(within(panel).getByText(/gauss/)).toBeInTheDocument()
  })

  test('R4 "Steer <unit>" posts to that unit and shows the reply', async () => {
    const { user } = await open('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'use 2-8 keV')
    await user.click(within(panel).getByRole('button', { name: 'Steer a1' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(1))
    expect(requestsTo('POST', '/api/runs/r-live/steer')[0].body).toEqual({ to: 'a1', text: 'use 2-8 keV' })
    expect(await screen.findByText('steer delivered')).toBeInTheDocument()
  })

  test('R4 steering is off for a unit the server marks unsteerable', async () => {
    await open('/runs/r-live?unit=a2')
    const panel = await screen.findByRole('region', { name: 'Session a2' })
    expect(within(panel).getByRole('textbox', { name: 'Steer a2' })).toBeDisabled()
    expect(within(panel).getByRole('button', { name: 'Steer a2' })).toBeDisabled()
  })

  test('R5 the conversation in order, boxes drawn, a reply\'s source named', async () => {
    await open('/runs/r-live')
    const conv = await conversation()
    await within(conv).findByText(/now try 2-8 keV/)
    const text = conv.textContent ?? ''
    expect(text.indexOf('Which energy band')).toBeLessThan(text.indexOf('The width is'))
    expect(text.indexOf('The width is')).toBeLessThan(text.indexOf('now try 2-8 keV'))
    expect(conv.querySelector('[data-box="evidence"]')).toHaveTextContent('0.21')
    expect(conv).toHaveTextContent(/telegram/i)
  })

  test('R5 plain text answers the open question', async () => {
    const { user } = await open('/runs/r-live')
    await user.type(await message(), 'Use 2-8 keV.')
    await user.click(within(await conversation()).getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')).toHaveLength(1))
    expect(requestsTo('POST', '/api/runs/r-live/answer')[0].body).toEqual({ query_id: 'q1', text: 'Use 2-8 keV.' })
  })

  test('R5 the launch ping from preflight is shown read-only: no answer box takes it (row LV6b-P)', async () => {
    const { conn, user } = await open('/runs/r-live')
    conn.send('conversation', 200, { ...f.conversation[0], seq: 200, sender: 'preflight', query_id: 'ping1',
      text: [{ type: 'plain', text: "Reply to confirm this run's human-response channel is live." }] })
    const conv = await conversation()
    await within(conv).findByText(/confirm this run's human-response channel/)
    expect(conv).toHaveTextContent(/answer it on the run's channel/)
    expect(within(conv).queryByText(/answers preflight/)).not.toBeInTheDocument()
    expect(await message()).not.toHaveAttribute('placeholder', expect.stringMatching(/preflight/))
    await user.type(await message(), 'Use 2-8 keV.{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')).toHaveLength(1))
    expect(requestsTo('POST', '/api/runs/r-live/answer')[0].body).toEqual({ query_id: 'q1', text: 'Use 2-8 keV.' })
  })

  test('R5 a refused answer shows its reason', async () => {
    server.use(http.post('*/api/runs/:runId/answer', () => HttpResponse.json({ reason: 'the question is no longer open' }, { status: 409 })))
    const { user } = await open('/runs/r-live')
    await user.type(await message(), 'late{Enter}')
    expect(await screen.findByText('the question is no longer open')).toBeInTheDocument()
  })

  test('R5 a finished run\'s conversation is read-only', async () => {
    await open('/runs/r-done')
    const conv = await conversation()
    await within(conv).findByText(/Which energy band/)
    expect(within(conv).getByRole('textbox', { name: 'Message' })).toBeDisabled()
  })

  test('R6 "/" lists the commands', async () => {
    const { user } = await open('/runs/r-live')
    await user.type(await message(), '/')
    const conv = await conversation()
    for (const cmd of ['/status', '/steer', '/stop']) expect(within(conv).getByRole('button', { name: new RegExp(`^${cmd}`) })).toBeInTheDocument()
  })

  test('R6 /status asks and shows the answer', async () => {
    const { user } = await open('/runs/r-live')
    await user.type(await message(), '/status Where are we?{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/status')[0]?.body).toEqual({ question: 'Where are we?' }))
    expect(await screen.findByText('All units working.')).toBeInTheDocument()
  })

  test('R6 /steer directs one unit', async () => {
    const { user } = await open('/runs/r-live')
    await user.type(await message(), '/steer a1 use 2-8 keV{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/steer')[0]?.body).toEqual({ to: 'a1', text: 'use 2-8 keV' }))
  })

  test('R6 Stop asks first; Cancel sends nothing, "Stop run" sends and shows the ack', async () => {
    const { user } = await open('/runs/r-live')
    await user.click((await screen.findAllByRole('button', { name: 'Stop' }))[0])
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
    expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(0)
    await user.type(await message(), '/stop{Enter}')
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Stop run' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(1))
    expect(await screen.findByText('stop acknowledged')).toBeInTheDocument()
  })

  test('R7 Resume only when the server marks the run resumable, behind a confirmation', async () => {
    const live = await open('/runs/r-live')
    await unitNode('a1')
    expect(screen.queryByRole('button', { name: 'Resume' })).not.toBeInTheDocument()
    live.unmount()
    const { user } = await open('/runs/r-stopped')
    await user.click(await screen.findByRole('button', { name: 'Resume' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-stopped/resume')).toHaveLength(1))
  })

  test('R8 Report lists the versions, the latest first, each opening in a new tab (noopener, never framed); none before the first', async () => {
    const done = await open('/runs/r-done')
    const { user } = done
    await user.click(await screen.findByRole('button', { name: /Report v2/ }))
    const html = await screen.findAllByRole('menuitem', { name: /report\.html/ })
    expect(html[0]).toHaveAttribute('href', `${window.location.origin}/api/runs/r-done/reports/2/report.html`)
    expect(html[0]).toHaveAttribute('target', '_blank')
    expect(html[0].getAttribute('rel') ?? '').toMatch(/\bnoopener\b/)
    expect(html[1]).toHaveAttribute('href', `${window.location.origin}/api/runs/r-done/reports/1/report.html`)
    done.unmount()
    await open('/runs/r-stopped')
    expect(await screen.findByRole('button', { name: /Report/ })).toBeDisabled()
  })
})

describe('row R — added after the code (review ui_web_R.md)', () => {
  test('R5 words typed for one run never reach another run\'s question', async () => {
    const B = { ...f.runById('r-live'), id: 'r-b', question: 'Second running run' }
    server.use(
      http.get('*/api/runs', () => HttpResponse.json([...f.runs, B])),
      http.get('*/api/runs/r-b', () => HttpResponse.json(B)),
    )
    const { user } = await open('/runs/r-live')
    await user.type(await message(), 'Use 2-8 keV for A.')
    await user.click(await screen.findByRole('link', { name: /Second running run/ }))
    await waitFor(() => expect(openConnections('r-b')).toHaveLength(1))
    const b = openConnections('r-b')[0]
    b.send('run', 1, { state: 'running', cost_usd: 1 })
    b.send('conversation', 5, { ...f.conversation[0], seq: 5, query_id: 'qB' })
    await within(await conversation()).findByText(/Which energy band/)
    expect(await message()).toHaveValue('')
    expect(requestsTo('POST', /\/answer$/)).toHaveLength(0)
  })

  test('R5 a refused answer keeps its words in the box', async () => {
    server.use(http.post('*/api/runs/:runId/answer', () => HttpResponse.json({ reason: 'the question is no longer open' }, { status: 409 })))
    const { user } = await open('/runs/r-live')
    await user.type(await message(), 'late{Enter}')
    await screen.findByText('the question is no longer open')
    expect(await message()).toHaveValue('late')
  })

  test('R4 steering follows the server\'s can_steer, whatever the status', async () => {
    const { conn } = await open('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await waitFor(() => expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toBeEnabled())
    conn.send('unit', 70, { ...f.unitById('a1'), status: 'working', can_steer: false })
    await waitFor(() => expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toBeDisabled())
  })

  test('R7 a resume reopens the run\'s stream', async () => {
    const { user, conn } = await open('/runs/r-stopped')
    await user.click(await screen.findByRole('button', { name: 'Resume' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-stopped/resume')).toHaveLength(1))
    await waitFor(() => expect(conn.closed).toBe(true))
    await waitFor(() => expect(openConnections('r-stopped')).toHaveLength(1))
  })
})

describe('row E2 of ui_e2e — found in a real browser', () => {
  // Chromium (159) answers Element.scrollIntoView with a Promise; an effect returning it handed React a cleanup
  // that is not a function, so leaving the run page threw ("destroy_ is not a function") and the next page
  // failed to draw.
  test('leaving the run page draws the next page where scrollIntoView answers a Promise', async () => {
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(
      () => Promise.resolve() as unknown as undefined)
    try {
      const { user } = await open('/runs/r-live?unit=a1')
      await screen.findByRole('region', { name: 'Session a1' })
      await user.click(screen.getByRole('button', { name: 'Close session' }))
      await conversation()
      await user.click(within(screen.getByRole('navigation', { name: 'Runs' })).getByRole('link', { name: /New run/ }))
      expect(await screen.findByRole('textbox', { name: 'Question' })).toBeInTheDocument()
      expect(screen.queryByText('This page failed to draw.')).not.toBeInTheDocument()
    } finally {
      scroll.mockRestore()
    }
  })
})
