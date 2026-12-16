// The run view, keyed by run id (row F). The server folds the ledger; this only applies its view updates.
import { create } from 'zustand'
import type { ConversationEntry, LaunchUpdate, LinkUpdate, RunUpdate, StopUpdate, UnitUpdate } from '@/types/api'
import type { Connection, RunEvent } from '@/api/events'

export interface RunViewState {
  /** What the stream told of the run (`state`, `cost_usd`); `useRunSummary` merges it over the fetched summary. */
  run: RunUpdate | null
  /** The seq of the last `run` or `end` event: a state is newer than a moment (a resume sent) when this is greater. */
  runSeq: number
  units: Record<string, UnitUpdate>
  /** The run's launch as the stream last told it (checks, tally, refusal); null before the first `launch` event. */
  launch: LaunchUpdate | null
  /** The coding links by id (`link` upserts). */
  links: Record<string, LinkUpdate>
  /** The run's stop as the stream last told it; null before one, and after `cleared` (a resume). */
  stop: StopUpdate | null
  conversation: ConversationEntry[]
  lastSeq: number
  connection: Connection
  /** The reason of the stream's terminal `error` event, if it ended with one. */
  streamError: string | null
}

export interface RunViewStore {
  runs: Record<string, RunViewState>
  /** `unit` upserts by instance, `link` by id, `launch` and `stop` replace (`stop` `cleared` drops it), `run` and `end` merge, `conversation` upserts by entry seq (in seq order), `activity` only
   *  moves lastSeq. */
  apply(runId: string, event: RunEvent): void
  setConnection(runId: string, connection: Connection): void
  reset(runId: string): void
  /** Bumped by `reopen`: the shell opens the run's stream again (after a resume, a stream that ended). */
  epochs: Record<string, number>
  reopen(runId: string): void
}

export const emptyRunView = (): RunViewState => ({
  run: null, runSeq: 0, units: {}, launch: null, links: {}, stop: null, conversation: [], lastSeq: 0, connection: 'closed', streamError: null,
})

/** One event applied to one run's view. A conversation entry is identified by its own `seq` (the ledger line it
 *  stands for): an entry sent again under its seq replaces the one held (the server re-sends a question when it
 *  closes, a report when it opens for the human's reply; a replay after a reconnect changes nothing), and the list
 *  stays in seq order. A `run` update is merged into the summary held: the server sends only `state` and
 *  `cost_usd` (contract C). */
function applied(view: RunViewState, event: RunEvent): RunViewState {
  const lastSeq = Math.max(view.lastSeq, event.seq)
  switch (event.type) {
    case 'run':
    case 'end':
      return { ...view, run: { ...view.run, ...event.data }, runSeq: Math.max(view.runSeq, event.seq), lastSeq }
    case 'launch':
      return { ...view, launch: event.data, lastSeq }
    case 'unit':
      return { ...view, units: { ...view.units, [event.data.instance]: event.data }, lastSeq }
    case 'link':
      return { ...view, links: { ...view.links, [event.data.id]: event.data }, lastSeq }
    case 'stop':
      return { ...view, stop: event.data.state === 'cleared' ? null : event.data, lastSeq }
    case 'conversation': {
      const entry = event.data
      const list = view.conversation
      // live entries arrive in order: append; an older seq is placed where it belongs, a known one replaced
      let at = list.length
      while (at > 0 && list[at - 1].seq > entry.seq) at -= 1
      if (at > 0 && list[at - 1].seq === entry.seq) {
        return { ...view, conversation: [...list.slice(0, at - 1), entry, ...list.slice(at)], lastSeq }
      }
      return { ...view, conversation: [...list.slice(0, at), entry, ...list.slice(at)], lastSeq }
    }
    case 'activity':
      return { ...view, lastSeq }
    case 'error':
      return { ...view, streamError: event.data.reason, lastSeq }
  }
}

export const useRunView = create<RunViewStore>((set) => ({
  runs: {},
  epochs: {},
  reopen: (runId) => set((state) => ({ epochs: { ...state.epochs, [runId]: (state.epochs[runId] ?? 0) + 1 } })),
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
  useRunView.setState({ runs: {}, epochs: {} })
}

/** Whether the run never started: the stream's latest `launch` is not `started`; before any arrives, the fetched
 *  summary's `launching` (the process holds the lock and the ledger has no `run.start`). A refused launch is one. */
export function neverStarted(launch: LaunchUpdate | null, summary: { launching?: boolean } | null): boolean {
  return launch ? launch.state !== 'started' : summary?.launching === true
}

/** Whether the run is launching now: it never started, was not refused and its process still runs. A run that ended
 *  first (a refusal, a dead process) is no longer launching. */
export function isLaunching(launch: LaunchUpdate | null, summary: { launching?: boolean; state?: string } | null): boolean {
  return summary?.state === 'running' && launch?.state !== 'refused' && neverStarted(launch, summary)
}
