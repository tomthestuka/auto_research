// The map shared by the design and run views (row F). Each node is a React Flow custom node (StatusNode) with
// role="button", an accessible name starting with its id, `data-status` when it has a status, and keyboard select.
import type { MapEdge, MapNode } from './types'

export interface AgentMapProps {
  nodes: MapNode[]
  edges: MapEdge[]
  selected?: string | null
  onSelect(id: string): void
  /** Accessible name of the map region, e.g. "Team map". */
  label: string
}

export function AgentMap(_props: AgentMapProps) {
  return null
}
