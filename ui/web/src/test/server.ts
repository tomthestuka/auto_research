// The UI server mocked at the network edge (MSW). Every request is recorded for assertions.
import { http, HttpResponse } from 'msw'
import { setupServer } from 'msw/node'
import * as f from './fixtures'
import { streamHandler } from './stream'

export interface Recorded { method: string; path: string; body: unknown }
export const recorded: Recorded[] = []
export function resetRecorded(): void {
  recorded.length = 0
}
export function requestsTo(method: string, path: string | RegExp): Recorded[] {
  return recorded.filter((r) => r.method === method && (typeof path === 'string' ? r.path === path : path.test(r.path)))
}

const record = async (request: Request) => {
  const text = request.method === 'GET' ? '' : await request.clone().text()
  recorded.push({ method: request.method, path: new URL(request.url).pathname, body: text ? JSON.parse(text) : null })
}

export const handlers = [
  streamHandler,
  http.all('*', async ({ request }) => {
    await record(request)
  }),
  http.get('*/api/runs', () => HttpResponse.json(f.runs)),
  http.get('*/api/runs/:runId', ({ params }) => {
    const run = f.runs.find((r) => r.run_id === params.runId)
    return run ? HttpResponse.json(run) : HttpResponse.json({ detail: 'no such run' }, { status: 404 })
  }),
  http.get('*/api/runs/:runId/units/:instance/session', () => HttpResponse.json(f.session)),
  http.get('*/api/runs/:runId/topology', () => HttpResponse.json(f.pastTopology)),
  http.post('*/api/runs', () => HttpResponse.json({ run_id: 'r-new' }, { status: 201 })),
  http.post('*/api/runs/:runId/resume', () => HttpResponse.json({ ok: true, text: 'resuming' })),
  http.post('*/api/runs/:runId/answer', () => HttpResponse.json({ ok: true, text: 'answer delivered' })),
  http.post('*/api/runs/:runId/steer', () => HttpResponse.json({ ok: true, text: 'steer delivered' })),
  http.post('*/api/runs/:runId/status', () => HttpResponse.json({ ok: true, text: 'All units working.' })),
  http.post('*/api/runs/:runId/stop', () => HttpResponse.json({ ok: true, text: 'stop acknowledged' })),
  http.get('*/api/design/schemas', () => HttpResponse.json(f.designSchemas)),
  http.get('*/api/design/templates', () => HttpResponse.json(f.templates)),
  http.get('*/api/design/channels', () => HttpResponse.json(f.channels)),
  http.get('*/api/design/default-topology', () => HttpResponse.json(f.defaultTopology)),
  http.post('*/api/design/check', () => HttpResponse.json([])),
]

export const server = setupServer(...handlers)
