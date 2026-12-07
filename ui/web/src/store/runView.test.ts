// Row F: the run-view store applies the server's view updates (F3).
import { xtest } from '@/test/xfail'
import * as f from '@/test/fixtures'
import { useRunView } from './runView'

const view = () => useRunView.getState().runs['r-live']

describe('row F — run view store', () => {
  xtest('F3 unit upserts by instance', () => {
    useRunView.getState().apply('r-live', { type: 'unit', seq: 1, data: f.units[3] })
    useRunView.getState().apply('r-live', { type: 'unit', seq: 2, data: { ...f.units[3], status: 'filed' } })
    expect(Object.keys(view().units)).toEqual(['a1'])
    expect(view().units.a1.status).toBe('filed')
  })

  xtest('F3 run replaces the summary', () => {
    useRunView.getState().apply('r-live', { type: 'run', seq: 1, data: f.runs[0] })
    useRunView.getState().apply('r-live', { type: 'run', seq: 2, data: { ...f.runs[0], state: 'stopped' } })
    expect(view().run?.state).toBe('stopped')
  })

  xtest('F3 conversation appends once per seq, in seq order', () => {
    const s = useRunView.getState()
    s.apply('r-live', { type: 'conversation', seq: 9, data: f.conversation[1] })
    s.apply('r-live', { type: 'conversation', seq: 3, data: f.conversation[0] })
    s.apply('r-live', { type: 'conversation', seq: 9, data: f.conversation[1] })
    expect(view().conversation.map((e) => e.seq)).toEqual([3, 9])
  })

  xtest('F3 lastSeq is the highest seq applied; activity moves only lastSeq', () => {
    const s = useRunView.getState()
    s.apply('r-live', { type: 'unit', seq: 4, data: f.units[0] })
    s.apply('r-live', { type: 'activity', seq: 6, data: { instance: 'a1' } })
    expect(view().lastSeq).toBe(6)
    expect(Object.keys(view().units)).toEqual(['reviewer'])
  })

  xtest('F3 runs are kept apart; reset empties one', () => {
    const s = useRunView.getState()
    s.apply('r-live', { type: 'unit', seq: 1, data: f.units[0] })
    s.apply('r-done', { type: 'unit', seq: 1, data: f.units[1] })
    s.reset('r-live')
    expect(Object.keys(useRunView.getState().runs['r-done'].units)).toEqual(['librarian_io'])
    expect(useRunView.getState().runs['r-live']?.units ?? {}).toEqual({})
  })
})
