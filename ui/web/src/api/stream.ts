// One run's stream wired to the store (row F): opens on mount, closes on unmount or run change; `activity`
// invalidates that unit's session query. Only the shell (layout/AppShell) calls it, for the run in the URL, so
// a page never opens a stream of its own and at most one is open. `reopenRunStream` opens it again.
import { useQueryClient } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useRunView } from '@/store/runView'
import { getRun } from './client'
import { connectRunEvents, type Connection } from './events'
import { queryKeys } from './queries'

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
  return connection
}

/** Opens the run's stream again from a fresh snapshot, if the shell has it open: after a resume (a stream that
 *  ended with `end` or `error` stays closed until then). */
export function reopenRunStream(runId: string): void {
  useRunView.getState().reopen(runId)
}
