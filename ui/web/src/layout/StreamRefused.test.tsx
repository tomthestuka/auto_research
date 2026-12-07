// Row F, added after the code: a stream the server refuses is not a silent blank. A 401 (the UI server restarted
// with a new cookie key) shows the sign-in page; any other refusal shows "Disconnected".
import { screen } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { renderAt } from '@/test/render'
import { server } from '@/test/server'

test('a stream refused with 401 shows the sign-in page', async () => {
  server.use(
    http.get('*/api/runs/:runId/events', () => HttpResponse.json({ detail: 'sign in' }, { status: 401 })),
    http.get('*/api/runs/:runId', () => HttpResponse.json({ detail: 'sign in' }, { status: 401 })),
  )
  renderAt('/runs/r-live')
  expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
})

test('a stream refused otherwise shows "Disconnected"', async () => {
  server.use(http.get('*/api/runs/:runId/events', () => HttpResponse.json({ detail: 'no such run' }, { status: 404 })))
  renderAt('/runs/r-live')
  expect(await screen.findByRole('status')).toHaveTextContent('Disconnected')
})
