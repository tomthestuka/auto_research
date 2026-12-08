// The run's instance tree (row R, after ui/mockup's instance-map.tsx): every team unit and co-lead the stream sent,
// left to right under its parent; the overseer as a small chip at the map's top left (it reviews every spawn and
// holds no edge); a status legend listing the states the tree holds, with counts; a banner naming a state that is
// not running, beside the chip. The unit whose question or report waits for the human is marked (`attention`);
// `children` float over the map (the inspector), and while one does the fit and the banner keep clear of it.
import { Eye } from 'lucide-react'
import { useMemo, type ReactNode } from 'react'
import { Cost } from '@/common/Cost'
import { StatusDot, statusWords } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { AgentMap } from '@/map/AgentMap'
import type { MapEdge, MapNode } from '@/map/types'
import type { RunSummary, UnitUpdate } from '@/types/api'
import type { UnitStatus } from '@/types/view'

const STATUSES: UnitStatus[] = ['not_started', 'working', 'waiting', 'filed', 'failed', 'stopped']

/** The tree's nodes and edges: units of kind `unit` and `colead` (a co-lead under its holder, its parent); `asker`,
 *  the sender of the question or report that waits for the human (`openQuery`), is marked `attention`. */
export function treeOf(units: UnitUpdate[], attended = true, asker: string | null = null): { nodes: MapNode[]; edges: MapEdge[] } {
  const tree = units.filter((u) => u.kind === 'unit' || u.kind === 'colead')
  const nodes = tree.map((u): MapNode => ({
    id: u.instance,
    label: u.instance,
    sublabel: u.model ? `${u.definition} · ${u.model}` : u.definition,
    status: u.status,
    costUsd: u.cost_usd,
    stoppedBy: u.stopped_by ?? null,
    definition: u.kind === 'colead' ? 'colead' : u.definition,
    // the top unit holds the human edge: its tooltip says it talks with you when a person attends the run
    root: attended && u.kind === 'unit' && !u.parent,
    attention: asker !== null && u.instance === asker,
    since: u.since ?? null,
  }))
  const edges = tree.filter((u) => u.parent).map((u) => ({ from: u.parent as string, to: u.instance, kind: 'solid' as const }))
  return { nodes, edges }
}

/** The overseer as a small chip: its status dot, name and cost, a button opening its inspector; what it does on
 *  hover. */
function OverseerChip({ unit, selected, onSelect, live }: { unit: UnitUpdate; selected: boolean; onSelect(id: string): void; live: boolean }) {
  return (
    <section
      aria-label="Overseer"
      title="The overseer reviews every spawn before it starts; it judges how the work is cut, never the science."
      className={cn('shrink-0 rounded-full border bg-card/90 shadow-xs backdrop-blur transition-shadow hover:shadow-md', selected && 'ring-2 ring-ring ring-offset-2 ring-offset-canvas')}
    >
      <button
        type="button"
        aria-pressed={selected}
        onClick={() => onSelect(unit.instance)}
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

function bannerOf(run: RunSummary): { tone: UnitStatus; text: string } | null {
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

function Banner({ run }: { run: RunSummary }) {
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

/** What an open floating panel covers on the map's right: the inspector's width at `xl` (400px) and its 12px margins. */
export const PANEL_INSET = 424

export function RunMap({ run, units, selected, onSelect, asker = null, children }: {
  run: RunSummary
  units: UnitUpdate[]
  selected: string | null
  onSelect(id: string): void
  /** The unit waiting on the human (`openQuery`'s sender), if any. */
  asker?: string | null
  /** Floats over the map, inside React Flow (the inspector's `FloatingPanel`). */
  children?: ReactNode
}) {
  const live = run.state === 'running'
  const attended = run.attended !== false && run.channel !== 'none'
  const { nodes, edges } = useMemo(() => treeOf(units, attended, asker), [units, attended, asker])
  const overseer = units.find((u) => u.kind === 'overseer')
  const counts = useMemo(() => {
    const n: Partial<Record<UnitStatus, number>> = {}
    for (const node of nodes) if (node.status) n[node.status] = (n[node.status] ?? 0) + 1
    return n
  }, [nodes])
  const inset = children ? PANEL_INSET : 0
  const shown = STATUSES.filter((st) => counts[st])
  return (
    <div className="relative h-full min-w-0 flex-1 bg-canvas">
      <AgentMap nodes={nodes} edges={edges} selected={selected} onSelect={onSelect} label="Team map" direction="LR" live={live} rightInset={inset}>
        {children}
      </AgentMap>
      {/* top: the overseer chip at the left, the banner centred in the room beside it, both clear of an open panel */}
      <div className="pointer-events-none absolute top-3 left-3 z-10 flex items-start gap-3" style={{ right: 12 + inset }}>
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
