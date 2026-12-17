// Module announce (the user's ruling 2026-12-17: "make them all announce. replies in each agent's window, and if not
// replying to anything, make it all-announce and let them figure out"). The dock box always tells the whole team
// (POST /announce); a question or report waiting for the human carries a Reply button that opens the asker's panel,
// whose box answers that question by its query id (POST /answer); an agent's panel box with no question of that agent
// open steers it, as before. Words begun for one question never answer another. Supersedes the ui_dock F1 finding.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { conversation, message, openRun } from '@/test/openRun'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'
import { viewport } from '@/test/viewport'

const question = f.conversation[0] // q1, from the reviewer, open
const plain = (text: string) => [{ type: 'plain' as const, text }]
const location = () => screen.getByTestId('location').textContent
const announced = () => requestsTo('POST', '/api/runs/r-live/announce')
const answered = () => requestsTo('POST', '/api/runs/r-live/answer')

beforeEach(() => {
  server.use(http.post('*/api/runs/:runId/announce', () => HttpResponse.json({ ok: true, text: 'announced to 5 agents' })))
})

describe('module announce — the dock tells the team, a reply answers its asker', () => {
  test.fails('N1 with nothing open the dock box announces the words to the team', async () => {
    const { conn, user } = await openRun('/runs/r-live')
    conn.send('conversation', 300, { ...question, open: false })
    await user.type(await message(), 'Use the 2-8 keV band.{Enter}')
    await waitFor(() => expect(announced()[0]?.body).toEqual({ text: 'Use the 2-8 keV band.' }))
    expect(within(await conversation()).queryByText(/Nothing is waiting/)).not.toBeInTheDocument()
  })

  test.fails('N2 with a question open the dock box still announces and answers nothing', async () => {
    const { user } = await openRun('/runs/r-live')
    await within(await conversation()).findByText(/Which energy band/)
    await user.type(await message(), 'Keep going.{Enter}')
    await waitFor(() => expect(announced()).toHaveLength(1))
    expect(answered()).toHaveLength(0)
  })

  test.fails('N3 the dock box says it tells the team', async () => {
    await openRun('/runs/r-live')
    await waitFor(async () => expect(await message()).toHaveAttribute('placeholder', expect.stringMatching(/^Tell the team/)))
  })

  test.fails('N4 a waiting question carries Reply: it opens the asker\'s panel, whose box answers that question', async () => {
    viewport(1440)
    const { user } = await openRun('/runs/r-live')
    const conv = await conversation()
    await user.click(await within(conv).findByRole('button', { name: 'Reply to reviewer' }))
    await waitFor(() => expect(location()).toBe('/runs/r-live?unit=reviewer'))
    const panel = await screen.findByRole('region', { name: 'Session reviewer' })
    const box = within(panel).getByRole('textbox', { name: 'Answer reviewer' })
    await waitFor(() => expect(box).toHaveFocus())
    await user.type(box, '2-8 keV{Enter}')
    await waitFor(() => expect(answered()[0]?.body).toEqual({ query_id: 'q1', text: '2-8 keV' }))
    expect(announced()).toHaveLength(0)
    expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(0)
  })

  test('N5 a panel whose agent has no question open steers it (guard)', async () => {
    // guard: today's steer box, kept through the change
    viewport(1440)
    const { user } = await openRun('/runs/r-live?unit=a1')
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await user.type(within(panel).getByRole('textbox', { name: 'Steer a1' }), 'use 2-8 keV{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/steer')[0]?.body).toEqual({ to: 'a1', text: 'use 2-8 keV' }))
    expect(answered()).toHaveLength(0)
  })

  test.fails('N6 words begun for one question never answer the next one the agent asks', async () => {
    viewport(1440)
    const { conn, user } = await openRun('/runs/r-live?unit=reviewer')
    const panel = await screen.findByRole('region', { name: 'Session reviewer' })
    const box = within(panel).getByRole('textbox', { name: 'Answer reviewer' })
    await user.type(box, '2-8 keV')
    conn.send('conversation', 300, { ...question, open: false })
    conn.send('conversation', 301, { ...question, seq: 301, query_id: 'q2', text: plain('Should the fit free the gain?') })
    await within(await conversation()).findByText(/free the gain/)
    await user.type(box, '{Enter}')
    expect(await within(panel).findByRole('status')).toHaveTextContent(/new question/)
    expect(answered()).toHaveLength(0)
    expect(box).toHaveValue('2-8 keV')
    await user.type(box, '{Enter}')
    await waitFor(() => expect(answered()[0]?.body).toEqual({ query_id: 'q2', text: '2-8 keV' }))
  })

  test('N7 the launch ping carries no Reply: it is answered on the run\'s channel only (guard)', async () => {
    // guard: no Reply button exists today; kept so the new button never offers to answer the ping
    const { conn } = await openRun('/runs/r-live')
    conn.send('conversation', 300, { ...question, open: false })
    conn.send('conversation', 301, { ...question, seq: 301, sender: 'preflight', query_id: 'ping1',
      text: plain("Reply to confirm this run's human-response channel is live.") })
    const conv = await conversation()
    await within(conv).findByText(/confirm this run's human-response channel/)
    expect(within(conv).queryByRole('button', { name: /^Reply to/ })).not.toBeInTheDocument()
  })

  test.fails('N8 an announcement stands in the thread as the human\'s words to the team', async () => {
    const { conn } = await openRun('/runs/r-live')
    conn.send('conversation', 400, { seq: 400, kind: 'notice', sender: 'human', at: '2026-12-07T11:00:00Z', source: 'telegram',
      command: 'announce', to: null, text: plain('Wrap up by noon.'), open: null, query_id: null, version: null })
    const conv = await conversation()
    const words = await within(conv).findByText('Wrap up by noon.')
    expect(words.closest('[data-entry]')).toHaveTextContent(/to the team/)
    expect(words.closest('[data-entry]')).toHaveTextContent(/via Telegram/)
  })
})
