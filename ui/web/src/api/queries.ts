// react-query hooks and keys (row F).
import type { UseQueryResult } from '@tanstack/react-query'
import type { Channel, DesignSchemas, RunSummary, SessionView, Template, Topology } from '@/types/api'

export const queryKeys = {
  runs: ['runs'] as const,
  run: (runId: string) => ['runs', runId] as const,
  session: (runId: string, instance: string) => ['runs', runId, 'session', instance] as const,
  design: (what: 'schemas' | 'templates' | 'channels' | 'default-topology') => ['design', what] as const,
  runTopology: (runId: string) => ['runs', runId, 'topology'] as const,
}

const todo = (): never => {
  throw new Error('not implemented (row F)')
}

/** Refetched every RUNS_REFETCH_MS and on window focus; newest first as the server sends them. */
export function useRuns(): UseQueryResult<RunSummary[]> { return todo() }
export function useSession(runId: string, instance: string | null): UseQueryResult<SessionView> { return todo() }
export function useDesignSchemas(): UseQueryResult<DesignSchemas> { return todo() }
export function useTemplates(): UseQueryResult<Template[]> { return todo() }
export function useChannels(): UseQueryResult<Channel[]> { return todo() }
export function useDefaultTopology(): UseQueryResult<Topology> { return todo() }
