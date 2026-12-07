// Row D, from its review (logs/dev/reviews/ui_web_D.md findings 2, 3, 5, 9): an answer to an older draft is not
// shown and launches nothing; a cleared text stays text; a file whose seats are not objects is refused.
import { screen, waitFor, within } from '@testing-library/react'
import { delay, http, HttpResponse } from 'msw'
import { xtest } from '@/test/xfail'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'

const question = () => screen.findByRole('textbox', { name: 'Question' })
const map = () => screen.findByRole('region', { name: 'Team map' })

describe('row D — answers to an older draft', () => {
  test('a check answered after an edit is not shown', async () => {
    server.use(http.post('*/api/design/check', async () => {
      await delay(300)
      return HttpResponse.json([{ path: '/topology/seats/2/edits/model', message: 'unknown member' }])
    }))
    const { user } = renderAt('/new')
    await within(await map()).findByRole('button', { name: /^analyst_lead\b/ })
    await user.click(screen.getByRole('button', { name: 'Check' }))
    await user.type(await question(), 'Q')
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    await new Promise((r) => setTimeout(r, 450))
    expect(screen.queryByText('unknown member')).not.toBeInTheDocument()
    expect(within(await map()).getByRole('button', { name: /^analyst_lead\b/ })).toHaveAccessibleName('analyst_lead')
  })

  test('an edit while Launch checks launches nothing; the person is told to launch again', async () => {
    server.use(http.post('*/api/design/check', async () => {
      await delay(300)
      return HttpResponse.json([])
    }))
    const { user } = renderAt('/new')
    await user.type(await question(), 'Q')
    await user.click(screen.getByRole('button', { name: 'Launch' }))
    await user.type(await question(), 'Z')
    expect(await screen.findByText(/changed while it was checked/)).toBeInTheDocument()
    expect(requestsTo('POST', '/api/design/check')[0].body).toMatchObject({ request: { question: 'Q' } })
    expect(requestsTo('POST', '/api/runs')).toHaveLength(0)
    expect(screen.getByTestId('location').textContent).toBe('/new')
  })

  test('a launch refusal answered after an edit is not listed', async () => {
    server.use(http.post('*/api/runs', async () => {
      await delay(300)
      return HttpResponse.json({ problems: [{ path: '/topology/seats/0', message: 'refused at launch' }] }, { status: 422 })
    }))
    const { user } = renderAt('/new')
    await user.type(await question(), 'Q')
    await user.click(screen.getByRole('button', { name: 'Launch' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs')).toHaveLength(1))
    await user.type(await question(), 'Z')
    await new Promise((r) => setTimeout(r, 450))
    expect(screen.queryByText('refused at launch')).not.toBeInTheDocument()
  })
})

describe('row D — the seat form and files', () => {
  // main's ruling (2026-12-07): the brief's schema says "null for none" and SeatSpec refuses a blank brief, so an
  // emptied brief means no brief; name and parent stay '' (the check refuses those).
  xtest('a cleared brief stays a text box and is sent as null (no brief)', async () => {
    const { user } = renderAt('/new')
    await user.click(await within(await map()).findByRole('button', { name: /^analyst_lead\b/ }))
    const form = await screen.findByRole('region', { name: 'Seat analyst_lead' })
    await user.clear(within(form).getByRole('textbox', { name: /brief/i }))
    expect(within(form).getByRole('textbox', { name: /brief/i })).toHaveValue('')
    await user.click(screen.getByRole('button', { name: 'Check' }))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
    const sent = (requestsTo('POST', '/api/design/check')[0].body as { topology: typeof f.defaultTopology }).topology.seats[2]
    expect(sent).toEqual({ ...f.defaultTopology.seats[2], brief: null })
  })

  test('a file whose seats are not all objects is refused', async () => {
    const { user } = renderAt('/new')
    await within(await map()).findByRole('button', { name: /^analyst_lead\b/ })
    await user.upload(screen.getByLabelText('Topology file'), new File([JSON.stringify({ ...f.pastTopology, seats: [null] })], 't.json', { type: 'application/json' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/seat 0 is not an object/)
    expect(await within(await map()).findByRole('button', { name: /^analyst_lead\b/ })).toBeInTheDocument()
  })
})
