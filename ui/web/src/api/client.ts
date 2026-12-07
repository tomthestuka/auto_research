// Contract C, one typed call per endpoint (row F). URLs are absolute, built on window.location.origin.
import type {
  AnswerBody, Channel, CheckBody, DesignSchemas, LaunchBody, LaunchCreated, Problem, Reply, RunSummary,
  SessionView, SteerBody, StatusBody, Template, Topology,
} from '@/types/api'

/** How often the runs list is refetched (main's ruling 9; also on window focus). */
export const RUNS_REFETCH_MS = 10_000

/** A non-2xx answer: `status` and the parsed JSON body (or the text when it is not JSON). */
export class ApiError extends Error {
  readonly status: number
  readonly body: unknown
  constructor(status: number, body: unknown, message: string) {
    super(message)
    this.status = status
    this.body = body
  }
}

const todo = (): never => {
  throw new Error('not implemented (row F)')
}

export function apiUrl(path: string): string { return todo() }
export async function listRuns(): Promise<RunSummary[]> { return todo() }
export async function getRun(runId: string): Promise<RunSummary> { return todo() }
export async function getSession(runId: string, instance: string): Promise<SessionView> { return todo() }
/** 201 → {run_id}; 409 → ApiError whose body is a `Duplicate`; 422 → ApiError whose body is `Problems`. */
export async function launchRun(body: LaunchBody): Promise<LaunchCreated> { return todo() }
export async function resumeRun(runId: string): Promise<Reply> { return todo() }
export async function answer(runId: string, body: AnswerBody): Promise<Reply> { return todo() }
export async function steer(runId: string, body: SteerBody): Promise<Reply> { return todo() }
export async function status(runId: string, body: StatusBody): Promise<Reply> { return todo() }
export async function stop(runId: string): Promise<Reply> { return todo() }
export async function designSchemas(): Promise<DesignSchemas> { return todo() }
export async function templates(): Promise<Template[]> { return todo() }
export async function channels(): Promise<Channel[]> { return todo() }
export async function defaultTopology(): Promise<Topology> { return todo() }
export async function runTopology(runId: string): Promise<Topology> { return todo() }
export async function check(body: CheckBody): Promise<Problem[]> { return todo() }
/** The report page of one version (`report.html`). */
export function reportUrl(runId: string, version: number): string { return todo() }
/** The message an ApiError carries for a person: the body's `detail`, `text` or `reason`, else the status. */
export function errorText(error: unknown): string { return todo() }
