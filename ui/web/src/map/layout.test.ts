// Row F: auto-layout (F5).
import { xtest } from '@/test/xfail'
import { layoutGraph } from './layout'
import type { MapEdge, MapNode } from './types'

const nodes: MapNode[] = ['reviewer', 'librarian_io', 'analyst_lead', 'a1', 'a2'].map((id) => ({ id, label: id }))
const edges: MapEdge[] = [
  { from: 'reviewer', to: 'librarian_io', kind: 'solid' },
  { from: 'reviewer', to: 'analyst_lead', kind: 'solid' },
  { from: 'analyst_lead', to: 'a1', kind: 'solid' },
  { from: 'analyst_lead', to: 'a2', kind: 'solid' },
]

describe('row F — layout', () => {
  xtest('F5 every node is placed; children lie below their parents', () => {
    const placed = Object.fromEntries(layoutGraph(nodes, edges).map((p) => [p.id, p]))
    expect(Object.keys(placed).sort()).toEqual(nodes.map((n) => n.id).sort())
    for (const e of edges) expect(placed[e.to].y).toBeGreaterThan(placed[e.from].y)
    expect(placed.a1.y).toBe(placed.a2.y)
    expect(placed.a1.x).not.toBe(placed.a2.x)
  })

  xtest('F5 the same input gives the same layout', () => {
    expect(layoutGraph(nodes, edges)).toEqual(layoutGraph([...nodes], [...edges]))
  })
})
