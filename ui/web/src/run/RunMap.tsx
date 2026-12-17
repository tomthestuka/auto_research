// The run's instance tree (row R, after ui/mockup's instance-map.tsx): every team unit and co-lead the stream sent,
// top to bottom, each below its parent; the overseer as a small chip at the map's top left (it reviews every spawn and
// holds no edge); a status legend listing the states the tree holds, with counts; a banner naming a state that is
// not running, beside the chip. The unit whose question or report waits for the human is marked (`attention`); the
// agent's panel is a pane of its own beside the map (`PanelSplit`), `beside` telling the fit so. A holder of two or
// more coding links shows them as one group node (small_defects row 2), folded until a click or a selection inside
// it expands it.
import { Eye } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { Cost } from '@/common/Cost'
import { withHarness } from '@/common/harness'
import { StatusDot, statusWords } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { AgentMap } from '@/map/AgentMap'
import type { MapEdge, MapNode } from '@/map/types'
import type { LinkUpdate, RunListItem, UnitUpdate } from '@/types/api'
import type { UnitStatus } from '@/types/view'

const STATUSES: UnitStatus[] = ['not_started', 'working', 'waiting', 'filed', 'failed', 'stopped']

/** A link's status as the unit status whose colour its card wears: in work (coding, checking, reviewing), filed
 *  (committed, closed), stopped, failed. */
export const LINK_COLOUR: Record<LinkUpdate['status'], UnitStatus> = {
  coding: 'working', checking: 'working', reviewing: 'working', committed: 'filed', closed: 'filed', stopped: 'stopped', failed: 'failed',
}

/** The map node of a coding link: its id `link:<id>`, labelled "link <n> · <tool>". */
export const linkNodeId = (id: string) => `link:${id}`
export const linkLabel = (link: LinkUpdate) => `link ${link.number ?? '…'} · ${link.tool ?? '…'}`

/** The group node of a holder's coding links (two or more): its id `links:<holder>`. */
export const linkGroupId = (holder: string) => `links:${holder}`
/** The order a group's second line counts its links' states in: the ended ones, then those at work. */
const GROUP_ORDER: LinkUpdate['status'][] = ['committed', 'closed', 'stopped', 'failed', 'coding', 'checking', 'reviewing']
/** A group's colour: its most active link's (at work, then failed, then stopped, then filed). */
const GROUP_COLOUR: UnitStatus[] = ['working', 'failed', 'stopped', 'filed']

/** The holders whose links are drawn as a group: those holding two or more. */
function grouped(links: LinkUpdate[]): Map<string, LinkUpdate[]> {
  const byHolder = new Map<string, LinkUpdate[]>()
  for (const link of links) byHolder.set(link.holder, [...(byHolder.get(link.holder) ?? []), link])
  return new Map([...byHolder].filter(([, held]) => held.length >= 2))
}

/** A holder's link group as a node: "<n> coding links", its links' states with counts ("9 committed, 1 closed") as its
 *  second line, its spend their sum, its colour the most active link's. */
function groupNode(holder: string, held: LinkUpdate[], expanded: boolean): MapNode {
  const states = GROUP_ORDER.map((st) => [st, held.filter((l) => l.status === st).length] as const)
    .filter(([, n]) => n > 0).map(([st, n]) => `${n} ${st}`).join(', ')
  const costs = held.map((l) => l.cost_usd).filter((c): c is number => c != null)
  const colours = new Set(held.map((l) => LINK_COLOUR[l.status]))
  return {
    id: linkGroupId(holder),
    label: `${held.length} coding links`,
    sublabel: states,
    status: GROUP_COLOUR.find((c) => colours.has(c)) ?? 'filed',
    linkStatus: states,
    costUsd: costs.length > 0 ? costs.reduce((a, b) => a + b, 0) : undefined,
    definition: 'link',
    expanded,
  }
}

/** The holder whose link group holds `selected` (a link's node, or a co-lead naming a link), else null. */
export function groupHolding(selected: string | null, units: UnitUpdate[], links: LinkUpdate[]): string | null {
  if (selected === null) return null
  const groups = grouped(links)
  const linkId = selected.startsWith('link:') ? selected.slice('link:'.length)
    : units.find((u) => u.instance === selected && u.kind === 'colead')?.link
  const holder = links.find((l) => l.id === linkId)?.holder
  return holder !== undefined && groups.has(holder) ? holder : null
}

/** The tree's nodes and edges: units of kind `unit` and `colead`, and the coding links (`links`) under their holder:
 *  one node per link for a holder of one; for a holder of two or more, one group node (`linkGroupId`), its links
 *  and their co-leads hidden until the holder is in `expanded`, then hung from the group. A co-lead whose `link`
 *  names a link held hangs from that link's node, never from its holder (its `parent`, as production records it, is
 *  the holder); `asker`, the sender of the question or report that waits for the human (`openQuery`), is marked
 *  `attention`. */
export function treeOf(units: UnitUpdate[], attended = true, asker: string | null = null, links: LinkUpdate[] = [],
  expanded: ReadonlySet<string> = new Set()): { nodes: MapNode[]; edges: MapEdge[] } {
  const groups = grouped(links)
  const folded = new Set(links.filter((l) => groups.has(l.holder) && !expanded.has(l.holder)).map((l) => l.id))
  const shownLinks = links.filter((l) => !folded.has(l.id))
  const tree = units.filter((u) => (u.kind === 'unit' || u.kind === 'colead') && !(u.kind === 'colead' && u.link && folded.has(u.link)))
  const unitNodes = tree.map((u): MapNode => ({
    id: u.instance,
    label: u.instance,
    sublabel: withHarness(u.model ? `${u.definition} · ${u.model}` : u.definition, u.runtime),
    status: u.status,
    costUsd: u.cost_usd,
    stoppedBy: u.stopped_by ?? null,
    definition: u.kind === 'colead' ? 'colead' : u.definition,
    // the top unit holds the human edge: its tooltip says it talks with you when a person attends the run
    root: attended && u.kind === 'unit' && !u.parent,
    attention: asker !== null && u.instance === asker,
    since: u.since ?? null,
  }))
  const linkNodes = shownLinks.map((link): MapNode => ({
    id: linkNodeId(link.id),
    label: linkLabel(link),
    sublabel: [link.coder ? withHarness(link.coder, link.runtime) : null, link.toolkit].filter(Boolean).join(' · ') || undefined,
    status: LINK_COLOUR[link.status],
    linkStatus: link.status,
    costUsd: link.cost_usd ?? undefined,
    definition: 'link',
  }))
  const held = new Set(links.map((l) => l.id))
  const edges: MapEdge[] = [
    ...tree.filter((u) => u.parent).map((u) => ({
      from: u.kind === 'colead' && u.link && held.has(u.link) ? linkNodeId(u.link) : (u.parent as string),
      to: u.instance,
      kind: 'solid' as const,
    })),
    ...[...groups.keys()].map((holder) => ({ from: holder, to: linkGroupId(holder), kind: 'solid' as const })),
    ...shownLinks.map((link) => ({
      from: groups.has(link.holder) ? linkGroupId(link.holder) : link.holder, to: linkNodeId(link.id), kind: 'solid' as const,
    })),
  ]
  const groupNodes = [...groups].map(([holder, held]) => groupNode(holder, held, expanded.has(holder)))
  return { nodes: [...unitNodes, ...groupNodes, ...linkNodes], edges }
}

/** The overseer as a small chip: its status dot, name and cost, a button opening its inspector (closing it while selected); what it
 *  does on hover. */
function OverseerChip({ unit, selected, onSelect, live }: { unit: UnitUpdate; selected: boolean; onSelect(id: string | null): void; live: boolean }) {
  return (
    <section
      aria-label="Overseer"
      title="Reviews each new agent before it starts. It checks how the work is split, not the science."
      className={cn('shrink-0 rounded-full border bg-card/90 shadow-xs backdrop-blur transition-shadow hover:shadow-md', selected && 'ring-2 ring-ring ring-offset-2 ring-offset-canvas')}
    >
      <button
        type="button"
        aria-pressed={selected}
        onClick={() => onSelect(selected ? null : unit.instance)}
        className="flex h-7 items-center gap-1.5 rounded-full pr-2.5 pl-2 text-[12px] font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
      >
        <Eye aria-hidden="true" className="size-3.5 text-muted-foreground" />
        <StatusDot value={unit.status} live={live} />
        {unit.instance}
        <Cost usd={unit.cost_usd} className="font-mono text-[11px] font-normal text-muted-foreground" />
      </button>
    </section>
  )
}

function bannerOf(run: RunListItem): { tone: UnitStatus; text: string } | null {
  const why = run.error ? ` ${run.error}` : ''
  const resume = run.resumable ? ' Resume it to continue from its ledger.' : ''
  switch (run.state) {
    case 'running':
      return null
    case 'finished':
      return { tone: 'filed', text: `Finished.${why}` }
    case 'stopped':
      return { tone: 'stopped', text: `Stopped.${why}${resume}` }
    case 'failed':
      return { tone: 'failed', text: `Failed.${why}${resume}` }
    case 'died':
      return { tone: 'failed', text: `The run's process died.${why}${resume}` }
    case 'absent':
      return { tone: 'not_started', text: `The run's files are gone.${why}` }
  }
}

function Banner({ run }: { run: RunListItem }) {
  const banner = bannerOf(run)
  if (!banner) return null
  const { tone, text } = banner
  return (
    <div
      role="status"
      className="pointer-events-auto flex w-max max-w-[min(640px,100%)] items-center gap-3 rounded-xl border px-3.5 py-2 text-[12.5px] shadow-sm backdrop-blur"
      style={{
        background: `color-mix(in oklch, var(--status-${tone}-bg) 92%, transparent)`,
        color: `var(--status-${tone}-fg)`,
        borderColor: `color-mix(in oklch, var(--status-${tone}) 35%, transparent)`,
      }}
    >
      {/* a run's error can carry paths and a ledger name: two lines on the map, the whole text on hover */}
      <span className="line-clamp-2 leading-snug" title={text}>{text}</span>
    </div>
  )
}


export function RunMap({ run, units, links = [], selected, onSelect, asker = null, beside = false }: {
  run: RunListItem
  units: UnitUpdate[]
  /** The coding links the stream sent: one node each, or a group node per holder of two or more. */
  links?: LinkUpdate[]
  selected: string | null
  onSelect(id: string | null): void
  /** The unit waiting on the human (`openQuery`'s sender), if any. */
  asker?: string | null
  /** A panel stands in the pane next to the map. */
  beside?: boolean
}) {
  const live = run.state === 'running'
  const attended = run.attended !== false && run.channel !== 'none'
  // the holders whose link group is expanded: a click on the group toggles it; a selection inside a folded group (a
  // link through the URL, its co-lead through the inspector or palette) expands it once, when it lands there
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set())
  const inside = groupHolding(selected, units, links)
  const [landed, setLanded] = useState<string | null>(null)
  if (inside !== landed) {
    setLanded(inside)
    if (inside !== null && !expanded.has(inside)) setExpanded(new Set([...expanded, inside]))
  }
  const choose = useCallback((id: string | null) => {
    if (id === null || !id.startsWith('links:')) return onSelect(id)
    const holder = id.slice('links:'.length)
    setExpanded((was) => {
      const next = new Set(was)
      if (!next.delete(holder)) next.add(holder)
      return next
    })
  }, [onSelect])
  const { nodes, edges } = useMemo(() => treeOf(units, attended, asker, links, expanded), [units, attended, asker, links, expanded])
  const overseer = units.find((u) => u.kind === 'overseer')
  // the legend counts the run's units, those a folded group hides included
  const counts = useMemo(() => {
    const n: Partial<Record<UnitStatus, number>> = {}
    for (const u of units) if (u.kind === 'unit' || u.kind === 'colead') n[u.status] = (n[u.status] ?? 0) + 1
    return n
  }, [units])
  const shown = STATUSES.filter((st) => counts[st])
  return (
    <div className="relative h-full min-w-0 flex-1 bg-canvas">
      <AgentMap nodes={nodes} edges={edges} selected={selected} onSelect={choose} label="Team map" live={live} beside={beside} />
      {/* top: the overseer chip at the left, the banner centred in the room beside it */}
      <div className="pointer-events-none absolute top-3 right-3 left-3 z-10 flex items-start gap-3">
        {overseer && (
          <div className="pointer-events-auto">
            <OverseerChip unit={overseer} selected={selected === overseer.instance} onSelect={onSelect} live={live} />
          </div>
        )}
        <div className="flex min-w-0 flex-1 justify-center">
          <Banner run={run} />
        </div>
      </div>
      {/* bottom left, clear of the zoom controls on the right: only the states the tree holds */}
      {shown.length > 0 && (
        <ul aria-label="Status legend" className="absolute bottom-3 left-3 z-10 flex max-w-[calc(100%-4.5rem)] flex-wrap items-center gap-x-3 gap-y-1 rounded-md bg-canvas/85 px-2 py-1 text-[11px] text-muted-foreground backdrop-blur">
          {shown.map((st) => (
            <li key={st} className="flex items-center gap-1.5">
              <span aria-hidden="true" className="inline-flex"><StatusDot value={st} live={false} /></span>
              <span>{capitalised(statusWords(st))}</span>{' '}
              <span className="tabular-nums">{counts[st]}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

const capitalised = (words: string) => words.charAt(0).toUpperCase() + words.slice(1)
