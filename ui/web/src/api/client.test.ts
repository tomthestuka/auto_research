// Row F: the typed client over contract C.
import { http, HttpResponse } from 'msw'
import { xtest } from '@/test/xfail'
import { server, requestsTo } from '@/test/server'
import * as f from '@/test/fixtures'
import { useAuth } from '@/store/auth'
import { ApiError, errorText, launchRun, listRuns, reportUrl, steer } from './client'
import { formatCost } from '@/common/Cost'

describe('row F — client', () => {
  xtest('F6 listRuns reads GET /api/runs on the page origin', async () => {
    expect(await listRuns()).toEqual(f.runs)
    expect(requestsTo('GET', '/api/runs')).toHaveLength(1)
  })

  xtest('F6 a POST sends its JSON body to the run path', async () => {
    expect(await steer('r-live', { to: 'a1', text: 'use 2-8 keV' })).toEqual({ ok: true, text: 'steer delivered' })
    expect(requestsTo('POST', '/api/runs/r-live/steer')[0].body).toEqual({ to: 'a1', text: 'use 2-8 keV' })
  })

  xtest('F6 a 409 rejects with ApiError holding the parsed body', async () => {
    server.use(http.post('*/api/runs', () => HttpResponse.json({ duplicate: 'running', run_id: 'r-live' }, { status: 409 })))
    const error = await launchRun({ request: { question: 'q', context: null, constraints: [] }, topology: f.defaultTopology, channel: 'ui' })
      .catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect((error as ApiError).status).toBe(409)
    expect((error as ApiError).body).toEqual({ duplicate: 'running', run_id: 'r-live' })
  })

  xtest('F6 errorText gives the server message, else the status', async () => {
    expect(errorText(new ApiError(500, { detail: 'ledger unreadable' }, 'x'))).toBe('ledger unreadable')
    expect(errorText(new ApiError(409, { ok: false, text: 'the run is unattended' }, 'x'))).toBe('the run is unattended')
    expect(errorText(new ApiError(502, 'Bad Gateway', 'x'))).toMatch(/502/)
  })

  xtest('F4 a 401 marks the browser signed out', async () => {
    server.use(http.get('*/api/runs', () => HttpResponse.json({ detail: 'sign in' }, { status: 401 })))
    await expect(listRuns()).rejects.toBeInstanceOf(ApiError)
    expect(useAuth.getState().signedOut).toBe(true)
  })

  xtest('F6 reportUrl names the version folder report page', () => {
    expect(reportUrl('r-done', 2)).toBe(`${window.location.origin}/api/runs/r-done/reports/2/report.html`)
  })

  xtest('F5 formatCost: dollars to the cent, "<$0.01" below a cent', () => {
    expect(formatCost(1.234)).toBe('$1.23')
    expect(formatCost(0)).toBe('$0.00')
    expect(formatCost(0.004)).toBe('<$0.01')
  })
})
