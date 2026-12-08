// What waits for the human, across runs (module ui_attention, row A): the sidebar's "needs you" on each run and
// the page title's count, "(n) auto_research". The open run's count is its stream's (questions and reports the
// server marks open, the launch ping excepted, while the run runs); every other run's is the runs list's
// `waiting` (the server counts it only while that run's lock is held, row SV).
import { useEffect } from 'react'
import { useRunSummary, useRuns } from '@/api/queries'
import { waitingCount } from '@/run/Dock'
import { useRunView } from '@/store/runView'

export const APP_TITLE = 'auto_research'

/** The open run's count from its stream; null until the stream has told anything (the list's count stands). */
function useStreamWaiting(runId: string | undefined): number | null {
  const counted = useRunView((s) => {
    const view = runId === undefined ? undefined : s.runs[runId]
    return view && view.lastSeq > 0 ? waitingCount(view.conversation) : null
  })
  const state = useRunSummary(runId)?.state
  if (counted === null) return null
  return state === 'running' ? counted : 0
}

/** A run as the runs list holds it (`RunListItem`): its id and its `waiting` count. */
export interface Waits { id: string; waiting?: number | null }

/** Each run's count (`of`) and their sum (`total`), the open run's read from its stream. */
export function useWaiting(openRun: string | undefined): { of(run: Waits): number; total: number } {
  const runs: Waits[] = useRuns().data ?? []
  const streamed = useStreamWaiting(openRun)
  const of = (run: Waits) => (run.id === openRun && streamed !== null ? streamed : (run.waiting ?? 0))
  let total = runs.reduce((n, run) => n + of(run), 0)
  // an open run the list does not hold yet (just launched) counts too
  if (openRun !== undefined && streamed !== null && !runs.some((r) => r.id === openRun)) total += streamed
  return { of, total }
}

/** Keeps the page title: "(n) auto_research" while n questions or reports wait for the human, else the app's name. */
export function Attention({ openRun }: { openRun: string | undefined }) {
  const { total } = useWaiting(openRun)
  useEffect(() => {
    document.title = total > 0 ? `(${total}) ${APP_TITLE}` : APP_TITLE
  }, [total])
  return null
}
