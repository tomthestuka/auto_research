// The map's view beside an open floating panel (module ui_attention; main's finding on the after-shots, 2026-12-08,
// replacing row C's `fitPadding`, which gave the panel's room up to keep a 0.7 zoom and so left nodes under the
// panel at an unreadable size): the graph fits the part of the pane left of the panel when it reads there; else it is
// drawn at the readable zoom with the selected node in view, the rest a pan away.
import { READABLE_ZOOM, panelView, type Box } from './AgentMap'

const margin = { top: 60, bottom: 52, x: 32 }
const pane = { width: 952, height: 844 }
const inset = 424
/** The part of the pane the view may use: right of the left margin, left of the panel and its margin. */
const free = { left: margin.x, right: pane.width - inset - margin.x, top: margin.top, bottom: pane.height - margin.bottom }
const onScreen = (b: Box, v: { x: number; y: number; zoom: number }) =>
  ({ left: b.x * v.zoom + v.x, right: (b.x + b.width) * v.zoom + v.x, top: b.y * v.zoom + v.y, bottom: (b.y + b.height) * v.zoom + v.y })

test('no panel: the whole graph fits and is centred, never above zoom 1', () => {
  const graph = { x: 0, y: 0, width: 476, height: 240 }
  const v = panelView({ pane, inset: 0, margin, graph })
  expect(v.zoom).toBe(1)
  const s = onScreen(graph, v)
  expect(s.left - margin.x).toBeCloseTo(pane.width - margin.x - s.right, 5)
})

test('a panel open: a graph that reads beside it lies wholly left of it', () => {
  const graph = { x: 16, y: 16, width: 476, height: 240 }
  const v = panelView({ pane, inset, margin, graph })
  expect(v.zoom).toBeGreaterThanOrEqual(READABLE_ZOOM)
  const s = onScreen(graph, v)
  expect(s.left).toBeGreaterThanOrEqual(free.left - 1e-6)
  expect(s.right).toBeLessThanOrEqual(free.right + 1e-6)
  expect(s.top).toBeGreaterThanOrEqual(free.top - 1e-6)
  expect(s.bottom).toBeLessThanOrEqual(free.bottom + 1e-6)
})

test('a panel open: a graph too wide to read beside it is drawn readable, the selected node in view', () => {
  const graph = { x: 0, y: 0, width: 1200, height: 240 }
  const selected = { x: 700, y: 90, width: 196, height: 60 }
  const v = panelView({ pane, inset, margin, graph, focus: selected })
  expect(v.zoom).toBe(READABLE_ZOOM)
  const s = onScreen(selected, v)
  expect(s.left).toBeGreaterThanOrEqual(free.left - 1e-6)
  expect(s.right).toBeLessThanOrEqual(free.right + 1e-6)
})

test('a panel open, nothing selected: a graph too wide is drawn readable from its left edge (the root)', () => {
  const graph = { x: 10, y: 0, width: 1200, height: 240 }
  const v = panelView({ pane, inset, margin, graph })
  expect(v.zoom).toBe(READABLE_ZOOM)
  expect(onScreen(graph, v).left).toBeCloseTo(free.left, 5)
})

test('a selected node near the graph\'s edge leaves no empty band beside the graph', () => {
  const graph = { x: 0, y: 0, width: 1200, height: 240 }
  const first = { x: 0, y: 90, width: 196, height: 60 }
  const v = panelView({ pane, inset, margin, graph, focus: first })
  expect(onScreen(graph, v).left).toBeCloseTo(free.left, 5)
})
