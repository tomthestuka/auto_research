// Row C of module ui_attention: the canvas. Compact run nodes (icon, name, status dot and word, time in state,
// cost), definition and model on hover and in the inspector; the legend lists only the states the tree holds; the
// selected node ringed; the runs sidebar collapses to an icon rail (shadcn's Sidebar), the choice kept, collapsed
// by default below 1280px unless the person chose otherwise (main's ruling 5).
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { openRun, unitNode } from '@/test/openRun'

const SIDEBAR_KEY = 'auto_research.sidebar'

/** matchMedia answering a viewport `width` pixels wide (min-width and max-width queries). */
function viewport(width: number) {
  window.matchMedia = ((query: string) => {
    const min = /min-width:\s*(\d+)px/.exec(query)
    const max = /max-width:\s*(\d+)px/.exec(query)
    const matches = (min ? width >= +min[1] : true) && (max ? width <= +max[1] : true)
    return { matches, media: query, onchange: null, addEventListener() {}, removeEventListener() {},
      addListener() {}, removeListener() {}, dispatchEvent: () => false }
  }) as unknown as typeof window.matchMedia
}

describe('row C — nodes and legend', () => {
  test('C1 a run node is compact: name, status, time in state, cost; no definition or model on the card', async () => {
    await openRun('/runs/r-live')
    const node = await unitNode('a1')
    await waitFor(() => expect(node).toHaveTextContent(/\b4m\b/))
    expect(node).toHaveTextContent('working')
    expect(node).toHaveTextContent('$0.42')
    expect(node).not.toHaveTextContent('analyst/m')
  })

  test('C1 definition and model show on hover', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.hover(await unitNode('a1'))
    expect(await screen.findByRole('tooltip')).toHaveTextContent('analyst · analyst/m')
  })

  test('C2 the root carries a "needs you" badge while its question is open, no "you" chip', async () => {
    await openRun('/runs/r-live')
    const root = await unitNode('reviewer')
    await waitFor(() => expect(root).toHaveTextContent(/needs you/))
    expect(root.textContent!.replace('needs you', '')).not.toMatch(/\byou\b/)
  })

  test('C3 the legend lists only the states the tree holds, with their counts', async () => {
    await openRun('/runs/r-live')
    await unitNode('a2')
    const legend = screen.getByRole('list', { name: 'Status legend' })
    await waitFor(() => expect(within(legend).getAllByRole('listitem').map((li) => li.textContent?.replace(/\s+/g, ' ').trim()))
      .toEqual(['Working 2', 'Waiting 1', 'Filed 2', 'Stopped 1']))
  })
})

describe('row C — the sidebar rail', () => {
  beforeEach(() => window.localStorage.removeItem(SIDEBAR_KEY))

  test('C4 the sidebar collapses to a rail and back; the choice is kept; the runs stay reachable', async () => {
    viewport(1440)
    const { user } = renderAt('/new')
    await user.click(await screen.findByRole('button', { name: 'Collapse sidebar' }))
    expect(window.localStorage.getItem(SIDEBAR_KEY)).toBe('closed')
    const nav = screen.getByRole('navigation', { name: 'Runs' })
    expect(within(nav).getByRole('link', { name: /Is the line at 6.4 keV broadened/ })).toBeInTheDocument()
    expect(within(nav).getByRole('link', { name: /New run/ })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Expand sidebar' }))
    expect(window.localStorage.getItem(SIDEBAR_KEY)).toBe('open')
  })

  test('C5 below 1280px the rail is the default; a choice the person made wins', async () => {
    viewport(1024)
    const narrow = renderAt('/new')
    expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
    narrow.unmount()
    window.localStorage.setItem(SIDEBAR_KEY, 'open')
    renderAt('/new')
    expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
  })

  test('C5 at 1280px and wider it opens by default', async () => {
    viewport(1440)
    renderAt('/new')
    expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
  })
})

describe('module ui_attention — the map\'s room beside an open panel (main\'s finding, 2026-12-08)', () => {
  beforeEach(() => window.localStorage.removeItem(SIDEBAR_KEY))

  test('an open panel folds the sidebar to its rail; closing it gives the sidebar back; the choice kept is untouched', async () => {
    viewport(1440)
    window.localStorage.setItem(SIDEBAR_KEY, 'open')
    const { user } = await openRun('/runs/r-live')
    expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
    await user.click(await unitNode('a1'))
    await screen.findByRole('region', { name: 'Session a1' })
    expect(await screen.findByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Close session' }))
    expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
    expect(window.localStorage.getItem(SIDEBAR_KEY)).toBe('open')
  })

  test('the person may open the sidebar again while a panel is open', async () => {
    viewport(1440)
    const { user } = await openRun('/runs/r-live?unit=a1')
    await screen.findByRole('region', { name: 'Session a1' })
    await user.click(await screen.findByRole('button', { name: 'Expand sidebar' }))
    expect(await screen.findByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Session a1' })).toBeInTheDocument()
  })
})
