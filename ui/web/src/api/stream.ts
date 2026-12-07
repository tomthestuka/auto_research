// One run's stream wired to the store (row F): opens on mount, closes on unmount or run change; `activity`
// invalidates that unit's session query.
import type { Connection } from './events'

export function useRunStream(runId: string | undefined): Connection {
  throw new Error('not implemented (row F)')
}
