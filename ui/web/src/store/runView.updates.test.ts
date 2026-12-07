// Row F, added after the code (review findings 1 and 2): the server re-sends a conversation entry under its seq
// when it changes, and a `run` event carries only {state, cost_usd}.
import * as f from '@/test/fixtures'
import { useRunView } from './runView'

const view = () => useRunView.getState().runs['r-live']

test('an entry re-sent under its seq replaces the one held: an answered question closes', () => {
  const s = useRunView.getState()
  s.apply('r-live', { type: 'conversation', seq: 3, data: f.conversation[0] })
  s.apply('r-live', { type: 'conversation', seq: 9, data: f.conversation[1] })
  s.apply('r-live', { type: 'conversation', seq: 12, data: { ...f.conversation[0], open: false } })
  expect(view().conversation.map((e) => [e.seq, e.open])).toEqual([[3, false], [9, false]])
})

test('a run update keeps what it does not carry', () => {
  const s = useRunView.getState()
  s.apply('r-live', { type: 'run', seq: 1, data: { ...f.runUpdate('r-live'), extra: 1 } as never })
  s.apply('r-live', { type: 'run', seq: 2, data: { state: 'stopped', cost_usd: 2 } })
  expect(view().run).toEqual({ extra: 1, state: 'stopped', cost_usd: 2 })
})
