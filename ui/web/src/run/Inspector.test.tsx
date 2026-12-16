// Row I of module ui_attention: the unit level lives in a floating inspector opened by selection (the Figma /
// tldraw pattern): over the canvas's right part, one at a time, Escape or "Close session" closes it. Its header
// (name, status, time in state, cost, model), its tabs Activity (humanized: tool calls collapsed under their short
// names), Brief (the task's brief rendered, raw behind a toggle) and Details (definition, parent, instance, turns,
// system prompt), and its own "Steer <name>" box whose acknowledgement shows there, never in the thread.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { conversation, openRun, teamMap, unitNode } from '@/test/openRun'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'
import { openConnections } from '@/test/stream'
import { viewport } from '@/test/viewport'

const location = () => screen.getByTestId('location').textContent
const inspector = (instance: string) => screen.findByRole('region', { name: `Session ${instance}` })

describe('row I — the floating inspector', () => {
  test('I1 a click opens the inspector in a pane beside the map; the thread stays beside it', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the panel is a pane beside the map and the dock, below it in the dock's place
    const { user } = await openRun('/runs/r-live')
    await user.click(await unitNode('a1'))
    const map = await teamMap()
    expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
    expect(within(map).queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument()
    expect(location()).toBe('/runs/r-live?unit=a1')
    expect(await conversation()).toBeInTheDocument()
  })

  test('I1 Escape closes it, and so does "Close session"', async () => {
    viewport(1440) // from xl the control is "Close session"; below it, "Back to conversation" (row N1)
    const { user } = await openRun('/runs/r-live?unit=a1')
    await inspector('a1')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
    expect(screen.queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument()
    await user.click(await unitNode('a1'))
    await user.click(within(await inspector('a1')).getByRole('button', { name: 'Close session' }))
    await waitFor(() => expect(location()).toBe('/runs/r-live'))
  })

  // a guard: the side panel held one session too; the floating inspector must keep it so
  test('I1 one at a time: another node replaces it', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    await inspector('a1')
    await user.click(await unitNode('analyst_lead'))
    expect(await inspector('analyst_lead')).toBeInTheDocument()
    expect(screen.getAllByRole('region', { name: /^Session / })).toHaveLength(1)
  })

  test('I2 the header: name, status, time in state, cost, model', async () => {
    await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    expect(within(panel).getByRole('heading', { name: 'a1' })).toBeInTheDocument()
    await waitFor(() => expect(panel).toHaveTextContent(/for 4m\b/))
    expect(panel).toHaveTextContent(/working/i)
    expect(panel).toHaveTextContent('$0.42')
    expect(panel).toHaveTextContent('analyst/m')
  })

  // added after the code (review F1): the stopped exemption had no test that could fail
  test('I2 a stopped unit shows no time in state', async () => {
    await openRun('/runs/r-live?unit=a2')
    const panel = await inspector('a2')
    await waitFor(() => expect(panel).toHaveTextContent('stopped by analyst_lead'))
    expect(panel).not.toHaveTextContent(/for \d+[smhd]/)
  })

  test('I3 Activity first: model text as markdown, tool calls collapsed under their short names, no system prompt', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    const tabs = within(panel).getByRole('tablist')
    expect(within(tabs).getAllByRole('tab').map((t) => t.textContent?.trim())).toEqual(['Activity', 'Brief', 'Details'])
    expect(within(tabs).getByRole('tab', { name: 'Activity' })).toHaveAttribute('aria-selected', 'true')
    const activity = within(panel).getByRole('tabpanel')
    await within(activity).findByText('fit')
    expect(within(activity).getByText('fit').tagName).toBe('STRONG')
    expect(activity).not.toHaveTextContent('You are an analyst.')
    const call = within(activity).getByRole('button', { name: /^run_fit\b/ })
    expect(call).toHaveAttribute('aria-expanded', 'false')
    expect(within(activity).queryByText('fit converged, chi2 1.02')).not.toBeInTheDocument()
    await user.click(call)
    expect(within(activity).getByText('fit converged, chi2 1.02')).toBeInTheDocument()
    expect(within(activity).getByText(/gauss/)).toBeInTheDocument()
    expect(activity.querySelector('[data-box="evidence"]')).toHaveTextContent('0.21')
    // the task stands in Activity as one line that opens the Brief tab
    await user.click(within(activity).getByRole('button', { name: /Brief received/ }))
    expect(within(tabs).getByRole('tab', { name: 'Brief' })).toHaveAttribute('aria-selected', 'true')
  })

  // added after the code (review F3): Activity stays mounted behind the other tabs
  test('I3 a call opened in Activity stays open across a tab switch', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    await user.click(await within(panel).findByRole('button', { name: /^run_fit\b/ }))
    await user.click(within(panel).getByRole('tab', { name: 'Details' }))
    expect(within(panel).getAllByRole('tabpanel')).toHaveLength(1)
    expect(within(panel).getByText('fit converged, chi2 1.02')).not.toBeVisible()
    await user.click(within(panel).getByRole('tab', { name: 'Activity' }))
    expect(within(panel).getByRole('button', { name: /^run_fit\b/ })).toHaveAttribute('aria-expanded', 'true')
    expect(within(panel).getByText('fit converged, chi2 1.02')).toBeVisible()
  })

  test('I4 Brief: the task\'s brief rendered; the text as sent behind "Show raw"', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    await user.click(within(panel).getByRole('tab', { name: 'Brief' }))
    const brief = within(panel).getByRole('tabpanel')
    expect(await within(brief).findByText('line')).toHaveProperty('tagName', 'STRONG')
    expect(brief).not.toHaveTextContent('brief_receipt')
    const raw = within(brief).getByRole('button', { name: 'Show raw' })
    expect(raw).toHaveAttribute('aria-pressed', 'false')
    await user.click(raw)
    expect(brief).toHaveTextContent('"brief_receipt": "a1:i1"')
  })

  test('I5 Details: definition, parent, instance, turns, and the system prompt collapsed', async () => {
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    await user.click(within(panel).getByRole('tab', { name: 'Details' }))
    const details = within(panel).getByRole('tabpanel')
    await waitFor(() => expect(details).toHaveTextContent('brief/1'))
    expect(details).toHaveTextContent('analyst')
    expect(details).toHaveTextContent('analyst_lead')
    const prompt = within(details).getByRole('button', { name: /System prompt/ })
    expect(prompt).toHaveAttribute('aria-expanded', 'false')
    expect(details).not.toHaveTextContent('You are an analyst.')
    await user.click(prompt)
    expect(details).toHaveTextContent('You are an analyst.')
  })

  test('I6 a steer\'s acknowledgement shows under its box, not in the thread', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the panel is a pane beside the map and the dock, below it in the dock's place
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'use 2-8 keV{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/steer')[0]?.body).toEqual({ to: 'a1', text: 'use 2-8 keV' }))
    expect(await within(panel).findByRole('status')).toHaveTextContent('steer delivered')
    expect(within(await conversation()).queryByText('steer delivered')).not.toBeInTheDocument()
    expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('')
  })

  test('I6 a refused steer says why under its box and keeps the words', async () => {
    server.use(http.post('*/api/runs/:runId/steer', () => HttpResponse.json({ ok: false, text: 'a1 cannot be steered now' }, { status: 409 })))
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await inspector('a1')
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'use 2-8 keV{Enter}')
    expect(await within(panel).findByRole('status')).toHaveTextContent('a1 cannot be steered now')
    expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('use 2-8 keV')
  })

  test('I7 the overseer opens in the same inspector', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.click(within(await screen.findByRole('region', { name: 'Overseer' })).getByRole('button'))
    expect(await screen.findByRole('region', { name: 'Session overseer' })).toBeInTheDocument()
    expect(within(await inspector('overseer')).getByRole('textbox', { name: 'Steer overseer' })).toBeDisabled()
  })
})

test('I fixture guard: the session fixture holds a task with a brief and a tool call with a title (row SV)', () => {
  const entries = f.session.turns![0].entries!
  expect(entries.some((e) => e.kind === 'user' && e.brief)).toBe(true)
  expect(entries.some((e) => e.kind === 'tool_call' && e.title === 'run_fit')).toBe(true)
})

describe('module ui_attention — added after the code (review ui_attention_D finding 1)', () => {
  test('an Escape typed in the thread\'s Message box is the box\'s: the inspector stays', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the panel is a pane beside the map and the dock, below it in the dock's place
    const { user } = await openRun('/runs/r-live?unit=a1')
    await inspector('a1')
    await user.type(await screen.findByRole('textbox', { name: 'Message' }), 'later{Escape}')
    expect(location()).toBe('/runs/r-live?unit=a1')
    expect(screen.getByRole('region', { name: 'Session a1' })).toBeInTheDocument()
  })
})

describe('module ui_attention — added after the code (review ui_attention.md finding 1)', () => {
  test('words left in one run\'s steer box never appear in another run\'s box for a unit of the same name', async () => {
    const B = { ...f.runById('r-live'), id: 'r-b', question: 'Second running run' }
    server.use(
      http.get('*/api/runs', () => HttpResponse.json([...f.runs, B])),
      http.get('*/api/runs/r-b', () => HttpResponse.json(B)),
    )
    const { user } = await openRun('/runs/r-live?unit=a1')
    await user.type(within(await inspector('a1')).getByRole('textbox', { name: 'Steer a1' }), 'half typed for A')
    await user.click(await screen.findByRole('link', { name: /Second running run/ }))
    await waitFor(() => expect(openConnections('r-b')).toHaveLength(1))
    const b = openConnections('r-b')[0]
    b.send('run', 1, { state: 'running', cost_usd: 1 })
    for (const [i, u] of f.units.entries()) b.send('unit', 2 + i, u)
    await user.click(await unitNode('a1'))
    expect(within(await inspector('a1')).getByRole('textbox', { name: 'Steer a1' })).toHaveValue('')
  })
})
