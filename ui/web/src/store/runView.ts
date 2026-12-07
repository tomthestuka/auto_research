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

export const useRunView = create<RunViewStore>(() => ({
  runs: {},
  apply() {},
  setConnection() {},
  reset() {},
}))

export function resetRunViewStore(): void {
  useRunView.setState({ runs: {} })
}
