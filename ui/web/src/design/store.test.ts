// Row D: a rename carries its children (main's ruling D3) through the page's own store, keystroke by keystroke,
// including a name typed on the way that another seat holds.
import type { SeatSpec, Topology } from '@/types/api'
import { createDesignStore } from './store'
import { removeSeat } from './team'

const seat = (name: string, parent: string | null): SeatSpec => ({ name, definition: 'analyst', parent, human: parent === null, brief: null, edits: {} })
const team: Topology = {
  schema_version: 1, name: 't',
  seats: [seat('root', null), seat('a', 'root'), seat('ab', 'root'), seat('a_kid', 'a'), seat('ab_kid', 'ab')],
}

function typeName(store: ReturnType<typeof createDesignStore>, index: number, names: string[]) {
  for (const name of names) store.getState().editSeat(index, { ...store.getState().topology!.seats[index], name })
}
const parents = (store: ReturnType<typeof createDesignStore>) =>
  Object.fromEntries(store.getState().topology!.seats.map((s) => [s.name, s.parent]))

describe('row D — a rename carries its children', () => {
  test('through a name another seat holds, only the renamed seat\'s children follow', () => {
    const store = createDesignStore()
    store.getState().load(team, 'test')
    // "ab" → "a" (held by seat a) → "ac"
    typeName(store, 2, ['a', 'ac'])
    expect(parents(store)).toMatchObject({ a_kid: 'a', ab_kid: 'ac', a: 'root', ac: 'root' })
  })

  test('another edit ends the rename: a later rename looks its children up again', () => {
    const store = createDesignStore()
    store.getState().load(team, 'test')
    typeName(store, 1, ['b'])
    expect(parents(store)).toMatchObject({ a_kid: 'b' })
    // a_kid is moved under ab by hand; renaming b again carries nothing of it
    store.getState().editSeat(3, { ...store.getState().topology!.seats[3], parent: 'ab' })
    typeName(store, 1, ['c'])
    expect(parents(store)).toMatchObject({ a_kid: 'ab', ab_kid: 'ab', c: 'root' })
  })

  test('a name cleared on the way to another leaves the children\'s parent as text, then carries them on', () => {
    const store = createDesignStore()
    store.getState().load(team, 'test')
    store.getState().editSeat(2, { ...store.getState().topology!.seats[2], name: undefined as unknown as string })
    expect(store.getState().topology!.seats[4].parent).toBe('')
    typeName(store, 2, ['x'])
    expect(parents(store)).toMatchObject({ ab_kid: 'x' })
  })
})

describe('row D — removing a seat', () => {
  test('its children report to its parent; other seats keep theirs', () => {
    const store = createDesignStore()
    store.getState().load(team, 'test')
    store.getState().editTopology((t) => removeSeat(t, 2))
    expect(parents(store)).toEqual({ root: null, a: 'root', a_kid: 'a', ab_kid: 'root' })
  })
})
