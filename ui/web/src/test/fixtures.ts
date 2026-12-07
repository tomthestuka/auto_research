// Contract-C shaped data for tests. Run, unit, conversation and session shapes follow ui/server/openapi.json and
// auto_research.schemas.run_view; the design payloads (`design.fixture.json`) were captured from production's
// run_access (seat_schema, templates, schemas, default_topology, models) on 2026-12-07.
import type {
  Channel, ConversationEntry, DesignSchemas, Models, RunSummary, SessionView, Templates, Topology, UnitUpdate,
} from '@/types/api'
import design from './design.fixture.json'

export const runs: RunSummary[] = [
  { id: 'r-live', question: 'Is the line at 6.4 keV broadened?', started: '2026-12-07T10:00:00Z', state: 'running',
    attended: true, channel: 'ui', cost_usd: 1.234, error: null, resumable: false, reports: [1] },
  { id: 'r-stopped', question: 'Measure the polarization degree', started: '2026-12-06T09:00:00Z', state: 'stopped',
    attended: true, channel: 'ui', cost_usd: 3.5, error: null, resumable: true, reports: [] },
  { id: 'r-done', question: 'Fit the spectrum of Cyg X-1', started: '2026-12-05T08:00:00Z', state: 'finished',
    attended: false, channel: 'none', cost_usd: 12.0, error: null, resumable: false, reports: [1, 2] },
]

export const runById = (id: string): RunSummary => runs.find((r) => r.id === id)!

const unit = (instance: string, parent: string | null, definition: string, status: UnitUpdate['status'],
  extra: Partial<UnitUpdate> = {}): UnitUpdate => ({
  instance, parent, definition, kind: 'unit', model: `${definition}/m`, status, cost_usd: 0.1, stopped_by: null,
  can_steer: status !== 'stopped', ...extra,
})

export const units: UnitUpdate[] = [
  unit('reviewer', null, 'reviewer', 'waiting'),
  unit('overseer', null, 'overseer', 'filed', { kind: 'overseer', can_steer: false, cost_usd: 0.3 }),
  unit('librarian_io', 'reviewer', 'librarian_io', 'filed'),
  unit('analyst_lead', 'reviewer', 'analyst', 'working'),
  unit('a1', 'analyst_lead', 'analyst', 'working', { cost_usd: 0.42 }),
  unit('a2', 'analyst_lead', 'analyst', 'stopped', { stopped_by: 'analyst_lead', can_steer: false }),
  unit('analyst_lead_l1_colead', 'analyst_lead', 'colead', 'filed', { kind: 'colead', can_steer: false }),
]

const plain = (text: string) => [{ type: 'plain' as const, text }]

export const conversation: ConversationEntry[] = [
  { seq: 3, kind: 'question', sender: 'reviewer', at: '2026-12-07T10:01:00Z',
    text: plain('Which energy band should the fit use?'), query_id: 'q1', open: true, source: null, version: null },
  { seq: 9, kind: 'report', sender: 'reviewer', at: '2026-12-07T10:30:00Z',
    text: [{ type: 'plain', text: 'The width is ' }, { type: 'box', kind: 'evidence', shown: '0.21', handle: 'a1:r3#/sigma', locator: null },
      { type: 'plain', text: ' keV.' }], query_id: 'report-v1', open: false, source: null, version: 1 },
  { seq: 11, kind: 'reply', sender: 'human', at: '2026-12-07T10:35:00Z',
    text: plain('Thanks; now try 2-8 keV.'), query_id: 'report-v1', open: null, source: 'telegram', version: null },
]

export const session: SessionView = {
  run_id: 'r-live', instance: 'a1', cost_usd: 0.42,
  turns: [{
    id: 'brief/1', event: 'unit.turn', task_receipt: 'a1:i1',
    entries: [
      { kind: 'user', segments: plain('Fit the line width.'), name: null, call_id: null, arguments: null, is_error: false },
      { kind: 'assistant', segments: plain('I will **fit** the spectrum.'), name: null, call_id: null, arguments: null, is_error: false },
      { kind: 'tool_call', segments: [], name: 'research_toolkit.xspec_utils.run_fit', call_id: 'c1', arguments: { model: 'gauss' }, is_error: false },
      { kind: 'tool_result', segments: plain('fit converged, chi2 1.02'), name: 'research_toolkit.xspec_utils.run_fit', call_id: 'c1', arguments: null, is_error: false },
      { kind: 'user', segments: plain('Record: the fit converged.'), name: null, call_id: null, arguments: null, is_error: false },
      { kind: 'assistant', segments: [{ type: 'plain', text: 'Width ' }, { type: 'box', kind: 'evidence', shown: '0.21', handle: 'a1:r3#/sigma', locator: null }],
        name: null, call_id: null, arguments: null, is_error: false },
    ],
  }],
}

export const designSchemas = design.schemas as unknown as DesignSchemas
export const seatSchema = design.seatSchema as Record<string, unknown>
export const templates = design.templates as unknown as Templates
export const models = design.models as Models
export const defaultTopology = design.defaultTopology as unknown as Topology

export const channels: Channel[] = [
  { name: 'ui', available: true, why: null },
  { name: 'none', available: true, why: null },
  { name: 'cli', available: false, why: 'a detached run has no terminal' },
  { name: 'telegram', available: false, why: 'unset: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID' },
]

/** A past run's topology: the root and one analyst whose edits name a whole reach with `environments: "all"`
 *  (the string branch of `ReachSpec.environments`, `anyOf [array, "all"]`). */
export const pastTopology: Topology = {
  schema_version: 1, name: 'reach_team',
  seats: [
    { name: 'reviewer', definition: 'reviewer', parent: null, human: true, brief: null, edits: {} },
    { name: 'worker', definition: 'analyst', parent: 'reviewer', human: false, brief: 'Fit the spectrum.',
      edits: { reach: { read: ['runs', 'software'], write: ['own'], stores: { db: 'producer' }, network: true, environments: 'all' } } },
  ],
  caps: { max_agents: null, max_depth: null, max_briefs: null },
}

export const unitById = (instance: string): UnitUpdate => units.find((u) => u.instance === instance)!
/** A run event's data: the stream sends the run's state and cost only (`RunUpdate`). */
export const runUpdate = (id: string) => ({ state: runById(id).state, cost_usd: runById(id).cost_usd ?? 0 })
