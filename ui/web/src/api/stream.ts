// One run's stream wired to the store (row F): opens on mount, closes on unmount or run change; `activity`
// invalidates that unit's session query. Only the shell (layout/AppShell) calls it, for the run in the URL, so
// a page never opens a stream of its own and at most one is open. `reopenRunStream` opens it again, and so does
// the watch for a run that starts again after its stream ended (ui_server S2b F1).
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { useRunView } from '@/store/runView'
import { getRun } from './client'
import { connectRunEvents, type Connection } from './events'
import { queryKeys, useRun, useRuns } from './queries'

export function useRunStream(runId: string | undefined): Connection {
  const client = useQueryClient()
  const connection = useRunView((s) => (runId === undefined ? 'closed' : (s.runs[runId]?.connection ?? 'connecting')))
  const epoch = useRunView((s) => (runId === undefined ? 0 : (s.epochs[runId] ?? 0)))
  useEffect(() => {
    if (runId === undefined) return
    const store = useRunView.getState()
    // a fresh connection starts from the server's snapshot, so the view starts empty
    store.reset(runId)
    let open = true
    const close = connectRunEvents(runId, {
      onEvent: (event) => {
        useRunView.getState().apply(runId, event)
        // the run has started: its summary (the question, `launching` off) and the runs list are fetched again
        if (event.type === 'launch' && event.data.state === 'started') {
          void client.invalidateQueries({ queryKey: queryKeys.run(runId), exact: true })
          void client.invalidateQueries({ queryKey: queryKeys.runs, exact: true })
        }
        if (event.type === 'activity') {
          void client.invalidateQueries({ queryKey: queryKeys.session(runId, event.data.instance), exact: true })
        }
      },
      onConnection: (state) => {
        useRunView.getState().setConnection(runId, state)
        // the browser gave up (a non-200 answer): ask once more over plain HTTP, so a 401 shows the sign-in page
        if (state === 'closed' && open) getRun(runId).catch(() => {})
      },
    })
    return () => {
      open = false
      close()
    }
    // `epoch` reopens the stream (reopenRunStream)
  }, [runId, client, epoch])

  // A stream that ended (`end`) keeps watching: once the runs list or the run's own summary, fetched after the
  // end, shows the run running again (a resume from elsewhere, or this tab's own), a fresh stream opens with no
  // Last-Event-ID. Only data fetched after the end counts, so a stale "running" cannot reopen it in a loop; the
  // connection is read from the store at effect time, after the stream effect above, so a reopen already under
  // way (Resume's reopenRunStream) is not doubled.
  const listed = useRuns()
  const fetched = useRun(runId)
  // fetches counted at the end (react-query's per-query update counts: order by sequence, never the clock)
  const endedAt = useRef<{ listed: number; fetched: number } | null>(null)
  useEffect(() => {
    if (runId === undefined) return
    const now = useRunView.getState().runs[runId]?.connection
    if (now !== 'ended') {
      endedAt.current = null
      return
    }
    const count = {
      listed: client.getQueryState(queryKeys.runs)?.dataUpdateCount ?? 0,
      fetched: client.getQueryState(queryKeys.run(runId))?.dataUpdateCount ?? 0,
    }
    endedAt.current ??= count
    const since = endedAt.current
    const listedRun = listed.data?.find((r) => r.id === runId)
    const runningAgain =
      (count.listed > since.listed && listedRun?.state === 'running') ||
      (count.fetched > since.fetched && fetched.data?.state === 'running')
    if (runningAgain) reopenRunStream(runId)
    // the update times only wake this effect; the order is read from the counts
  }, [runId, client, connection, listed.data, listed.dataUpdatedAt, fetched.data, fetched.dataUpdatedAt])

  return connection
}

/** Opens the run's stream again from a fresh snapshot, if the shell has it open: after a resume (a stream that
 *  ended with `end` or `error` stays closed until then). It replaces a stream already open (row R's contract: a
 *  resume always reopens), so at most one stream is open at a time. */
export function reopenRunStream(runId: string): void {
  useRunView.getState().reopen(runId)
}
