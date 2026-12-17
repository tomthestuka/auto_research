// Auto-layout (row F): @dagrejs/dagre, top to bottom, deterministic; no stored positions.
import { Graph, layout } from '@dagrejs/dagre'
import type { MapEdge, MapNode } from './types'

export interface Placed { id: string; x: number; y: number; width: number; height: number }

/** Node sizes the map draws at (StatusNode fills them): a design's seat (three lines), a run's unit (compact: two
 *  lines, definition and model in its tooltip), a ghost. */
export const NODE_SIZE = { width: 220, height: 92 } as const
export const RUN_NODE_SIZE = { width: 196, height: 60 } as const
export const GHOST_SIZE = { width: 220, height: 52 } as const

/** Top-left positions: children below their parents (the new-run map and the run's map alike), siblings beside
 *  each other in the order given. The same input gives the same output (dagre is deterministic given the insertion
 *  order). An edge naming an unknown node is left out, so a unit whose parent has not arrived yet is drawn as a
 *  root until it does. */
export function layoutGraph(nodes: MapNode[], edges: MapEdge[]): Placed[] {
  const g = new Graph({ multigraph: false })
  g.setGraph({ rankdir: 'TB', nodesep: 28, ranksep: 56, marginx: 16, marginy: 16 })
  g.setDefaultEdgeLabel(() => ({}))
  for (const n of nodes) g.setNode(n.id, { ...(n.ghost ? GHOST_SIZE : n.status ? RUN_NODE_SIZE : NODE_SIZE) })
  for (const e of edges) if (g.hasNode(e.from) && g.hasNode(e.to) && e.from !== e.to) g.setEdge(e.from, e.to)
  layout(g)
  return nodes.map((n) => {
    const { x, y, width, height } = g.node(n.id)
    return { id: n.id, x: x - width / 2, y: y - height / 2, width, height }
  })
}
