// Row C of module ui_attention, tests added after the code from its review (logs/dev/reviews/ui_attention_C.md):
// the first Escape after a keyboard select closes the inspector; the overseer chip; the sidebar rail's state,
// its links' whole names, the breakpoint followed while nothing is chosen, a stored choice winning when wide.
import { act, screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { openRun, unitNode } from '@/test/openRun'

const SIDEBAR_KEY = 'auto_research.sidebar'

/** matchMedia for a viewport `width` pixels wide whose change listeners `resize` calls. */
function viewport(width: number) {
  const listeners = new Set<() => void>()
  let current = width
  window.matchMedia = ((query: string) => {
    const min = /min-width:\s*(\d+)px/.exec(query)
    return {
      get matches() { return min ? current >= +min[1] : true },
      media: query, onchange: null,
      addEventListener: (_: string, cb: () => void) => listeners.add(cb),
      removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
      addListener: (cb: () => void) => listeners.add(cb), removeListener: (cb: () => void) => listeners.delete(cb),
      dispatchEvent: () => false,
    }
  }) as unknown as typeof window.matchMedia
  return { resize(to: number) { current = to; act(() => listeners.forEach((cb) => cb())) } }
}

beforeEach(() => window.localStorage.removeItem(SIDEBAR_KEY))

test('C-review a node chosen by keyboard: its tooltip closes, so the first Escape closes the inspector', async () => {
  const { user } = await openRun('/runs/r-live')
  const node = await unitNode('a1')
  act(() => node.focus())
  expect(await screen.findByRole('tooltip')).toHaveTextContent('analyst · analyst/m')
  await user.keyboard('{Enter}')
  expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Session a1' })).not.toBeInTheDocument())
})

test('C-review the overseer chip: its region, a button opening its inspector, pressed while open', async () => {
  const { user } = await openRun('/runs/r-live')
  await unitNode('a1')
  const chip = screen.getByRole('region', { name: 'Overseer' })
  expect(within(chip).getByRole('img', { name: 'filed' })).toBeInTheDocument()
  expect(chip).toHaveTextContent('$0.30')
  const button = within(chip).getByRole('button')
  expect(button).toHaveAttribute('aria-pressed', 'false')
  await user.click(button)
  await waitFor(() => expect(screen.getByTestId('location')).toHaveTextContent('?unit=overseer'))
  expect(within(screen.getByRole('region', { name: 'Overseer' })).getByRole('button')).toHaveAttribute('aria-pressed', 'true')
})

test('C-review collapsing flips the button; on the rail a run link keeps its whole name', async () => {
  viewport(1440)
  const { user } = renderAt('/new')
  await user.click(await screen.findByRole('button', { name: 'Collapse sidebar' }))
  expect(screen.getByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Collapse sidebar' })).not.toBeInTheDocument()
  const nav = screen.getByRole('navigation', { name: 'Runs' })
  expect(within(nav).getByRole('link', { name: /Is the line at 6.4 keV broadened\?.*running.*\$1\.23.*needs you/i })).toBeInTheDocument()
})

test('C-review with nothing chosen the sidebar follows the breakpoint; a stored "closed" wins when wide', async () => {
  const screenSize = viewport(1440)
  const view = renderAt('/new')
  expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
  screenSize.resize(1024)
  expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
  screenSize.resize(1440)
  expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
  view.unmount()
  window.localStorage.setItem(SIDEBAR_KEY, 'closed')
  renderAt('/new')
  expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
})
