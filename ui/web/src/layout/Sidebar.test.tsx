// Row F2, added after the code (review ui_web_F2 findings 3 and 5): day groups, the theme choice kept, and an
// open run the list does not hold yet.
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { openConnections } from '@/test/stream'
import { dayOf } from './AppShell'

test('a run falls in Today, Yesterday or Earlier by local calendar day', () => {
  const now = new Date(2026, 11, 7, 0, 30)
  expect(dayOf(new Date(2026, 11, 7, 0, 5).toISOString(), now)).toBe('Today')
  expect(dayOf(new Date(2026, 11, 6, 23, 55).toISOString(), now)).toBe('Yesterday')
  expect(dayOf(new Date(2026, 11, 5, 12, 0).toISOString(), now)).toBe('Earlier')
  expect(dayOf(null, now)).toBe('Earlier')
})

test('the theme chosen is kept for the next visit', async () => {
  window.localStorage.removeItem('auto_research.theme')
  const { user } = renderAt('/new')
  await user.click(await screen.findByRole('button', { name: 'Dark theme' }))
  expect(window.localStorage.getItem('auto_research.theme')).toBe('dark')
  expect(screen.getByRole('button', { name: 'Dark theme' })).toHaveAttribute('aria-pressed', 'true')
  await user.click(screen.getByRole('button', { name: 'Light theme' }))
  expect(window.localStorage.getItem('auto_research.theme')).toBe('light')
})

test('an open run the list does not hold yet has its own entry with its live state', async () => {
  renderAt('/runs/r-new')
  await waitFor(() => expect(openConnections('r-new')).toHaveLength(1))
  openConnections('r-new')[0].send('run', 1, { state: 'running', cost_usd: 0.5 })
  const nav = await screen.findByRole('navigation', { name: 'Runs' })
  const link = await within(nav).findByRole('link', { name: /r-new/ })
  await waitFor(() => expect(within(link).getByRole('img', { name: 'running' })).toBeInTheDocument())
  expect(link).toHaveAttribute('aria-current', 'page')
})
