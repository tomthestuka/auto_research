// Row C of module ui_attention, call C-2 (added after the code): the map's fit leaves room on the right for an open
// floating panel, as far as the graph still reads.
import { fitPadding } from './AgentMap'

const px = (v: unknown) => Number(String(v).replace('px', ''))

test('C-2 no panel: the margins alone', () => {
  expect(fitPadding('LR', 0, 1000, 800, { width: 400, height: 200 })).toEqual({ top: '60px', bottom: '52px', left: '32px', right: '32px' })
})

test('C-2 a panel on a wide map: its whole width is left free', () => {
  const p = fitPadding('LR', 424, 1400, 800, { width: 600, height: 200 }) as Record<string, string>
  expect(px(p.right)).toBe(32 + 424)
})

test('C-2 a panel on a narrow map: the room shrinks so the graph keeps a readable zoom (0.7)', () => {
  const p = fitPadding('LR', 424, 745, 800, { width: 700, height: 200 }) as Record<string, string>
  const free = 745 - px(p.left) - px(p.right)
  expect(free).toBeCloseTo(0.7 * 700, 5)
  expect(px(p.right)).toBeGreaterThan(32)
})

test('C-2 a graph already under the readable zoom keeps its full fit; an unmeasured pane takes the whole inset', () => {
  // full fit is 0.5 (height-bound): the panel may take what leaves the graph at that zoom
  const p = fitPadding('LR', 424, 700, 312, { width: 600, height: 400 }) as Record<string, string>
  expect(700 - 64 - (px(p.right) - 32)).toBeCloseTo(0.5 * 600, 5)
  expect(px((fitPadding('LR', 424, 0, 0, { width: 600, height: 400 }) as Record<string, string>).right)).toBe(32 + 424)
})
