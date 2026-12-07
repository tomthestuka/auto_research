import type { UnitStatus } from '@/types/view'

export interface MapNode {
  id: string
  label: string
  /** Second line: definition and model in a run, the definition in a design. */
  sublabel?: string
  status?: UnitStatus
  costUsd?: number
  stoppedBy?: string | null
  /** A definition a seat may spawn (design view): drawn faint. */
  ghost?: boolean
  /** Problems the last check found at this node: a red badge with the count. */
  problems?: number
}

export interface MapEdge { from: string; to: string; kind: 'solid' | 'dashed' }
