// Contract C, one typed call per endpoint (row F). URLs are absolute, built on window.location.origin.
import { useAuth } from '@/store/auth'
import type {
  AnnounceBody, AnswerBody, Channel, DesignSchemas, Launched, LinkActivity, LinkBrief, Models, Problem, RunListItem, SteerBody, StatusBody,
  TalkReply, Templates, Topology, UnitSession,
} from '@/types/api'
import type { DesignCheck, DesignLaunch } from '@/types/view'

/** How often the runs list is refetched (main's ruling 9; also on window focus). */
export const RUNS_REFETCH_MS = 10_000

/** A non-2xx answer: `status` and the parsed JSON body (or the text when it is not JSON). */
export class ApiError extends Error {
  readonly status: number
  readonly body: unknown
  constructor(status: number, body: unknown, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }
}

/** `path` (starting with `/`) on the page's own origin. */
export function apiUrl(path: string): string {
  return new URL(path, window.location.origin).toString()
}

const seg = encodeURIComponent

async function call<T>(method: 'GET' | 'POST', path: string, body?: unknown): Promise<T> {
  const response = await fetch(apiUrl(path), {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? { Accept: 'application/json' } : { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await response.text()
  let parsed: unknown = text
  if (text) {
    try {
      parsed = JSON.parse(text)
    } catch {
      parsed = text
    }
  }
  if (!response.ok) {
    if (response.status === 401) useAuth.getState().setSignedOut(true)
    const error = new ApiError(response.status, parsed, '')
    error.message = `${method} ${path}: ${errorText(error)}`
    throw error
  }
  return parsed as T
}

const get = <T>(path: string) => call<T>('GET', path)
const post = <T>(path: string, body: unknown = {}) => call<T>('POST', path, body)

export async function listRuns(): Promise<RunListItem[]> { return get('/api/runs') }
export async function getRun(runId: string): Promise<RunListItem> { return get(`/api/runs/${seg(runId)}`) }
export async function getSession(runId: string, instance: string): Promise<UnitSession> {
  return get(`/api/runs/${seg(runId)}/units/${seg(instance)}/session`)
}
/** A coding link's coder activity in ledger order, or with `after` only the entries written or completed after that
 *  ledger sequence. The link id holds a `/` and a `#`: it is encoded whole. */
export async function getLinkActivity(runId: string, link: string, after?: number): Promise<LinkActivity> {
  return get(`/api/runs/${seg(runId)}/links/${seg(link)}/activity${after === undefined ? '' : `?after=${after}`}`)
}
/** A link's brief as its holder filed it, read from the holder's author_chain call row; 404 → ApiError (no such link). */
export async function getLinkBrief(runId: string, link: string): Promise<LinkBrief> {
  return get(`/api/runs/${seg(runId)}/links/${seg(link)}/brief`)
}
/** 201 → {run_id}; 409 → ApiError whose body is a `Duplicate`; 422 → ApiError whose body is `Problems`. */
export async function launchRun(body: DesignLaunch): Promise<Launched> { return post('/api/runs', body) }
/** 202 → {run_id}; a refusal → ApiError (404 or 409) whose body is `{reason}`. */
export async function resumeRun(runId: string): Promise<Launched> { return post(`/api/runs/${seg(runId)}/resume`) }
export async function answer(runId: string, body: AnswerBody): Promise<TalkReply> { return post(`/api/runs/${seg(runId)}/answer`, body) }
/** The human's words to every live agent of the team (the dock's box; module announce). */
export async function announce(runId: string, body: AnnounceBody): Promise<TalkReply> { return post(`/api/runs/${seg(runId)}/announce`, body) }
export async function steer(runId: string, body: SteerBody): Promise<TalkReply> { return post(`/api/runs/${seg(runId)}/steer`, body) }
export async function status(runId: string, body: StatusBody): Promise<TalkReply> { return post(`/api/runs/${seg(runId)}/status`, body) }
export async function stop(runId: string): Promise<TalkReply> { return post(`/api/runs/${seg(runId)}/stop`) }
/** The JSON Schemas of `Topology`, `SeatSpec` and `UnitDefinition`, by name. */
export async function designSchemas(): Promise<DesignSchemas> { return get('/api/design/schemas') }
/** The seat form's schema: the editable fields only, their choices filled (Q8). */
export async function seatSchema(): Promise<Record<string, unknown>> { return get('/api/design/seat-schema') }
/** The unit templates, keyed by definition name. */
export async function templates(): Promise<Templates> { return get('/api/design/templates') }
/** The members a seat may run, by model role. */
export async function models(): Promise<Models> { return get('/api/design/models') }
/** The human channels, each with whether it is available now and why not. */
export async function channels(): Promise<Channel[]> { return get('/api/design/channels') }
export async function defaultTopology(): Promise<Topology> { return get('/api/design/default-topology') }
/** The topology a past run was launched with. */
export async function runTopology(runId: string): Promise<Topology> { return get(`/api/design/runs/${seg(runId)}/topology`) }
export async function check(body: DesignCheck): Promise<Problem[]> { return post('/api/design/check', body) }

/** The report page of one version (`report.html`). */
export function reportUrl(runId: string, version: number): string {
  return apiUrl(`/api/runs/${seg(runId)}/reports/${version}/report.html`)
}

/** The message an ApiError carries for a person: the body's `detail`, `text` or `reason`, its `problems`
 *  (path: message), else the status. */
export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    const body = error.body
    if (body && typeof body === 'object') {
      for (const key of ['detail', 'text', 'reason'] as const) {
        const value = (body as Record<string, unknown>)[key]
        if (typeof value === 'string' && value) return value
        // FastAPI's request validation: `detail` is a list of {msg, loc}
        if (key === 'detail' && Array.isArray(value)) {
          const msgs = value.map((d) => (d && typeof d === 'object' ? (d as { msg?: unknown }).msg : d)).filter((m) => typeof m === 'string')
          if (msgs.length) return msgs.join('; ')
        }
      }
    }
    // a refused body (422): the server's `Problems`
    const problems = body && typeof body === 'object' ? (body as { problems?: unknown }).problems : undefined
    if (Array.isArray(problems) && problems.length) {
      return problems.map((p) => (p && typeof p === 'object' ? `${(p as { path?: string }).path ?? ''}: ${(p as { message?: string }).message ?? ''}` : String(p))).join('; ')
    }
    if (typeof body === 'string' && body && body.length <= 200 && !body.includes('<')) {
      return `the server answered ${error.status}: ${body}`
    }
    return `the server answered ${error.status}`
  }
  if (error instanceof Error) return error.message || String(error)
  return String(error)
}
