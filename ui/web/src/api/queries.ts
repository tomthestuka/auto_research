// react-query hooks and keys (row F).
import { useQueryClient, useQuery, type UseQueryResult } from '@tanstack/react-query'
import { useEffect, useRef } from 'react'
import { useRunView } from '@/store/runView'
import type { Channel, DesignSchemas, LinkActivity, LinkBrief, LinkEntry, Models, RunListItem, Templates, Topology, UnitSession } from '@/types/api'
import * as api from './client'

export const queryKeys = {
  runs: ['runs'] as const,
  run: (runId: string) => ['runs', runId] as const,
  session: (runId: string, instance: string) => ['runs', runId, 'session', instance] as const,
  design: (what: 'schemas' | 'seat-schema' | 'templates' | 'models' | 'channels' | 'default-topology') => ['design', what] as const,
  linkActivity: (runId: string, link: string) => ['runs', runId, 'link', link, 'activity'] as const,
  linkBrief: (runId: string, link: string, call: string | null, index: number | null) =>
    ['runs', runId, 'link', link, 'brief', call, index] as const,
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

/** One link's coder activity; idle while no link is chosen. Fetched whole once; then each `link` update that moves the
 *  link's `last_seq` (its latest coder line) fetches only what came after the one the data stands at (`?after=`) and
 *  merges it by entry seq (a tool use completes in place). One fetch at a time, in order. */
export function useLinkActivity(runId: string, link: string | null): UseQueryResult<LinkActivity> {
  const client = useQueryClient()
  const lastSeq = useRunView((s) => (link === null ? null : (s.runs[runId]?.links[link]?.last_seq ?? null)))
  const key = queryKeys.linkActivity(runId, link ?? '')
  // the `last_seq` the held data stands at (read when its whole fetch started), and the fetches' queue
  const at = useRef<number | null>(null)
  const queue = useRef<Promise<void>>(Promise.resolve())
  const query = useQuery({
    queryKey: key,
    queryFn: () => {
      at.current = useRunView.getState().runs[runId]?.links[link as string]?.last_seq ?? 0
      return api.getLinkActivity(runId, link as string)
    },
    enabled: link !== null,
  })
  const loaded = query.isSuccess
  useEffect(() => {
    if (link === null || !loaded || lastSeq === null || at.current === null || lastSeq <= at.current) return
    const from = at.current
    at.current = lastSeq
    queue.current = queue.current.then(async () => {
      try {
        const more = await api.getLinkActivity(runId, link, from)
        client.setQueryData<LinkActivity>(key, (held) => (held ? { ...held, entries: merged(held.entries, more.entries) } : more))
      } catch {
        // a miss leaves a gap: read the whole again
        at.current = null
        void client.invalidateQueries({ queryKey: key, exact: true })
      }
    })
    // `key` is `runId` and `link`
  }, [client, runId, link, loaded, lastSeq])
  return query
}

/** One link's brief, read by the server from its holder's author_chain call row on the ledger (so a compacted
 *  session does not hide it); idle while no link is chosen. Fetched again when the link's `call` or `brief_index`
 *  changes, never otherwise: a filed brief does not change. */
export function useLinkBrief(runId: string, link: string | null): UseQueryResult<LinkBrief> {
  const filed = useRunView((s) => (link === null ? null : (s.runs[runId]?.links[link] ?? null)))
  const call = filed?.call ?? null
  const index = filed?.brief_index ?? null
  return useQuery({
    queryKey: queryKeys.linkBrief(runId, link ?? '', call, index),
    queryFn: () => api.getLinkBrief(runId, link as string),
    enabled: link !== null,
    staleTime: Infinity,
  })
}

/** `held` with `more` in it: an entry of the same seq is replaced (a tool use gains its result), the rest appended; in seq order. */
function merged(held: LinkEntry[], more: LinkEntry[]): LinkEntry[] {
  const bySeq = new Map(held.map((e) => [e.seq, e]))
  for (const e of more) bySeq.set(e.seq, e)
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq)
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
