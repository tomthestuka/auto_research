// Row A of module ui_attention (tmp_plan_module_ui_attention.md, "Two levels, two places"): the right dock is the
// run level, always: the thread with the human, never tabbed with a unit. An open question or a report awaiting
// a reply pins a "Needs you" card at the dock's top holding the one composer; the root node, the run's sidebar
// entry and the document title carry it. Run dividers from the server's `run` entries; steer notices stay out of
// the thread; the composer's chips go; "/" opens the palette; a typed `/steer` opens the agent's inspector with
// the words placed, unsent (main's ruling 3).
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { usePalette } from '@/store/palette'
import { conversation, message, openRun, unitNode } from '@/test/openRun'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'
import { renderAt } from '@/test/render'
import { openConnections } from '@/test/stream'
import { viewport } from '@/test/viewport'

const question = f.conversation[0]
const report = f.conversation[1]
const needsYou = () => screen.queryByRole('region', { name: 'Needs you' })
const location = () => screen.getByTestId('location').textContent

describe('row A — the dock and what needs you', () => {
  test('A1 the dock holds the thread while a unit is open: no Conversation tab', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the dock stays beside an open panel; below it the panel takes its place
    await openRun('/runs/r-live?unit=a1')
    expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
    expect(await conversation()).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Conversation' })).not.toBeInTheDocument()
  })

  test('A2 an open question pins "Needs you" with the one composer in it, focused', async () => {
    await openRun('/runs/r-live')
    await within(await conversation()).findByText(/now try 2-8 keV/)
    const card = await screen.findByRole('region', { name: 'Needs you' })
    expect(within(await conversation()).getByRole('region', { name: 'Needs you' })).toBe(card)
    expect(card).toHaveTextContent('Which energy band should the fit use?')
    expect(card).toHaveTextContent('reviewer')
    expect(within(card).getByRole('textbox', { name: 'Message' })).toHaveFocus()
    expect(screen.getAllByRole('textbox', { name: 'Message' })).toHaveLength(1)
  })

  test('A2 once nothing awaits the human the card goes; the composer sits at the dock\'s foot, still one', async () => {
    const { conn } = await openRun('/runs/r-live')
    await screen.findByRole('region', { name: 'Needs you' })
    conn.send('conversation', 300, { ...question, open: false })
    await waitFor(() => expect(needsYou()).not.toBeInTheDocument())
    expect(screen.getAllByRole('textbox', { name: 'Message' })).toHaveLength(1)
    expect(within(await conversation()).getByRole('textbox', { name: 'Message' })).toBeEnabled()
  })

  test('A3 a report awaiting the human\'s reply pins the card with its version and Open link', async () => {
    const { conn, user } = await openRun('/runs/r-live')
    await screen.findByRole('region', { name: 'Needs you' })
    conn.send('conversation', 300, { ...question, open: false })
    conn.send('conversation', 301, { ...report, open: true })
    await waitFor(() => expect(needsYou()).toHaveTextContent('Report v1'))
    const card = needsYou()!
    expect(within(card).getByRole('link', { name: /Open/ })).toHaveAttribute('href', expect.stringContaining('/reports/1/report.html'))
    await user.type(within(card).getByRole('textbox', { name: 'Message' }), 'done{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')[0]?.body).toEqual({ query_id: 'report-v1', text: 'done' }))
  })

  test('A4 the launch ping never pins the card (answered on the run\'s channel only)', async () => {
    const { conn } = await openRun('/runs/r-live')
    await screen.findByRole('region', { name: 'Needs you' })
    conn.send('conversation', 300, { ...question, open: false })
    conn.send('conversation', 301, { ...question, seq: 301, sender: 'preflight', query_id: 'ping1',
      text: [{ type: 'plain', text: "Reply to confirm this run's human-response channel is live." }] })
    const conv = await conversation()
    await within(conv).findByText(/confirm this run's human-response channel/)
    expect(conv).toHaveTextContent(/answer it on the run's channel/)
    await waitFor(() => expect(needsYou()).not.toBeInTheDocument())
  })

  test('A5 the composer holds no Status or Stop chip; Stop lives in the top bar', async () => {
    await openRun('/runs/r-live')
    const conv = await conversation()
    await within(conv).findByText(/now try 2-8 keV/)
    expect(within(conv).queryByRole('button', { name: 'Status' })).not.toBeInTheDocument()
    expect(within(conv).queryByRole('button', { name: 'Stop' })).not.toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Stop' })).toHaveLength(1)
  })

  test('A6 "/" typed into the empty composer opens the palette, the box stays empty', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/')
    await waitFor(() => expect(usePalette.getState().open).toBe(true))
    expect(await message()).toHaveValue('')
  })

  test('A7 a typed /steer opens the agent\'s inspector with the words in its steer box, sending nothing', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the dock stays beside an open panel; below it the panel takes its place
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/steer a1 use 2-8 keV{Enter}')
    await waitFor(() => expect(location()).toBe('/runs/r-live?unit=a1'))
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('use 2-8 keV')
    expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(0)
    expect(await message()).toHaveValue('')
  })

  test('A7 /steer naming no agent of the run is answered under the box, pointing to the palette; nothing sent', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/steer zz hello{Enter}')
    const hint = await within(await conversation()).findByRole('status')
    expect(hint).toHaveTextContent(/No agent named zz/)
    expect(hint).toHaveTextContent(/⌘K/)
    expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(0)
    expect(location()).toBe('/runs/r-live')
  })

  // main's ruling (2026-12-08): only /status, /stop and /steer are commands; any other text starting with "/" is an
  // answer, sent unchanged, no hint (was: "an unknown command is answered under the box")
  test('A7 a text starting with "/" that names no command is the answer: "/home is full" reaches the root', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/home is full{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')[0]?.body).toEqual({ query_id: 'q1', text: '/home is full' }))
    expect(within(await conversation()).queryByText(/Unknown command|is not a command/)).not.toBeInTheDocument()
  })

  test('A7 such a text with nothing waiting is no command either: the box says nothing waits', async () => {
    const { conn, user } = await openRun('/runs/r-live')
    conn.send('conversation', 300, { ...question, open: false })
    await waitFor(() => expect(needsYou()).not.toBeInTheDocument())
    await user.type(await message(), '/foo{Enter}')
    const hint = await within(await conversation()).findByRole('status')
    expect(hint).toHaveTextContent(/Nothing is waiting for your answer/)
    expect(hint).not.toHaveTextContent(/Unknown command/)
    expect(requestsTo('POST', /\/api\/runs\/r-live\//)).toHaveLength(0)
  })

  test('A8 the run\'s own lines are dividers in the thread', async () => {
    const { conn } = await openRun('/runs/r-live')
    const at = '2026-12-07T11:00:00Z'
    conn.send('conversation', 400, { seq: 400, kind: 'run', run: 'stopped', at, sender: 'run', text: [], open: null, query_id: null, source: null, version: null, command: null, to: null })
    conn.send('conversation', 401, { seq: 401, kind: 'run', run: 'resumed', at, sender: 'run', text: [], open: null, query_id: null, source: null, version: null, command: null, to: null })
    const conv = await conversation()
    expect(await within(conv).findByRole('separator', { name: /Run stopped/ })).toBeInTheDocument()
    expect(within(conv).getByRole('separator', { name: /Run resumed/ })).toBeInTheDocument()
  })

  test('A9 a steer\'s lines stay out of the thread; a status answer stays in it', async () => {
    const { conn } = await openRun('/runs/r-live')
    const at = '2026-12-07T11:00:00Z'
    const notice = { kind: 'notice' as const, at, open: null, query_id: null, source: null, version: null }
    conn.send('conversation', 500, { ...notice, seq: 500, sender: 'human', source: 'ui', command: 'steer', to: 'a1', text: [{ type: 'plain', text: 'use 2-8 keV' }] })
    conn.send('conversation', 501, { ...notice, seq: 501, sender: 'run', command: 'steer', to: 'a1', text: [{ type: 'plain', text: 'Steer queued for a1' }] })
    conn.send('conversation', 502, { ...notice, seq: 502, sender: 'run', command: 'status', to: null, text: [{ type: 'plain', text: 'All units are working.' }] })
    const conv = await conversation()
    await within(conv).findByText('All units are working.')
    expect(within(conv).queryByText('Steer queued for a1')).not.toBeInTheDocument()
    expect(within(conv).queryByText('use 2-8 keV')).not.toBeInTheDocument()
  })

  test('A10 the root node says it needs you while its question is open', async () => {
    const { conn } = await openRun('/runs/r-live')
    await waitFor(async () => expect(await unitNode('reviewer')).toHaveAccessibleName('reviewer, waiting, needs you'))
    expect(await unitNode('a1')).toHaveAccessibleName('a1, working')
    conn.send('conversation', 300, { ...question, open: false })
    await waitFor(async () => expect(await unitNode('reviewer')).toHaveAccessibleName('reviewer, waiting'))
  })

  test('A11 the sidebar marks each run waiting on you; the title counts them', async () => {
    const other = { ...f.runById('r-live'), id: 'r-b', question: 'A second running run', waiting: 2 }
    server.use(http.get('*/api/runs', () => HttpResponse.json([...f.runs, other])))
    const { conn } = await openRun('/runs/r-live')
    const nav = await screen.findByRole('navigation', { name: 'Runs' })
    await waitFor(() => expect(within(nav).getByRole('link', { name: /A second running run/ })).toHaveAccessibleName(/needs you/))
    await waitFor(() => expect(within(nav).getByRole('link', { name: new RegExp(f.runById('r-live').question!.slice(0, 20)) })).toHaveAccessibleName(/needs you/))
    expect(within(nav).getByRole('link', { name: new RegExp(f.runById('r-stopped').question!) })).not.toHaveAccessibleName(/needs you/)
    await waitFor(() => expect(document.title).toBe('(3) auto_research'))
    // the open run's count is the stream's (its question closed), not the list's
    conn.send('conversation', 300, { ...question, open: false })
    await waitFor(() => expect(document.title).toBe('(2) auto_research'))
  })

  test('A11 with nothing waiting the title is the app\'s name', async () => {
    server.use(http.get('*/api/runs', () => HttpResponse.json(f.runs.map((r) => ({ ...r, waiting: 0 })))))
    document.title = 'stale'
    const { conn } = await openRun('/runs/r-live')
    conn.send('conversation', 300, { ...question, open: false })
    await within(await conversation()).findByText(/now try 2-8 keV/)
    await waitFor(() => expect(document.title).toBe('auto_research'))
  })
})

describe('row A — added after the code (review ui_attention_A.md)', () => {
  test('F1 Escape in the steer box holding words leaves the box first; words not sent come back with the unit', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    const steerBox = within(panel).getByRole('textbox', { name: 'Steer a1' })
    await user.type(steerBox, 'use 2-8 keV')
    await user.keyboard('{Escape}')
    expect(location()).toBe('/runs/r-live?unit=a1')
    expect(steerBox).not.toHaveFocus()
    expect(steerBox).toHaveValue('use 2-8 keV')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
    await user.click(await unitNode('a1'))
    const again = await screen.findByRole('region', { name: 'Session a1' })
    expect(within(again).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('use 2-8 keV')
  })

  test('F2 words begun for one question never answer the question that replaced it', async () => {
    const { conn, user } = await openRun('/runs/r-live')
    const card = await screen.findByRole('region', { name: 'Needs you' })
    await within(card).findByText(/Which energy band/)
    await user.type(within(card).getByRole('textbox', { name: 'Message' }), 'Use 2-8 keV.')
    conn.send('conversation', 300, { ...question, open: false })
    conn.send('conversation', 301, { ...question, seq: 12, query_id: 'q2', text: [{ type: 'plain', text: 'Shall I stop the fit?' }] })
    await waitFor(() => expect(needsYou()).toHaveTextContent('Shall I stop the fit?'))
    await user.type(await message(), '{Enter}')
    expect(await within(await conversation()).findByRole('status')).toHaveTextContent(/new question while you typed/)
    expect(requestsTo('POST', '/api/runs/r-live/answer')).toHaveLength(0)
    expect(await message()).toHaveValue('Use 2-8 keV.')
    await user.type(await message(), '{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')[0]?.body).toEqual({ query_id: 'q2', text: 'Use 2-8 keV.' }))
  })

  test('F3 a /steer into an open inspector adds its words after the steer box\'s own', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the dock stays beside an open panel; below it the panel takes its place
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'first')
    await user.type(await message(), '/steer a1 second{Enter}')
    await waitFor(() => expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('first\nsecond'))
    expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(0)
  })

  test('F4 Backspace after the "/" the palette took disarms it: the next words are plain', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/{Backspace}a')
    expect(await message()).toHaveValue('a')
  })

  test('F6 /steer to a name only an object prototype holds is an unknown agent', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.type(await message(), '/steer constructor hi{Enter}')
    expect(await within(await conversation()).findByRole('status')).toHaveTextContent(/No agent named constructor/)
    expect(location()).toBe('/runs/r-live')
  })

  test('F8 when the pinned question closes, the box moves to the dock\'s foot keeping its focus and words', async () => {
    const { conn, user } = await openRun('/runs/r-live')
    const card = await screen.findByRole('region', { name: 'Needs you' })
    await within(card).findByText(/Which energy band/)
    await user.type(within(card).getByRole('textbox', { name: 'Message' }), 'draft')
    conn.send('conversation', 300, { ...question, open: false })
    await waitFor(() => expect(needsYou()).not.toBeInTheDocument())
    await waitFor(async () => expect(await message()).toHaveFocus())
    expect(await message()).toHaveValue('draft')
  })
})

describe('module ui_attention — added after the code (review ui_attention.md findings 2 and 4)', () => {
  test('a steer naming no unit the run holds stays in the thread: no inspector would show it', async () => {
    const { conn } = await openRun('/runs/r-live')
    const notice = { kind: 'notice' as const, at: '2026-12-07T11:00:00Z', open: null, query_id: null, source: null, version: null }
    conn.send('conversation', 600, { ...notice, seq: 600, sender: 'human', source: 'telegram', command: 'steer', to: 'zz', text: [{ type: 'plain', text: 'tighten the fit' }] })
    conn.send('conversation', 601, { ...notice, seq: 601, sender: 'run', command: 'steer', to: null, text: [{ type: 'plain', text: 'No unit named zz.' }] })
    const conv = await conversation()
    expect(await within(conv).findByText('tighten the fit')).toBeInTheDocument()
    expect(within(conv).getByText('No unit named zz.')).toBeInTheDocument()
  })

  test('a thread holding only the run\'s dividers shows its empty state', async () => {
    renderAt('/runs/r-live')
    await waitFor(() => expect(openConnections('r-live')).toHaveLength(1))
    const conn = openConnections('r-live')[0]
    conn.send('run', 1, f.runUpdate('r-live'))
    conn.send('conversation', 2, { seq: 2, kind: 'run', run: 'started', at: '2026-12-07T10:00:00Z', sender: 'run', text: [], open: null, query_id: null, source: null, version: null, command: null, to: null })
    const conv = await conversation()
    expect(await within(conv).findByRole('separator', { name: /Run started/ })).toBeInTheDocument()
    expect(within(conv).getByText('No messages yet')).toBeInTheDocument()
  })
})
