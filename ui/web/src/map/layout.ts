// Auto-layout (row F): @dagrejs/dagre, top to bottom, deterministic; no stored positions.
import type { MapEdge, MapNode } from './types'

export interface Placed { id: string; x: number; y: number; width: number; height: number }

export function layoutGraph(nodes: MapNode[], edges: MapEdge[]): Placed[] {
  throw new Error('not implemented (row F)')
}
