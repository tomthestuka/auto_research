// react-query hooks and keys (row F).
import { useQueryClient, useQuery, type UseQueryResult } from '@tanstack/react-query'
import { useEffect } from 'react'
import { useRunView } from '@/store/runView'
import type { Channel, DesignSchemas, LinkActivity, Models, RunListItem, Templates, Topology, UnitSession } from '@/types/api'
import * as api from './client'

export const queryKeys = {
  runs: ['runs'] as const,
  run: (runId: string) => ['runs', runId] as const,
  session: (runId: string, instance: string) => ['runs', runId, 'session', instance] as const,
  design: (what: 'schemas' | 'seat-schema' | 'templates' | 'models' | 'channels' | 'default-topology') => ['design', what] as const,
  linkActivity: (runId: string, link: string) => ['runs', runId, 'link', link, 'activity'] as const,
  runTopology: (runId: string) => ['runs', runId, 'topology'] as const,
}

/** Refetched every RUNS_REFETCH_MS and on window focus; newest first as the server sends them. */
export function useRuns(): UseQueryResult<RunListItem[]> {
  return useQuery({
    queryKey: queryKeys.runs,
    queryFn: api.listRuns,
    refetchInterval: api.RUNS_REFETCH_MS,
    refetchOnWindowFocus: true,
  })
}

/** One run's summary as fetched (`GET /api/runs/{id}`); idle without a run. */
export function useRun(runId: string | undefined): UseQueryResult<RunListItem> {
  return useQuery({ queryKey: queryKeys.run(runId ?? ''), queryFn: () => api.getRun(runId as string), enabled: runId !== undefined })
}

/** The open run's summary: the fetched one, the runs list's newer copy over it, and the stream's `state` and
 *  `cost_usd` over both (a `run` event carries only those, contract C). Null until a summary has been fetched or the
 *  stream has spoken: a run the first fetch did not know yet (a launch, ahead of its ledger) is a running one the
 *  stream's launch describes. */
export function useRunSummary(runId: string | undefined): RunListItem | null {
  const fetched = useRun(runId).data
  const listed = useRuns().data?.find((r) => r.id === runId)
  const streamed = useRunView((s) => (runId === undefined ? null : (s.runs[runId]?.run ?? null)))
  const launching = useRunView((s) => (runId === undefined ? false : s.runs[runId]?.launch != null))
  const base = listed ?? fetched
  if (base) return { ...fetched, ...base, ...streamed }
  return runId !== undefined && (streamed || launching) ? { id: runId, state: 'running', ...streamed } : null
}

/** One unit's session; idle while no unit is chosen. The stream's `activity` for that unit invalidates it. */
export function useSession(runId: string, instance: string | null): UseQueryResult<UnitSession> {
  return useQuery({
    queryKey: queryKeys.session(runId, instance ?? ''),
    queryFn: () => api.getSession(runId, instance as string),
    enabled: instance !== null,
  })
}

/** One link's coder activity; idle while no link is chosen. Each `link` update of that link (its status, spend and
 *  submissions move as the coder works) refetches it. */
export function useLinkActivity(runId: string, link: string | null): UseQueryResult<LinkActivity> {
  const client = useQueryClient()
  const update = useRunView((s) => (link === null ? undefined : s.runs[runId]?.links[link]))
  useEffect(() => {
    if (link !== null) void client.invalidateQueries({ queryKey: queryKeys.linkActivity(runId, link), exact: true })
  }, [client, runId, link, update])
  return useQuery({
    queryKey: queryKeys.linkActivity(runId, link ?? ''),
    queryFn: () => api.getLinkActivity(runId, link as string),
    enabled: link !== null,
  })
}

// Design data does not change while the UI server runs.
const forever = { staleTime: Infinity } as const

export function useDesignSchemas(): UseQueryResult<DesignSchemas> {
  return useQuery({ queryKey: queryKeys.design('schemas'), queryFn: api.designSchemas, ...forever })
}
export function useSeatSchema(): UseQueryResult<Record<string, unknown>> {
  return useQuery({ queryKey: queryKeys.design('seat-schema'), queryFn: api.seatSchema, ...forever })
}
export function useTemplates(): UseQueryResult<Templates> {
  return useQuery({ queryKey: queryKeys.design('templates'), queryFn: api.templates, ...forever })
}
export function useModels(): UseQueryResult<Models> {
  return useQuery({ queryKey: queryKeys.design('models'), queryFn: api.models, ...forever })
}
export function useChannels(): UseQueryResult<Channel[]> {
  return useQuery({ queryKey: queryKeys.design('channels'), queryFn: api.channels, ...forever })
}
export function useDefaultTopology(): UseQueryResult<Topology> {
  return useQuery({ queryKey: queryKeys.design('default-topology'), queryFn: api.defaultTopology, ...forever })
}
