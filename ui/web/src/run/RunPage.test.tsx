// Row R: the run page (R1–R8). Driven through the app at /runs/<id>; the stream sends the server's snapshot.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { xtest } from '@/test/xfail'
import { renderAt } from '@/test/render'
import { requestsTo, server } from '@/test/server'
import { openConnections } from '@/test/stream'
import * as f from '@/test/fixtures'
import type { RunSummary } from '@/types/api'

async function open(path: string, run: RunSummary = f.runs[0]) {
  const view = renderAt(path)
  await waitFor(() => expect(openConnections(run.run_id)).toHaveLength(1))
  const conn = openConnections(run.run_id)[0]
  let seq = 0
  conn.send('run', ++seq, run)
  for (const u of f.units) conn.send('unit', ++seq, u)
  for (const c of f.conversation) conn.send('conversation', c.seq + 100, c)
  return { ...view, conn }
}

const map = () => screen.findByRole('region', { name: 'Team map' })
const unitNode = async (name: string) => within(await map()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
const sessionGets = (instance: string) => requestsTo('GET', `/api/runs/r-live/units/${instance}/session`)

describe('row R — run view', () => {
  xtest('R1 the instance tree with status, cost and who stopped a unit', async () => {
    await open('/runs/r-live')
    for (const u of f.units) expect(await unitNode(u.instance)).toHaveAttribute('data-status', u.status)
    expect(await unitNode('a2')).toHaveTextContent('stopped by analyst_lead')
    expect(await unitNode('a1')).toHaveTextContent('$0.42')
  })

  xtest('R1 a spawned unit appears live; a status change redraws its node', async () => {
    const { conn } = await open('/runs/r-live')
    await unitNode('a1')
    conn.send('unit', 50, { ...f.units[3], instance: 'a3', status: 'not_started' })
    conn.send('unit', 51, { ...f.units[3], status: 'filed' })
    expect(await unitNode('a3')).toHaveAttribute('data-status', 'not_started')
    await waitFor(async () => expect(await unitNode('a1')).toHaveAttribute('data-status', 'filed'))
  })

  xtest('R2 a click opens the unit\'s session; the selection is in the URL', async () => {
    const { user } = await open('/runs/r-live')
    await user.click(await unitNode('a1'))
    expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/runs/r-live?unit=a1')
  })

  xtest('R2 activity for the open unit refetches its session; others do not', async () => {
    const { conn } = await open('/runs/r-live?unit=a1')
    await screen.findByRole('region', { name: 'Session a1' })
    await waitFor(() => expect(sessionGets('a1')).toHaveLength(1))
    conn.send('activity', 60, { instance: 'a2' })
    conn.send('activity', 61, { instance: 'a1' })
    await waitFor(() => expect(sessionGets('a1')).toHaveLength(2))
    expect(sessionGets('a2')).toHaveLength(0)
  })

  xtest('R3 the session shows the turn in order; a tool result opens on demand', async () => {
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
  })

  xtest('R4 "Steer <agent>" posts to that unit and shows the reply', async () => {
    const { user } = await open('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'use 2-8 keV')
    await user.click(within(panel).getByRole('button', { name: 'Send steer' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(1))
    expect(requestsTo('POST', '/api/runs/r-live/steer')[0].body).toEqual({ to: 'a1', text: 'use 2-8 keV' })
    expect(await within(panel).findByText('steer delivered')).toBeInTheDocument()
  })

  xtest('R4 steering is off for a unit the server marks unsteerable', async () => {
    await open('/runs/r-live?unit=a2')
    const panel = await screen.findByRole('region', { name: 'Session a2' })
    expect(within(panel).getByRole('textbox', { name: 'Steer a2' })).toBeDisabled()
    expect(within(panel).getByRole('button', { name: 'Send steer' })).toBeDisabled()
  })

  xtest('R4 steering is off when the run has finished', async () => {
    await open('/runs/r-done?unit=a1', f.runs[2])
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toBeDisabled()
  })

  xtest('R5 the conversation in order, boxes drawn, a reply\'s source named', async () => {
    await open('/runs/r-live')
    const conv = await screen.findByRole('region', { name: 'Conversation' })
    await within(conv).findByText(/now try 2-8 keV/)
    const text = conv.textContent ?? ''
    expect(text.indexOf('Which energy band')).toBeLessThan(text.indexOf('The width is'))
    expect(text.indexOf('The width is')).toBeLessThan(text.indexOf('now try 2-8 keV'))
    expect(conv.querySelector('[data-box="evidence"]')).toHaveTextContent('0.21')
    expect(conv).toHaveTextContent(/telegram/i)
  })

  xtest('R5 an open question on an attended run is answered from the page', async () => {
    const { user } = await open('/runs/r-live')
    const conv = await screen.findByRole('region', { name: 'Conversation' })
    await user.type(await within(conv).findByRole('textbox', { name: 'Answer' }), 'Use 2-8 keV.')
    await user.click(within(conv).getByRole('button', { name: 'Send answer' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/answer')).toHaveLength(1))
    expect(requestsTo('POST', '/api/runs/r-live/answer')[0].body).toEqual({ query_id: 'q1', text: 'Use 2-8 keV.' })
  })

  xtest('R5 a refused answer shows its reason', async () => {
    server.use(http.post('*/api/runs/:runId/answer', () => HttpResponse.json({ detail: 'the question is no longer open' }, { status: 409 })))
    const { user } = await open('/runs/r-live')
    const conv = await screen.findByRole('region', { name: 'Conversation' })
    await user.type(await within(conv).findByRole('textbox', { name: 'Answer' }), 'late')
    await user.click(within(conv).getByRole('button', { name: 'Send answer' }))
    expect(await within(conv).findByRole('alert')).toHaveTextContent('the question is no longer open')
  })

  xtest('R5 an unattended run has no answer box', async () => {
    await open('/runs/r-done', f.runs[2])
    const conv = await screen.findByRole('region', { name: 'Conversation' })
    await within(conv).findByText(/Which energy band/)
    expect(within(conv).queryByRole('textbox', { name: 'Answer' })).not.toBeInTheDocument()
  })

  xtest('R6 /status asks and shows the answer', async () => {
    const { user } = await open('/runs/r-live')
    await user.type(await screen.findByRole('textbox', { name: 'Status question' }), 'Where are we?')
    await user.click(screen.getByRole('button', { name: 'Ask status' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/status')[0]?.body).toEqual({ question: 'Where are we?' }))
    expect(await screen.findByText('All units working.')).toBeInTheDocument()
  })

  xtest('R6 /stop asks first; Cancel sends nothing, Stop sends and shows the ack', async () => {
    const { user } = await open('/runs/r-live')
    await user.click(await screen.findByRole('button', { name: 'Stop run' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
    expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Stop run' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(1))
    expect(await screen.findByText('stop acknowledged')).toBeInTheDocument()
  })

  xtest('R7 Resume only when the server marks the run resumable, behind a confirmation', async () => {
    const live = await open('/runs/r-live')
    await unitNode('a1')
    expect(screen.queryByRole('button', { name: 'Resume run' })).not.toBeInTheDocument()
    live.unmount()
    const { user } = await open('/runs/r-stopped', f.runs[1])
    await user.click(await screen.findByRole('button', { name: 'Resume run' }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-stopped/resume')).toHaveLength(1))
    expect(await screen.findByText('resuming')).toBeInTheDocument()
  })

  xtest('R8 Report opens the latest version; none before the first report', async () => {
    const done = await open('/runs/r-done', f.runs[2])
    const link = await screen.findByRole('link', { name: 'Report' })
    expect(link).toHaveAttribute('href', `${window.location.origin}/api/runs/r-done/reports/2/report.html`)
    expect(link).toHaveAttribute('target', '_blank')
    done.unmount()
    await open('/runs/r-stopped', f.runs[1])
    await unitNode('a1')
    expect(screen.queryByRole('link', { name: 'Report' })).not.toBeInTheDocument()
  })
})

