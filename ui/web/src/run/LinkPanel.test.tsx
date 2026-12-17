// Module ui_launch_nav row K3, beyond LaunchNav.test.tsx: what the link panel reads from the holder's session
// (the author_chain brief), its Review tab, the map's link card and the activity refetch on a `link` update.
import { act, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { openRun, teamMap, unitNode } from '@/test/openRun'
import { server } from '@/test/server'
import * as f from '@/test/fixtures'

const LINK_ID = 'analyst_lead/c1#spec1'
const LINK = { id: LINK_ID, holder: 'analyst_lead', number: 1, tool: 'band_totals', toolkit: 'research_toolkit',
  coder: 'deepseek-flash', colead: 'analyst_lead_l1_colead', status: 'reviewing', cost_usd: 0.25, commit: null,
  call: 'c1', brief_index: 1, last_seq: 51,
  submissions: [
    { n: 1, gate: 'rejected', failing: ['tests'], review: null, issues: [] },
    { n: 2, gate: 'passed', failing: [], review: 'rejected', issues: ['The band edges are not checked.'] },
  ] }
const COLEAD = { ...f.unitById('analyst_lead_l1_colead'), link: LINK_ID }
const holderSession = (instance: string) => ({
  ...f.session, instance, turns: [{ id: 't1', event: 'turn', entries: [
    { kind: 'tool_call', segments: [], name: 'author_chain', call_id: 'c1', is_error: false, brief: null, title: null,
      arguments: { links: [
        { proposed_tool_name: 'other_tool', science_context: 'Not this one.', expected_behavior: 'Nothing.' },
        { proposed_tool_name: 'band_totals', science_context: 'Counts per band.', expected_behavior: 'Sum the counts in each energy band.' },
      ] } },
  ] }],
})
const linkRoute = (runId: string) => http.get(`*/api/runs/${runId}/links/:link/activity`, () => HttpResponse.json({ link: LINK_ID, entries: [] }))

describe('row K3 — the link panel and its node', () => {
  test('K3 the Brief tab shows the holder\'s author_chain item for this link, from its own session', async () => {
    server.use(http.get('*/api/runs/r-live/units/analyst_lead/session', () => HttpResponse.json(holderSession('analyst_lead'))), linkRoute('r-live'))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(await within(panel).findByText('Sum the counts in each energy band.')).toBeInTheDocument()
    expect(within(panel).queryByText('Not this one.')).not.toBeInTheDocument()
  })

  test('the Brief tab reads the item at the link\'s brief_index of the call that filed it, not the first call naming its tool', async () => {
    const twoCalls = { ...holderSession('analyst_lead'), turns: [{ id: 't1', event: 'turn', entries: [
      { kind: 'tool_call', segments: [], name: 'author_chain', call_id: 'c1', is_error: false, brief: null, title: null,
        arguments: { links: [
          { proposed_tool_name: 'band_totals', science_context: 'The first call\'s earlier brief.', expected_behavior: 'Earlier.' },
          { proposed_tool_name: 'band_totals', science_context: 'Counts per band.', expected_behavior: 'Sum the counts in each energy band.' },
        ] } },
      { kind: 'tool_call', segments: [], name: 'author_chain', call_id: 'c2', is_error: false, brief: null, title: null,
        arguments: { links: [{ proposed_tool_name: 'band_totals', science_context: 'The second call.', expected_behavior: 'Later.' }] } },
    ] }] }
    server.use(http.get('*/api/runs/r-live/units/analyst_lead/session', () => HttpResponse.json(twoCalls)), linkRoute('r-live'))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(await within(panel).findByText('Sum the counts in each energy band.')).toBeInTheDocument()
    expect(within(panel).queryByText('Earlier.')).not.toBeInTheDocument()
    expect(within(panel).queryByText('Later.')).not.toBeInTheDocument()
    conn.send('link', 301, { ...LINK, call: 'c2', brief_index: 0 })
    expect(await within(panel).findByText('Later.')).toBeInTheDocument()
  })

  test('the Brief tab of a link no filing names says so, though a call briefs a tool of its name', async () => {
    server.use(http.get('*/api/runs/r-live/units/analyst_lead/session', () => HttpResponse.json(holderSession('analyst_lead'))), linkRoute('r-live'))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, { ...LINK, call: null, brief_index: null })
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(await within(panel).findByText(/author_chain call for this link is not in its session/)).toBeInTheDocument()
    expect(within(panel).queryByText('Sum the counts in each energy band.')).not.toBeInTheDocument()
  })

  test('K3 a holder session with no author_chain call for the link says so and shows the link line', async () => {
    server.use(linkRoute('r-live'))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(await within(panel).findByText(/author_chain call for this link is not in its session/)).toBeInTheDocument()
    expect(within(panel).getByText('deepseek-flash')).toBeInTheDocument()
  })

  test('K3 the Review tab lists each verdict with its issues, and its button opens the co-lead\'s session', async () => {
    server.use(linkRoute('r-live'))
    const { user, conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    await user.click(within(panel).getByRole('tab', { name: 'Review' }))
    const text = within(panel).getByRole('tabpanel')
    expect(text).toHaveTextContent('Submission 1 · not reviewed (the CI rejected it)')
    expect(text).toHaveTextContent(/Submission 2 · rejected/)
    expect(text).toHaveTextContent('The band edges are not checked.')
    await user.click(within(panel).getByRole('button', { name: 'Open analyst_lead_l1_colead' }))
    expect(await screen.findByRole('region', { name: 'Session analyst_lead_l1_colead' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Link 1 band_totals' })).not.toBeInTheDocument()
  })

  test('K3 the Commit tab shows the sha once the link committed', async () => {
    server.use(linkRoute('r-live'))
    const { user, conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    await user.click(within(panel).getByRole('tab', { name: 'Commit' }))
    expect(within(panel).getByRole('tabpanel')).toHaveTextContent(/No commit/)
    conn.send('link', 301, { ...LINK, status: 'committed', commit: 'abc1234' })
    await waitFor(() => expect(within(panel).getByRole('tabpanel')).toHaveTextContent('Committed abc1234'))
  })

  test('K3 the map draws the link as its own card, the co-lead under it, and the legend counts units only', async () => {
    server.use(linkRoute('r-live'))
    const { conn } = await openRun('/runs/r-live')
    conn.send('unit', 299, COLEAD)
    conn.send('link', 300, LINK)
    const card = await within(await teamMap()).findByRole('button', { name: 'link 1 · band_totals, reviewing' })
    expect(card).toHaveClass('border-dashed')
    expect(card).toHaveTextContent('0.25')
    expect(await unitNode('analyst_lead_l1_colead')).toBeInTheDocument()
    const legend = screen.getByRole('list', { name: 'Status legend' })
    const working = f.units.filter((u) => (u.kind === 'unit' || u.kind === 'colead') && u.status === 'working').length
    expect(legend).toHaveTextContent(`Working ${working}`)
  })

})

describe('the coder\'s activity is fetched once, then only what is new', () => {
  const entry = (seq: number, text: string) => ({ seq, at: '2026-12-07T10:05:00Z', kind: 'text', text, tool: null, input: null, result: null, is_error: null })
  const tool = (seq: number, result: string | null) => ({ seq, at: '2026-12-07T10:05:01Z', kind: 'tool', text: null, tool: 'shell', input: 'ls', result, is_error: result === null ? null : false })
  const asked: string[] = []
  const answer = (after: string | null) => {
    if (after === null) return [entry(50, 'Reading the README.'), tool(51, null)]
    return Number(after) < 52 ? [tool(51, 'README.md'), entry(53, 'Writing the tool.')] : []
  }
  async function openCoder() {
    asked.length = 0
    server.use(http.get(`*/api/runs/r-live/links/:link/activity`, ({ request }) => {
      const after = new URL(request.url).searchParams.get('after')
      asked.push(after === null ? '' : `after=${after}`)
      return HttpResponse.json({ link: LINK_ID, entries: answer(after) })
    }))
    const opened = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    opened.conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    await opened.user.click(within(panel).getByRole('tab', { name: 'Coder' }))
    expect(await within(panel).findByText('Reading the README.')).toBeInTheDocument()
    return { ...opened, panel }
  }

  test('opening the Coder tab asks for the lines once, in full', async () => {
    await openCoder()
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(asked).toEqual([''])
  })

  test('a link update that moves last_seq asks only for what came after the last one, and appends it', async () => {
    const { conn, panel } = await openCoder()
    conn.send('link', 301, { ...LINK, last_seq: 53 })
    expect(await within(panel).findByText('Writing the tool.')).toBeInTheDocument()
    expect(asked).toEqual(['', 'after=51'])
    expect(within(panel).getByText('Reading the README.')).toBeInTheDocument()
    expect(within(panel).getAllByRole('button', { name: /^shell\b/ })).toHaveLength(1) // the tool use completed in place
    expect(within(panel).queryByText('no result yet')).not.toBeInTheDocument()
  })

  test('a link update that leaves last_seq where it was asks for nothing', async () => {
    const { conn, panel } = await openCoder()
    conn.send('link', 301, { ...LINK, cost_usd: 0.5, status: 'checking' })
    await waitFor(() => expect(within(panel).getByText('Reading the README.')).toBeInTheDocument())
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    expect(asked).toEqual([''])
  })

  test('a link update that arrives while the whole fetch is in flight is read after it, never lost', async () => {
    let release: () => void = () => {}
    const held = new Promise<void>((resolve) => { release = resolve })
    server.use(http.get(`*/api/runs/r-live/links/:link/activity`, async ({ request }) => {
      const after = new URL(request.url).searchParams.get('after')
      if (after === null) await held
      return HttpResponse.json({ link: LINK_ID, entries: answer(after) })
    }))
    const { user, conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    await user.click(within(panel).getByRole('tab', { name: 'Coder' }))
    conn.send('link', 301, { ...LINK, last_seq: 53 })
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)))
    await act(async () => release())
    expect(await within(panel).findByText('Writing the tool.')).toBeInTheDocument()
    expect(within(panel).getByText('Reading the README.')).toBeInTheDocument()
  })
})
