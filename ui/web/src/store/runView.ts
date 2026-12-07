// The run view, keyed by run id (row F). The server folds the ledger; this only applies its view updates.
import { create } from 'zustand'
import type { ConversationEntry, RunSummary, UnitView } from '@/types/api'
import type { Connection, RunEvent } from '@/api/events'

export interface RunViewState {
  run: RunSummary | null
  units: Record<string, UnitView>
  conversation: ConversationEntry[]
  lastSeq: number
  connection: Connection
}

export interface RunViewStore {
  runs: Record<string, RunViewState>
  /** `unit` upserts by instance, `run` replaces, `conversation` appends once per seq, `activity` only moves lastSeq. */
  apply(runId: string, event: RunEvent): void
  setConnection(runId: string, connection: Connection): void
  reset(runId: string): void
}

export const emptyRunView = (): RunViewState => ({
  run: null, units: {}, conversation: [], lastSeq: 0, connection: 'closed',
})

/** One event applied to one run's view. A conversation entry is identified by its own `seq` (the ledger line it
 *  stands for): a second copy (a replay after a reconnect) is dropped, and the list stays in seq order. */
function applied(view: RunViewState, event: RunEvent): RunViewState {
  const lastSeq = Math.max(view.lastSeq, event.seq)
  switch (event.type) {
    case 'run':
      return { ...view, run: event.data, lastSeq }
    case 'unit':
      return { ...view, units: { ...view.units, [event.data.instance]: event.data }, lastSeq }
    case 'conversation': {
      const entry = event.data
      const list = view.conversation
      // live entries arrive in order: append; an older seq is placed where it belongs, a known one dropped
      let at = list.length
      while (at > 0 && list[at - 1].seq > entry.seq) at -= 1
      if (at > 0 && list[at - 1].seq === entry.seq) return { ...view, lastSeq }
      return { ...view, conversation: [...list.slice(0, at), entry, ...list.slice(at)], lastSeq }
    }
    case 'activity':
      return { ...view, lastSeq }
  }
}

export const useRunView = create<RunViewStore>((set) => ({
  runs: {},
  apply: (runId, event) =>
    set((state) => ({ runs: { ...state.runs, [runId]: applied(state.runs[runId] ?? emptyRunView(), event) } })),
  setConnection: (runId, connection) =>
    set((state) => ({ runs: { ...state.runs, [runId]: { ...(state.runs[runId] ?? emptyRunView()), connection } } })),
  reset: (runId) =>
    set((state) => {
      const runs = { ...state.runs }
      delete runs[runId]
      return { runs }
    }),
}))

export function resetRunViewStore(): void {
  useRunView.setState({ runs: {} })
}
