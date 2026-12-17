// Row D: the new-run page (D1–D7), on the mockup's layout (ui/mockup, approved 2026-12-07): the team map top-down
// with one dashed "may spawn" box per seat; the side panel shows the request (Question, Context, Constraints,
// Human channel, Caps) or, once a seat is clicked, that seat's form (RJSF over the server's seat schema, never
// rewritten in the browser); Load / Save / Check / Launch in the header. Driven through the app at /new; the
// server mocked at the network edge with production's own design payloads (`src/test/design.fixture.json`).
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'
import { viewport } from '@/test/viewport'
import type { Topology } from '@/types/api'

const map = () => screen.findByRole('region', { name: 'Team map' })
const seatNode = async (name: string) => within(await map()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
const noSeat = async (name: string) =>
  waitFor(async () => expect(within(await map()).queryByRole('button', { name: new RegExp(`^${name}\\b`) })).not.toBeInTheDocument())
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const location = () => screen.getByTestId('location').textContent
const posted = (path: string, i = 0) => requestsTo('POST', path)[i]?.body as Record<string, unknown>

async function typeQuestion(user: ReturnType<typeof renderAt>['user'], text = 'Is the line broadened?') {
  await user.type(await screen.findByRole('textbox', { name: 'Question' }), text)
}

describe('row D — new run', () => {
  test('D1 opens on the default team with an empty question', async () => {
    renderAt('/new')
    for (const seat of ['reviewer', 'librarian_io', 'analyst_lead']) expect(await seatNode(seat)).toBeInTheDocument()
    expect(await screen.findByRole('textbox', { name: 'Question' })).toHaveValue('')
    expect(screen.getByRole('combobox', { name: 'Human channel' })).toHaveTextContent(/this page/i)
  })

  test('D1 Launch without a question says so and sends nothing', async () => {
    const { user } = renderAt('/new')
    await seatNode('reviewer')
    await user.click(button('Launch'))
    expect(await screen.findByText('Write a question first.')).toBeInTheDocument()
    expect(requestsTo('POST', '/api/runs')).toHaveLength(0)
  })

  test('D1 one dashed "may spawn" box per seat, its edits over its template', async () => {
    renderAt('/new')
    const m = await map()
    expect(await within(m).findByRole('note', { name: 'analyst_lead may spawn analyst' })).toBeInTheDocument()
    expect(within(m).getByRole('note', { name: 'reviewer may spawn analyst, librarian_io, reviewer' })).toBeInTheDocument()
    expect(within(m).getAllByRole('note')).toHaveLength(3)
  })

  test('D1 a channel that cannot run here is offered disabled with why', async () => {
    const { user } = renderAt('/new')
    await user.click(await screen.findByRole('combobox', { name: 'Human channel' }))
    const telegram = await screen.findByRole('option', { name: /telegram/i })
    expect(telegram).toHaveAttribute('aria-disabled', 'true')
    expect(telegram).toHaveTextContent('unset: TELEGRAM_BOT_TOKEN')
  })

  test('D2 a seat opens its form in the side panel; an edit clears the last check', async () => {
    viewport(1440) // from xl the control is "Close seat"; below it, "Back to request" (row N1)
    server.use(http.post('*/api/design/check', () => HttpResponse.json([{ path: '/topology/seats/1/edits/model', message: 'unknown member' }])))
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    const form = await screen.findByRole('region', { name: 'Seat analyst_lead' })
    const brief = within(form).getByRole('textbox', { name: /brief/i })
    expect(brief).toHaveValue(f.defaultTopology.seats[2].brief)
    await user.click(button('Check'))
    expect(await screen.findByText('unknown member')).toBeInTheDocument()
    await user.type(brief, ' Be brief.')
    await waitFor(() => expect(screen.queryByText('unknown member')).not.toBeInTheDocument())
    await user.click(within(form).getByRole('button', { name: 'Close seat' }))
    expect(await screen.findByRole('textbox', { name: 'Question' })).toBeInTheDocument()
  })

  test('D2 a union field keeps its branch: environments "all" round-trips through the seat form', async () => {
    const { user } = renderAt('/new')
    await seatNode('reviewer')
    await user.click(button(/Load/))
    await user.click(await screen.findByRole('menuitem', { name: /from a past run/i }))
    await user.click(await screen.findByRole('menuitem', { name: new RegExp(f.runById('r-done').question!) }))
    await user.click(await seatNode('worker'))
    const form = await screen.findByRole('region', { name: 'Seat worker' })
    await user.type(within(form).getByRole('textbox', { name: /brief/i }), ' Then plot it.')
    await user.click(button('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    const seats = (posted('/api/design/check').topology as Topology).seats
    expect(seats.find((s) => s.name === 'worker')!.edits).toEqual(f.pastTopology.seats[1].edits)
    expect(seats.find((s) => s.name === 'worker')!.brief).toBe('Fit the spectrum. Then plot it.')
  })

  test('D3 Add child offers the definitions the parent\'s grant allows, proposes a unique name, opens the new seat', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    await user.click(within(await screen.findByRole('region', { name: 'Seat analyst_lead' })).getByRole('button', { name: 'Add child' }))
    const choices = await screen.findAllByRole('menuitem')
    expect(choices.map((c) => c.textContent?.trim())).toEqual([expect.stringMatching(/^analyst/)])
    await user.click(choices[0])
    expect(await screen.findByRole('region', { name: 'Seat analyst_1' })).toBeInTheDocument()
    expect(await seatNode('analyst_1')).toBeInTheDocument()
    await user.click(await seatNode('analyst_lead'))
    await user.click(within(await screen.findByRole('region', { name: 'Seat analyst_lead' })).getByRole('button', { name: 'Add child' }))
    await user.click((await screen.findAllByRole('menuitem'))[0])
    expect(await screen.findByRole('region', { name: 'Seat analyst_2' })).toBeInTheDocument()
    await user.click(button('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    const seats = (posted('/api/design/check').topology as Topology).seats
    expect(seats.filter((s) => s.parent === 'analyst_lead').map((s) => [s.name, s.definition])).toEqual([['analyst_1', 'analyst'], ['analyst_2', 'analyst']])
    expect(seats.find((s) => s.name === 'analyst_1')).toEqual({ name: 'analyst_1', definition: 'analyst', parent: 'analyst_lead', human: false, brief: null, edits: {} })
  })

  test('D3 Add child under a seat on its template\'s grant offers each definition the template allows', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('reviewer'))
    await user.click(within(await screen.findByRole('region', { name: 'Seat reviewer' })).getByRole('button', { name: 'Add child' }))
    const choices = await screen.findAllByRole('menuitem')
    expect(choices.map((c) => c.textContent?.trim().split(/\s/)[0])).toEqual(['analyst', 'librarian_io', 'reviewer'])
  })

  test('D3 Remove seat removes it and hands its children to its parent; the root has none', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('librarian_io'))
    await user.click(within(await screen.findByRole('region', { name: 'Seat librarian_io' })).getByRole('button', { name: 'Remove seat' }))
    await noSeat('librarian_io')
    await user.click(await seatNode('reviewer'))
    expect(within(await screen.findByRole('region', { name: 'Seat reviewer' })).queryByRole('button', { name: 'Remove seat' })).not.toBeInTheDocument()
  })

  test('D4 Check posts request, topology and channel; a problem is listed, badged and opens its seat', async () => {
    server.use(http.post('*/api/design/check', () => HttpResponse.json([{ path: '/topology/seats/2/edits/model', message: 'unknown member' }])))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    expect(posted('/api/design/check')).toEqual({
      request: { question: 'Is the line broadened?', context: null, constraints: [] },
      topology: f.defaultTopology,
      channel: 'ui',
    })
    const problems = await screen.findByRole('region', { name: 'Problems' })
    const item = within(problems).getByRole('button', { name: /unknown member/ })
    expect(item).toHaveTextContent('/topology/seats/2/edits/model')
    expect(await seatNode('analyst_lead')).toHaveAccessibleName('analyst_lead, 1 problem')
    await user.click(item)
    expect(await screen.findByRole('region', { name: 'Seat analyst_lead' })).toBeInTheDocument()
  })

  test('D4 the request\'s context and constraints are sent as the request model holds them', async () => {
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.type(screen.getByRole('textbox', { name: 'Context' }), 'Use the 2024 data.')
    await user.type(screen.getByRole('textbox', { name: 'Constraints' }), 'IXPE only{Enter}Under $20')
    await user.click(button('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    expect(posted('/api/design/check').request).toEqual({
      question: 'Is the line broadened?', context: 'Use the 2024 data.', constraints: ['IXPE only', 'Under $20'],
    })
  })

  test('D4 a clean check says so', async () => {
    const { user } = renderAt('/new')
    await seatNode('reviewer')
    await user.click(button('Check'))
    expect(await screen.findByText('No problems found')).toBeInTheDocument()
  })

  test('D5 Load from a past run takes its team and question', async () => {
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    await user.click(button(/Load/))
    await user.click(await screen.findByRole('menuitem', { name: /from a past run/i }))
    await user.click(await screen.findByRole('menuitem', { name: new RegExp(f.runById('r-done').question!) }))
    await waitFor(() => expect(requestsTo('GET', '/api/design/runs/r-done/topology')).toHaveLength(1))
    await noSeat('analyst_lead')
    expect(await seatNode('worker')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Question' })).toHaveValue(f.runById('r-done').question)
  })

  test('D5 Load the default team back', async () => {
    const { user } = renderAt('/new')
    await seatNode('reviewer')
    await user.click(button(/Load/))
    await user.click(await screen.findByRole('menuitem', { name: /from a past run/i }))
    await user.click(await screen.findByRole('menuitem', { name: new RegExp(f.runById('r-done').question!) }))
    await seatNode('worker')
    await user.click(button(/Load/))
    await user.click(await screen.findByRole('menuitem', { name: /default team/i }))
    expect(await seatNode('analyst_lead')).toBeInTheDocument()
  })

  test('D5 Load from a file: a valid file loads; bad JSON and an unknown schema_version are refused', async () => {
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    const input = () => screen.getByLabelText('Topology file')
    await user.upload(input(), new File(['{not json'], 't.json', { type: 'application/json' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/could not be read as JSON/i)
    await user.upload(input(), new File([JSON.stringify({ ...f.pastTopology, schema_version: 2 })], 't.json', { type: 'application/json' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/schema_version 2/)
    await user.upload(input(), new File([JSON.stringify(f.pastTopology)], 't.json', { type: 'application/json' }))
    await noSeat('analyst_lead')
    expect(await seatNode('worker')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  test('D6 Save downloads the topology as JSON, what Load reads back', async () => {
    const blobs: Blob[] = []
    URL.createObjectURL = vi.fn((b: Blob) => { blobs.push(b); return 'blob:topology' }) as typeof URL.createObjectURL
    URL.revokeObjectURL = vi.fn()
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    await user.click(button(/Save/))
    await waitFor(() => expect(blobs).toHaveLength(1))
    expect(JSON.parse(await blobs[0].text())).toEqual(f.defaultTopology)
  })

  test('D7 Launch checks, then posts the run and opens it', async () => {
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    await waitFor(() => expect(location()).toBe('/runs/r-new'))
    expect(requestsTo('POST', '/api/design/check')).toHaveLength(1)
    expect(posted('/api/runs')).toMatchObject({
      request: { question: 'Is the line broadened?' }, topology: f.defaultTopology, channel: 'ui',
    })
  })

  test('D7 a check with problems stops the launch', async () => {
    server.use(http.post('*/api/design/check', () => HttpResponse.json([{ path: '/request/question', message: 'too short' }])))
    const { user } = renderAt('/new')
    await typeQuestion(user, 'q')
    await user.click(button('Launch'))
    expect(await within(await screen.findByRole('region', { name: 'Problems' })).findByText('too short')).toBeInTheDocument()
    expect(requestsTo('POST', '/api/runs')).toHaveLength(0)
    expect(location()).toBe('/new')
  })

  test('D7 a running duplicate blocks with "Open it"', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'running', run_id: 'r-live', run_state: 'running' }, { status: 409 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).queryByRole('button', { name: 'Resume it' })).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Open it' }))
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  test('D7 "Launch as new run" posts again with new_id', async () => {
    let calls = 0
    server.use(http.post('*/api/runs', () => (++calls === 1
      ? HttpResponse.json({ duplicate: 'finished', run_id: 'r-done', run_state: 'finished' }, { status: 409 })
      : HttpResponse.json({ run_id: 'r-new2' }, { status: 201 }))))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).queryByRole('button', { name: 'Resume it' })).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Launch as new run' }))
    await waitFor(() => expect(location()).toBe('/runs/r-new2'))
    expect(posted('/api/runs', 1)).toMatchObject({ new_id: true })
  })

  test('D7 a duplicate whose run_state is stopped, failed or died offers "Resume it"', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'finished', run_id: 'r-stopped', run_state: 'stopped' }, { status: 409 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume it' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-stopped/resume')).toHaveLength(1))
    await waitFor(() => expect(location()).toBe('/runs/r-stopped'))
  })

  test('D7 Cancel closes the duplicate popover and stays', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'running', run_id: 'r-live', run_state: 'running' }, { status: 409 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(location()).toBe('/new')
  })

  test('D7 a refused launch lists its problems as Check does', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ problems: [{ path: '/topology/seats/0', message: 'refused at launch' }] }, { status: 422 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(button('Launch'))
    expect(await within(await screen.findByRole('region', { name: 'Problems' })).findByText('refused at launch')).toBeInTheDocument()
    expect(location()).toBe('/new')
  })
})

describe('row D — main\'s ruling D3: a rename carries its children', () => {
  test('D3 renaming a seat renames its children\'s parent', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('reviewer'))
    const form = await screen.findByRole('region', { name: 'Seat reviewer' })
    const name = within(form).getByRole('textbox', { name: /^name/i })
    await user.clear(name)
    await user.type(name, 'rev')
    await user.click(button('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    const seats = (posted('/api/design/check').topology as Topology).seats
    expect(seats.map((s) => [s.name, s.parent])).toEqual([['rev', null], ['librarian_io', 'rev'], ['analyst_lead', 'rev']])
  })
})

describe('row E2 of ui_e2e — main\'s ruling F2: a launch answered 500', () => {
  test('F2 a launch answered 500 shows its reason and refetches the runs list at once', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json(
      { reason: 'the backend (pid 7) held no run lock within 1 s; it may still be starting' }, { status: 500 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await waitFor(() => expect(requestsTo('GET', '/api/runs')).toHaveLength(1))
    await user.click(button('Launch'))
    expect(await screen.findByText(/held no run lock/)).toBeInTheDocument()
    // the list is asked again now, not at its next 10 s refetch: a run that did start shows at once
    await waitFor(() => expect(requestsTo('GET', '/api/runs')).toHaveLength(2))
    expect(location()).toBe('/new')
  })
})
