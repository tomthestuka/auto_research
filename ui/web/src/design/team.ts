// Pure reads and edits of a topology for the new-run page (row D). Nothing here decides what is valid: the server's
// check does; these only draw the team and keep the tree whole while a person edits it.
import type { MapEdge, MapNode } from '@/map/types'
import type { Problem, ResearchRequest, SeatSpec, Templates, Topology, UnitDefinition } from '@/types/api'

/** The request panel's fields as typed: constraints one per line. */
export interface RequestDraft { question: string; context: string; constraints: string }

/** The request as the request model holds it: context null when empty, constraints one per non-empty line. */
export function toRequest(draft: RequestDraft): ResearchRequest {
  return {
    question: draft.question,
    context: draft.context.trim() ? draft.context : null,
    constraints: draft.constraints.split('\n').map((line) => line.trim()).filter(Boolean),
  }
}

/** The topology as it is sent and saved: an emptied brief is no brief, `null` (main's ruling: the brief's schema
 *  says "null for none" and a blank one is refused). The form keeps `''`, so its text box stays while typing. */
export function sendable(topology: Topology): Topology {
  if (!topology.seats.some((s) => s.brief === '')) return topology
  return { ...topology, seats: topology.seats.map((s) => (s.brief === '' ? { ...s, brief: null } : s)) }
}

/** A template's field, as the server sent it (the unit definitions by name). */
function templateField<K extends keyof UnitDefinition>(templates: Templates | undefined, definition: string,
  field: K): UnitDefinition[K] | undefined {
  return templates?.[definition]?.[field]
}

const stringList = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []

/** The definitions a seat may spawn: its edited grant's spawn list when its edits name a grant (a null grant spawns
 *  none; a grant without `spawn` has the Grant default, none), else its template's. */
export function spawnOf(seat: SeatSpec, templates: Templates | undefined): string[] {
  const edits = seat.edits ?? {}
  if ('grant' in edits) {
    const grant = edits.grant as { spawn?: unknown } | null | undefined
    return stringList(grant?.spawn)
  }
  const grant = templateField(templates, seat.definition, 'grant')
  return stringList(grant?.spawn)
}

/** The model a seat runs on: its edit, else its template's. */
export function modelOf(seat: SeatSpec, templates: Templates | undefined): string | undefined {
  const model = seat.edits?.model ?? templateField(templates, seat.definition, 'model')
  return typeof model === 'string' ? model : undefined
}

/** The seat index a problem's JSON pointer names (`/topology/seats/<i>[/…]`), else null. */
export function problemSeat(problem: Problem): number | null {
  const match = /^\/topology\/seats\/(\d+)(?:\/|$)/.exec(problem.path)
  return match ? Number(match[1]) : null
}

export const seatNodeId = (index: number) => `seat:${index}`
const ghostId = (index: number) => `spawn:${index}`

/** The map: one node per seat (id by index, so a renamed seat keeps its place), solid parent→child edges, and one
 *  dashed "may spawn" box per seat whose spawn list is non-empty. */
export function teamMap(topology: Topology, templates: Templates | undefined, problems: Problem[]): { nodes: MapNode[]; edges: MapEdge[] } {
  const seats = topology.seats
  const counts = new Map<number, number>()
  for (const p of problems) {
    const i = problemSeat(p)
    if (i !== null) counts.set(i, (counts.get(i) ?? 0) + 1)
  }
  const index = new Map(seats.map((s, i) => [s.name, i]))
  const nodes: MapNode[] = seats.map((s, i) => {
    const model = modelOf(s, templates)
    const summary = s.edits?.summary ?? templates?.[s.definition]?.summary
    return {
      id: seatNodeId(i), label: s.name, sublabel: model ? `${s.definition} · ${model}` : s.definition, problems: counts.get(i),
      definition: s.definition, root: s.parent == null, detail: typeof summary === 'string' ? summary : undefined,
    }
  })
  const edges: MapEdge[] = []
  seats.forEach((s, i) => {
    const parent = s.parent == null ? undefined : index.get(s.parent)
    if (parent !== undefined) edges.push({ from: seatNodeId(parent), to: seatNodeId(i), kind: 'solid' })
  })
  seats.forEach((s, i) => {
    const spawn = spawnOf(s, templates)
    if (spawn.length === 0) return
    nodes.push({ id: ghostId(i), label: spawn.join(', '), ghost: true })
    edges.push({ from: seatNodeId(i), to: ghostId(i), kind: 'dashed' })
  })
  return { nodes, edges }
}

/** `<definition>_<n>`, n the first from 1 no seat holds. */
export function freeName(topology: Topology, definition: string): string {
  const taken = new Set(topology.seats.map((s) => s.name))
  let n = 1
  while (taken.has(`${definition}_${n}`)) n += 1
  return `${definition}_${n}`
}

/** A new starting seat under `parent`, holding no edits (its template as it is). */
export function addChild(topology: Topology, parent: string, definition: string): Topology {
  const seat: SeatSpec = { name: freeName(topology, definition), definition, parent, human: false, brief: null, edits: {} }
  return { ...topology, seats: [...topology.seats, seat] }
}

/** Removes seat `index`; its children report to its parent instead. */
export function removeSeat(topology: Topology, index: number): Topology {
  const gone = topology.seats[index]
  return {
    ...topology,
    seats: topology.seats
      .filter((_, i) => i !== index)
      .map((s) => (s.parent === gone.name ? { ...s, parent: gone.parent ?? null } : s)),
  }
}

/** The seats reporting to seat `index` (by position): those whose `parent` is its name, none when another seat holds
 *  that name too (which one they report to is then not known). */
export function childrenOf(topology: Topology, index: number): number[] {
  const name = topology.seats[index].name
  if (topology.seats.some((s, i) => i !== index && s.name === name)) return []
  return topology.seats.flatMap((s, i) => (i !== index && s.parent === name ? [i] : []))
}

/** Replaces seat `index` with `seat` as the form holds it; the seats in `carried` (its children, by position) report
 *  to its new name, so a rename keeps the tree (main's ruling D3). The children are held by position, not looked up
 *  by name at each keystroke, so a name typed on the way that another seat holds takes none of that seat's. */
export function replaceSeat(topology: Topology, index: number, seat: SeatSpec, carried: number[] = []): Topology {
  const moved = new Set(carried)
  return {
    ...topology,
    seats: topology.seats.map((s, i) => (i === index ? seat : moved.has(i) ? { ...s, parent: seat.name ?? '' } : s)),
  }
}
