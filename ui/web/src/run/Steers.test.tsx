// Module ui_harness row H5 (tmp_plan_module_ui_harness.md; the user's report of 2026-12-17: a steer sent from an
// agent's panel looked dropped once they switched panels, so they sent it again). The panel's Activity lists each
// steer the human sent the agent, from the run's stream (the ledger), in the order sent, with its state and time:
// "Queued: delivered at the agent's next step", "Delivered" with the turn that read it, or "Not delivered" and why.
// It survives switching panels because it is the run's state, not the steer box's.
import { screen, waitFor, within } from '@testing-library/react'
import { openRun, unitNode } from '@/test/openRun'
import * as f from '@/test/fixtures'

const panel = (instance: string) => screen.findByRole('region', { name: `Session ${instance}` })
const at = (s: number) => new Date(Date.UTC(2026, 11, 17, 3, 10, s)).toISOString()
const steer = (text: string, state: 'queued' | 'delivered' | 'not_delivered', extra: object = {}) => ({
  msg_id: `m-${text.length}`, text, state, sent_at: at(25), state_at: state === 'queued' ? null : at(40), turn: null,
  reason: null, ...extra,
})

describe('row H5 — the steers the human sent, from the ledger', () => {
  test('H5 a queued steer shows in the agent\'s Activity with its state, and is still there after switching panels', async () => {
    const { user, conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, { ...f.unitById('a1'), steers: [steer('Use the 2-8 keV band.', 'queued')] })
    const first = await panel('a1')
    await waitFor(() => expect(within(first).getByText('Use the 2-8 keV band.')).toBeInTheDocument())
    expect(first).toHaveTextContent('Queued: delivered at the agent\'s next step')

    await user.click(await unitNode('a2'))
    await panel('a2')
    expect(screen.queryByText('Use the 2-8 keV band.')).not.toBeInTheDocument()
    await user.click(await unitNode('a1'))
    const again = await panel('a1')
    expect(within(again).getByText('Use the 2-8 keV band.')).toBeInTheDocument()
    expect(again).toHaveTextContent('Queued: delivered at the agent\'s next step')
  })

  test('H5 a delivered steer names the turn that read it; a cleared one says it was not delivered and why', async () => {
    const { conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, { ...f.unitById('a1'), steers: [
      steer('Use the 2-8 keV band.', 'delivered', { turn: 'a1#3' }),
      steer('Stop fitting.', 'not_delivered', { reason: 'the run was stopped' }),
    ] })
    const p = await panel('a1')
    await waitFor(() => expect(within(p).getByText('Use the 2-8 keV band.')).toBeInTheDocument())
    expect(p).toHaveTextContent(/Delivered[^]*a1#3/)
    expect(p).toHaveTextContent(/Not delivered[^]*the run was stopped/)
    expect(p).not.toHaveTextContent('Queued')
  })

  test('H5 the steers read in the order sent, a later state replacing an earlier one', async () => {
    const { conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, { ...f.unitById('a1'), steers: [steer('First.', 'queued'), steer('Second steer.', 'queued')] })
    const p = await panel('a1')
    await waitFor(() => expect(within(p).getByText('Second steer.')).toBeInTheDocument())
    const text = p.textContent ?? ''
    expect(text.indexOf('First.')).toBeLessThan(text.indexOf('Second steer.'))
    conn.send('unit', 201, { ...f.unitById('a1'), steers: [steer('First.', 'delivered', { turn: 'a1#4' }), steer('Second steer.', 'queued')] })
    await waitFor(() => expect(p).toHaveTextContent(/Delivered[^]*a1#4/))
  })

  test('an announcement the agent received reads as told to the whole team; a steer as sent to it', async () => {
    // module announce (the user's ruling 2026-12-17): the agent's copy of the human's words to the team
    const { conn } = await openRun('/runs/r-live?unit=a1')
    conn.send('unit', 200, { ...f.unitById('a1'), steers: [
      steer('Wrap up by noon.', 'queued', { kind: 'announcement', msg_id: 'announce/x/a1' }),
      steer('Use the 2-8 keV band.', 'queued', { kind: 'steer' }),
    ] })
    const p = await panel('a1')
    const told = await within(p).findByText('Wrap up by noon.')
    expect(told.closest('li')).toHaveTextContent(/You told the team/)
    expect(within(p).getByText('Use the 2-8 keV band.').closest('li')).toHaveTextContent(/You sent/)
    expect(within(p).getByText('Use the 2-8 keV band.').closest('li')).not.toHaveTextContent(/the team/)
  })
})
