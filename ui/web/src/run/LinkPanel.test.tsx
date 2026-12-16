// Module ui_launch_nav row K3, beyond LaunchNav.test.tsx: what the link panel reads from the holder's session
// (the author_chain brief), its Review tab, the map's link card and the activity refetch on a `link` update.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { conversation, openRun, teamMap, unitNode } from '@/test/openRun'
import { requestsTo, server } from '@/test/server'
import * as f from '@/test/fixtures'

const LINK_ID = 'analyst_lead/c1#spec1'
const LINK = { id: LINK_ID, holder: 'analyst_lead', number: 1, tool: 'band_totals', toolkit: 'research_toolkit',
  coder: 'deepseek-flash', colead: 'analyst_lead_l1_colead', status: 'reviewing', cost_usd: 0.25, commit: null,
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

  test('K3 the coder\'s activity is fetched again on each link update', async () => {
    server.use(linkRoute('r-live'))
    const { user, conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const panel = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    await user.click(within(panel).getByRole('tab', { name: 'Coder' }))
    await waitFor(() => expect(requestsTo('GET', `/api/runs/r-live/links/${encodeURIComponent(LINK_ID)}/activity`).length).toBeGreaterThan(0))
    const before = requestsTo('GET', `/api/runs/r-live/links/${encodeURIComponent(LINK_ID)}/activity`).length
    conn.send('link', 301, { ...LINK, cost_usd: 0.5 })
    await waitFor(() => expect(requestsTo('GET', `/api/runs/r-live/links/${encodeURIComponent(LINK_ID)}/activity`).length).toBeGreaterThan(before))
  })
})
