import type { UnitStatus } from '@/types/view'

export interface MapNode {
  id: string
  label: string
  /** Definition and model: a design card's second line; a run card's hover and focus tooltip. */
  sublabel?: string
  status?: UnitStatus
  costUsd?: number
  stoppedBy?: string | null
  /** A definition a seat may spawn (design view): drawn faint. */
  ghost?: boolean
  /** Problems the last check found at this node: a red badge with the count. */
  problems?: number
  /** Its definition, drawn as an icon beside the label (the mockup's: reviewer, analyst, librarian, co-lead). */
  definition?: string
  /** The root: a design's seat with no parent ("root" badge), or a run's top unit when a person attends (its tooltip
   *  says it talks with you). */
  root?: boolean
  /** A third line in a design: the seat's summary. */
  detail?: string
  /** A run's unit whose question or report waits for the human: "needs you" in its name and on its card. */
  attention?: boolean
  /** A coding link's own status in words (coding, checking, reviewing, committed, closed, stopped, failed): the
   *  card and the node's name say it where a unit's say `status`, which maps it onto the colour (`treeOf`). */
  linkStatus?: string
  /** A run's group of coding links (`treeOf`): whether its links are shown. A node that has it is a disclosure (its
   *  `aria-expanded`), never selected. */
  expanded?: boolean
  /** When a run's unit entered its status (ISO): the card's time in state. */
  since?: string | null
}

export interface MapEdge { from: string; to: string; kind: 'solid' | 'dashed' }
