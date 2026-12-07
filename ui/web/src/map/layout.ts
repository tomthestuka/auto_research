// Auto-layout (row F): @dagrejs/dagre, top to bottom, deterministic; no stored positions.
import { Graph, layout } from '@dagrejs/dagre'
import type { MapEdge, MapNode } from './types'

export interface Placed { id: string; x: number; y: number; width: number; height: number }

/** Node sizes the map draws at (StatusNode fills them). */
export const NODE_SIZE = { width: 200, height: 76 } as const
export const GHOST_SIZE = { width: 140, height: 36 } as const

/** Top-left positions: children below their parents, siblings side by side in the order given. The same input
 *  gives the same output (dagre is deterministic given the insertion order). An edge naming an unknown node is
 *  left out, so a unit whose parent has not arrived yet is drawn as a root until it does. */
export function layoutGraph(nodes: MapNode[], edges: MapEdge[]): Placed[] {
  const g = new Graph({ multigraph: false })
  g.setGraph({ rankdir: 'TB', nodesep: 28, ranksep: 56, marginx: 8, marginy: 8 })
  g.setDefaultEdgeLabel(() => ({}))
  for (const n of nodes) g.setNode(n.id, { ...(n.ghost ? GHOST_SIZE : NODE_SIZE) })
  for (const e of edges) if (g.hasNode(e.from) && g.hasNode(e.to) && e.from !== e.to) g.setEdge(e.from, e.to)
  layout(g)
  return nodes.map((n) => {
    const { x, y, width, height } = g.node(n.id)
    return { id: n.id, x: x - width / 2, y: y - height / 2, width, height }
  })
}
