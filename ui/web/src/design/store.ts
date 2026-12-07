// The new-run page's draft (row D): one store per page mount (a fresh page starts from the default team), shared by
// its parts through a context. Every edit clears the last check: a result describes only what was checked.
import { createContext, useContext } from 'react'
import { createStore, useStore, type StoreApi } from 'zustand'
import type { Problem, SeatSpec, Topology } from '@/types/api'
import { childrenOf, replaceSeat, type RequestDraft } from './team'

export type CheckState =
  | { state: 'idle' }
  | { state: 'checking' }
  | { state: 'done'; problems: Problem[] }

export interface DesignState {
  request: RequestDraft
  channel: string
  /** Null until the default team (or another) is loaded. */
  topology: Topology | null
  /** Where the topology came from, for the header: "the default team", "t.json", "run r-done". */
  source: string
  /** Bumped by every load: the seat form starts over on a new topology. */
  generation: number
  /** Bumped by every edit and load: a check answered after an edit is stale and dropped. */
  revision: number
  /** The open seat, by index; null: the request panel. */
  selected: number | null
  check: CheckState
  /** The seat being renamed and its children (by position), held across the keystrokes of one rename. */
  renaming: { index: number; children: number[] } | null
  /** Why the last file could not be loaded; null when it loaded or none was tried. */
  loadError: string | null
  setRequest(patch: Partial<RequestDraft>): void
  setChannel(channel: string): void
  editTopology(edit: (topology: Topology) => Topology): void
  /** Seat `index` as its form holds it; a rename carries its children along. */
  editSeat(index: number, seat: SeatSpec): void
  load(topology: Topology, source: string, question?: string): void
  select(index: number | null): void
  setCheck(check: CheckState): void
  setLoadError(reason: string | null): void
}

export function createDesignStore(): StoreApi<DesignState> {
  return createStore<DesignState>((set) => ({
    request: { question: '', context: '', constraints: '' },
    channel: 'ui',
    topology: null,
    source: '',
    generation: 0,
    revision: 0,
    selected: null,
    check: { state: 'idle' },
    renaming: null,
    loadError: null,
    setRequest: (patch) => set((s) => ({ request: { ...s.request, ...patch }, revision: s.revision + 1, check: { state: 'idle' } })),
    setChannel: (channel) => set((s) => ({ channel, revision: s.revision + 1, check: { state: 'idle' } })),
    editTopology: (edit) => set((s) => (s.topology
      ? { topology: edit(s.topology), renaming: null, revision: s.revision + 1, check: { state: 'idle' } }
      : {})),
    editSeat: (index, seat) => set((s) => {
      const topology = s.topology
      if (!topology || !topology.seats[index]) return {}
      const renamed = topology.seats[index].name !== seat.name
      const held = s.renaming?.index === index ? s.renaming : null
      const children = held ? held.children : renamed ? childrenOf(topology, index) : []
      return {
        topology: replaceSeat(topology, index, seat, renamed ? children : []),
        // held while this seat's form is edited; any other edit lets it go
        renaming: renamed || held ? { index, children } : null,
        revision: s.revision + 1,
        check: { state: 'idle' },
      }
    }),
    load: (topology, source, question) => set((s) => ({
      topology,
      source,
      request: question === undefined ? s.request : { ...s.request, question },
      generation: s.generation + 1,
      revision: s.revision + 1,
      selected: null,
      check: { state: 'idle' },
      renaming: null,
      loadError: null,
    })),
    select: (selected) => set({ selected }),
    setCheck: (check) => set({ check }),
    setLoadError: (loadError) => set({ loadError }),
  }))
}

export const DesignContext = createContext<StoreApi<DesignState> | null>(null)

/** The page's draft, read through a selector. */
export function useDesign<T>(selector: (state: DesignState) => T): T {
  const store = useContext(DesignContext)
  if (!store) throw new Error('useDesign outside the new-run page')
  return useStore(store, selector)
}

/** The store itself, for actions that read the latest state after an await. */
export function useDesignStore(): StoreApi<DesignState> {
  const store = useContext(DesignContext)
  if (!store) throw new Error('useDesignStore outside the new-run page')
  return store
}
