// Module small_defects row 1 (user ruling 2026-12-17; step 7's run): after a stop, a coding link's panel says what
// happened to a submission that will never be judged (the fold's `unjudged`, read from the ledger), never "not judged
// yet" or "running"; its Brief tab reads the link's brief from the server's brief route (the holder's author_chain
// call row on the ledger), so a holder whose turn was compacted still shows it, never "not in its session".
// `test.fails` is Vitest's strict xfail: each fails on today's code, and its marker comes off once the row lands.
import { screen, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { openRun } from '@/test/openRun'
import { server } from '@/test/server'

const LINK_ID = 'analyst_lead/c1.2#spec2'
const STOP = 'the run was stopped while the link was open; its work is saved and the link is restored at the resume'
const LINK = { id: LINK_ID, holder: 'analyst_lead', number: 2, tool: 'faraday_rm_fit', toolkit: 'research_toolkit',
  coder: 'deepseek-flash', colead: 'analyst_lead_l2_colead', status: 'closed', cost_usd: 1.5, commit: null,
  call: 'c1', brief_index: 1, last_seq: 51,
  submissions: [
    { n: 1, gate: 'rejected', failing: ['[A] structural.changes_allowed'], review: null, issues: [], unjudged: null },
    { n: 2, gate: 'passed', failing: [], review: null, issues: [], unjudged: STOP },
    { n: 3, gate: null, failing: [], review: null, issues: [], unjudged: 'stopped by reviewer' },
  ] }
const BRIEF = { proposed_tool_name: 'faraday_rm_fit', science_context: 'Faraday rotation rotates the angle.',
  expected_behavior: 'Fit the rotation measure.' }
const routes = (brief: Record<string, unknown>) => [
  http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: LINK_ID, entries: [] })),
  http.get('*/api/runs/r-live/links/:link/brief', () => HttpResponse.json(brief)),
]

async function openLink() {
  const opened = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
  opened.conn.send('link', 300, LINK)
  const panel = await screen.findByRole('region', { name: 'Link 2 faraday_rm_fit' })
  return { ...opened, panel }
}

describe('small_defects row 1 — a submission never judged, and the brief from the ledger', () => {
  test.fails('the Review tab names why a submission was never judged, from the ledger, never "not judged yet"', async () => {
    server.use(...routes({ link: LINK_ID, call: 'c1', index: 1, brief: BRIEF }))
    const { user, panel } = await openLink()
    await user.click(within(panel).getByRole('tab', { name: 'Review' }))
    const text = within(panel).getByRole('tabpanel')
    expect(text).toHaveTextContent(`Submission 2 · never judged: ${STOP}`)
    expect(text).toHaveTextContent('Submission 3 · never judged: stopped by reviewer')
    expect(text).toHaveTextContent('Submission 1 · not reviewed (the CI rejected it)')
    expect(text).not.toHaveTextContent('not judged yet')
  })

  test.fails('the CI tab names a gate the stop cut, never "running"', async () => {
    server.use(...routes({ link: LINK_ID, call: 'c1', index: 1, brief: BRIEF }))
    const { user, panel } = await openLink()
    await user.click(within(panel).getByRole('tab', { name: 'CI' }))
    const text = within(panel).getByRole('tabpanel')
    expect(text).toHaveTextContent('Submission 3 · never judged: stopped by reviewer')
    expect(text).not.toHaveTextContent('running')
  })

  test.fails('the Brief tab shows the brief the server reads from the holder\'s call, with no session holding it', async () => {
    server.use(...routes({ link: LINK_ID, call: 'c1', index: 1, brief: BRIEF }),
      http.get('*/api/runs/r-live/units/analyst_lead/session', () => HttpResponse.json({ reason: 'no such unit' }, { status: 404 })))
    const { panel } = await openLink()
    expect(await within(panel).findByText('Fit the rotation measure.')).toBeInTheDocument()
    expect(within(panel).queryByText(/not in its session/)).not.toBeInTheDocument()
  })

  test.fails('the Brief tab of a link no filing names says no author_chain call names it', async () => {
    server.use(...routes({ link: LINK_ID, call: null, index: null, brief: null }))
    const { panel } = await openLink()
    expect(await within(panel).findByText(/no author_chain call of analyst_lead names this link/i)).toBeInTheDocument()
    expect(within(panel).queryByText(/not in its session/)).not.toBeInTheDocument()
  })
})
