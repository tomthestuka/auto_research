// Contract-C shaped data for tests (hand-kept until ui/server/openapi.json lands).
import type {
  Channel, ConversationEntry, DesignSchemas, RunSummary, SessionView, Template, Topology, UnitView,
} from '@/types/api'

export const runs: RunSummary[] = [
  { run_id: 'r-live', question: 'Is the line at 6.4 keV broadened?', started: '2026-12-07T10:00:00Z',
    state: 'running', attended: true, channel: 'ui', cost_usd: 1.234, resumable: false, reports: [1] },
  { run_id: 'r-stopped', question: 'Measure the polarization degree', started: '2026-12-06T09:00:00Z',
    state: 'stopped', attended: true, channel: 'ui', cost_usd: 3.5, resumable: true, reports: [] },
  { run_id: 'r-done', question: 'Fit the spectrum of Cyg X-1', started: '2026-12-05T08:00:00Z',
    state: 'finished', attended: false, channel: null, cost_usd: 12.0, resumable: false, reports: [1, 2] },
]

const unit = (instance: string, parent: string | null, definition: string, status: UnitView['status'],
  extra: Partial<UnitView> = {}): UnitView => ({
  instance, parent, definition, model: `${definition}/m`, status, cost_usd: 0.1, stopped_by: null,
  can_steer: status !== 'stopped', ...extra,
})

export const units: UnitView[] = [
  unit('reviewer', null, 'reviewer', 'waiting'),
  unit('librarian_io', 'reviewer', 'librarian_io', 'filed'),
  unit('analyst_lead', 'reviewer', 'analyst', 'working'),
  unit('a1', 'analyst_lead', 'analyst', 'working', { cost_usd: 0.42 }),
  unit('a2', 'analyst_lead', 'analyst', 'stopped', { stopped_by: 'analyst_lead', can_steer: false }),
]

const text = (t: string) => [{ type: 'text' as const, text: t }]

export const conversation: ConversationEntry[] = [
  { seq: 3, kind: 'question', sender: 'reviewer', at: '2026-12-07T10:01:00Z',
    segments: text('Which energy band should the fit use?'), query_id: 'q1', open: true, source: null, version: null },
  { seq: 9, kind: 'report', sender: 'reviewer', at: '2026-12-07T10:30:00Z',
    segments: [{ type: 'text', text: 'The width is ' }, { type: 'box', kind: 'evidence', shown: '0.21', handle: 'a1:r3#/sigma' },
      { type: 'text', text: ' keV.' }], query_id: null, open: null, source: null, version: 1 },
  { seq: 11, kind: 'reply', sender: 'human', at: '2026-12-07T10:35:00Z',
    segments: text('Thanks; now try 2-8 keV.'), query_id: null, open: null, source: 'telegram', version: null },
]

export const session: SessionView = {
  instance: 'a1', definition: 'analyst', model: 'analyst/m', cost_usd: 0.42,
  turns: [{
    key: 'brief/1', started: '2026-12-07T10:05:00Z', cost_usd: 0.42,
    items: [
      { type: 'brief', sender: 'analyst_lead', to: 'a1', segments: text('Fit the line width.') },
      { type: 'model_text', segments: text('I will **fit** the spectrum.') },
      { type: 'tool_call', call_id: 'c1', tool: 'research_toolkit.xspec_utils.run_fit', arguments: { model: 'gauss' },
        result: { segments: text('fit converged, chi2 1.02'), is_error: false } },
      { type: 'compaction', segments: text('Record: the fit converged.') },
      { type: 'report', report_kind: 'analyst_report', status: 'succeeded',
        segments: [{ type: 'text', text: 'Width ' }, { type: 'box', kind: 'evidence', shown: '0.21', handle: 'a1:r3#/sigma' }] },
    ],
  }],
}

const nullable = (t: object, title: string) => ({ anyOf: [t, { type: 'null' }], default: null, title })

export const designSchemas: DesignSchemas = {
  request: {
    title: 'ResearchRequest', type: 'object', required: ['question'],
    properties: {
      question: { type: 'string', title: 'Question' },
      context: nullable({ type: 'string' }, 'Context'),
      constraints: { type: 'array', items: { type: 'string' }, title: 'Constraints' },
    },
  },
  seat: {
    title: 'SeatSpec', type: 'object', required: ['name', 'definition'],
    properties: {
      name: { type: 'string', title: 'Name' },
      definition: { type: 'string', title: 'Definition', enum: ['analyst', 'librarian_io', 'reviewer'] },
      parent: nullable({ type: 'string' }, 'Parent'),
      human: { type: 'boolean', title: 'Human', default: false },
      brief: nullable({ type: 'string' }, 'Brief'),
      edits: {
        type: 'object', title: 'Edits',
        properties: {
          summary: { type: 'string', title: 'Summary' },
          model: { type: 'string', title: 'Model', enum: ['analyst/claude_opus_5', 'analyst/claude_sonnet_5', 'reviewer/claude_fable_5', 'librarian_io/claude_sonnet_5'] },
          grant: {
            type: 'object', title: 'Grant',
            properties: {
              spawn: { type: 'array', title: 'May spawn', uniqueItems: true, items: { type: 'string', enum: ['analyst', 'librarian_io', 'reviewer'] } },
              author_tools: { type: 'array', title: 'Authors tools into', uniqueItems: true, items: { type: 'string', enum: ['research_toolkit'] } },
            },
          },
        },
      },
    },
  },
  caps: {
    title: 'TopologyCaps', type: 'object',
    properties: {
      max_agents: nullable({ type: 'integer' }, 'Max agents'),
      max_depth: nullable({ type: 'integer' }, 'Max depth'),
      max_briefs: nullable({ type: 'integer' }, 'Max briefs'),
    },
  },
  topology: { title: 'Topology', type: 'object' },
}

export const templates: Template[] = [
  { name: 'reviewer', summary: 'Scopes the request and reviews the results.', grant: { spawn: ['analyst', 'librarian_io', 'reviewer'], author_tools: [] } },
  { name: 'librarian_io', summary: 'Reads the literature.', grant: { spawn: ['analyst', 'librarian_io', 'reviewer'], author_tools: [] } },
  { name: 'analyst', summary: 'Runs analyses on the data.', grant: { spawn: ['analyst', 'librarian_io', 'reviewer'], author_tools: [] } },
]

export const channels: Channel[] = [
  { name: 'ui', attended: true },
  { name: 'telegram', attended: true },
  { name: 'none', attended: false },
]

export const defaultTopology: Topology = {
  schema_version: 1, name: 'default',
  seats: [
    { name: 'reviewer', definition: 'reviewer', parent: null, human: true, brief: null, edits: { model: 'reviewer/claude_fable_5' } },
    { name: 'librarian_io', definition: 'librarian_io', parent: 'reviewer', human: false, brief: null, edits: { model: 'librarian_io/claude_sonnet_5' } },
    { name: 'analyst_lead', definition: 'analyst', parent: 'reviewer', human: false, brief: 'You coordinate the analysis.',
      edits: { model: 'analyst/claude_opus_5', grant: { spawn: ['analyst'], author_tools: ['research_toolkit'] } } },
  ],
  caps: { max_agents: null, max_depth: null, max_briefs: null },
}

/** A past run's topology: one seat only. */
export const pastTopology: Topology = {
  schema_version: 1, name: 'reviewer_only',
  seats: [{ name: 'reviewer', definition: 'reviewer', parent: null, human: true, brief: null, edits: {} }],
  caps: { max_agents: null, max_depth: null, max_briefs: null },
}
