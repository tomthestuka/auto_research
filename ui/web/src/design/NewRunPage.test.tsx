// Row D: the new-run page (D1–D7). Driven through the app at /new; the server mocked at the network edge.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { xtest } from '@/test/xfail'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'

const map = () => screen.findByRole('region', { name: 'Team map' })
const seatNode = async (name: string) => within(await map()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
const launch = () => screen.getByRole('button', { name: 'Launch' })
const location = () => screen.getByTestId('location').textContent

async function typeQuestion(user: ReturnType<typeof renderAt>['user'], text = 'Is the line broadened?') {
  await user.type(await screen.findByRole('textbox', { name: /question/i }), text)
}

describe('row D — new run', () => {
  xtest('D1 opens on the default team with an empty question; Launch waits for a question', async () => {
    const { user } = renderAt('/new')
    for (const seat of ['reviewer', 'librarian_io', 'analyst_lead']) expect(await seatNode(seat)).toBeInTheDocument()
    expect(await screen.findByRole('textbox', { name: /question/i })).toHaveValue('')
    expect(launch()).toBeDisabled()
    await typeQuestion(user)
    expect(launch()).toBeEnabled()
  })

  xtest('D1 dashed "may spawn" from each seat\'s grant, the seat\'s edits over its template', async () => {
    renderAt('/new')
    const m = await map()
    expect(await within(m).findByRole('note', { name: 'analyst_lead may spawn analyst' })).toBeInTheDocument()
    expect(within(m).queryByRole('note', { name: 'analyst_lead may spawn reviewer' })).not.toBeInTheDocument()
    expect(within(m).getByRole('note', { name: 'librarian_io may spawn reviewer' })).toBeInTheDocument()
  })

  xtest('D2 a seat opens its form; an edit clears the last check', async () => {
    server.use(http.post('*/api/design/check', () => HttpResponse.json([{ path: '/topology/seats/1/edits/model', message: 'unknown member' }])))
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    const form = await screen.findByRole('region', { name: 'Seat analyst_lead' })
    const brief = within(form).getByRole('textbox', { name: /brief/i })
    expect(brief).toHaveValue('You coordinate the analysis.')
    await user.click(screen.getByRole('button', { name: 'Check' }))
    expect(await screen.findByText('unknown member')).toBeInTheDocument()
    await user.type(brief, ' Be brief.')
    await waitFor(() => expect(screen.queryByText('unknown member')).not.toBeInTheDocument())
  })

  xtest('D3 Add child puts a new seat under the selected one; the posted topology holds it', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    await user.click(screen.getByRole('button', { name: 'Add child' }))
    expect(await seatNode('analyst_1')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Check' }))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    const seats = (requestsTo('POST', '/api/design/check')[0].body as { topology: typeof f.defaultTopology }).topology.seats
    expect(seats.find((s) => s.name === 'analyst_1')).toMatchObject({ definition: 'analyst', parent: 'analyst_lead' })
  })

  xtest('D3 Remove seat removes it; the root cannot be removed', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('librarian_io'))
    await user.click(screen.getByRole('button', { name: 'Remove seat' }))
    await waitFor(async () => expect(within(await map()).queryByRole('button', { name: /^librarian_io\b/ })).not.toBeInTheDocument())
    await user.click(await seatNode('reviewer'))
    expect(screen.getByRole('button', { name: 'Remove seat' })).toBeDisabled()
  })

  xtest('D4 Check posts request, topology and channel; a problem is listed, badged and selects its seat', async () => {
    server.use(http.post('*/api/design/check', () => HttpResponse.json([{ path: '/topology/seats/2/edits/model', message: 'unknown member' }])))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(screen.getByRole('button', { name: 'Check' }))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    expect(requestsTo('POST', '/api/design/check')[0].body).toEqual({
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

  xtest('D4 a clean check says so', async () => {
    const { user } = renderAt('/new')
    await user.click(await screen.findByRole('button', { name: 'Check' }))
    expect(await screen.findByText('No problems found')).toBeInTheDocument()
  })

  xtest('D5 Load from a past run replaces the team', async () => {
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    await user.click(screen.getByRole('button', { name: 'Load' }))
    await user.click(await screen.findByRole('menuitem', { name: /past run/i }))
    await user.click(await screen.findByRole('option', { name: new RegExp(f.runs[2].question) }))
    await waitFor(() => expect(requestsTo('GET', '/api/runs/r-done/topology')).toHaveLength(1))
    await waitFor(async () => expect(within(await map()).queryByRole('button', { name: /^analyst_lead\b/ })).not.toBeInTheDocument())
    expect(await seatNode('reviewer')).toBeInTheDocument()
  })

  xtest('D5 Load from a file: a valid file loads; bad JSON and an unknown schema_version are refused', async () => {
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    const input = () => screen.getByLabelText('Topology file')
    await user.upload(input(), new File(['{not json'], 't.json', { type: 'application/json' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/not valid JSON/i)
    await user.upload(input(), new File([JSON.stringify({ ...f.pastTopology, schema_version: 2 })], 't.json', { type: 'application/json' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/schema_version 2/)
    await user.upload(input(), new File([JSON.stringify(f.pastTopology)], 't.json', { type: 'application/json' }))
    await waitFor(async () => expect(within(await map()).queryByRole('button', { name: /^analyst_lead\b/ })).not.toBeInTheDocument())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  xtest('D6 Save downloads the topology as JSON, what Load reads back', async () => {
    const blobs: Blob[] = []
    URL.createObjectURL = vi.fn((b: Blob) => { blobs.push(b); return 'blob:topology' }) as typeof URL.createObjectURL
    URL.revokeObjectURL = vi.fn()
    const { user } = renderAt('/new')
    await seatNode('analyst_lead')
    await user.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(blobs).toHaveLength(1))
    expect(JSON.parse(await blobs[0].text())).toEqual(f.defaultTopology)
  })

  xtest('D7 Launch posts the run and opens it', async () => {
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(launch())
    await waitFor(() => expect(location()).toBe('/runs/r-new'))
    expect(requestsTo('POST', '/api/runs')[0].body).toMatchObject({
      request: { question: 'Is the line broadened?' }, topology: f.defaultTopology, channel: 'ui',
    })
  })

  xtest('D7 a running duplicate blocks with "Open it"', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'running', run_id: 'r-live' }, { status: 409 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(launch())
    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).queryByRole('button', { name: 'Launch a new run' })).not.toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Open it' }))
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  xtest('D7 a finished duplicate offers a new run, posted with new_id', async () => {
    let calls = 0
    server.use(http.post('*/api/runs', () => (++calls === 1
      ? HttpResponse.json({ duplicate: 'finished', run_id: 'r-done' }, { status: 409 })
      : HttpResponse.json({ run_id: 'r-new2' }, { status: 201 }))))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(launch())
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: 'Launch a new run' }))
    await waitFor(() => expect(location()).toBe('/runs/r-new2'))
    expect(requestsTo('POST', '/api/runs')[1].body).toMatchObject({ new_id: true })
  })

  xtest('D7 Cancel closes the duplicate popover and stays', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'running', run_id: 'r-live' }, { status: 409 })))
    const { user } = renderAt('/new')
    await typeQuestion(user)
    await user.click(launch())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(location()).toBe('/new')
  })

  xtest('D7 a refused launch lists its problems as Check does', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ problems: [{ path: '/request/question', message: 'too short' }] }, { status: 422 })))
    const { user } = renderAt('/new')
    await typeQuestion(user, 'q')
    await user.click(launch())
    expect(await within(await screen.findByRole('region', { name: 'Problems' })).findByText('too short')).toBeInTheDocument()
    expect(location()).toBe('/new')
  })
})
