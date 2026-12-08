// The map shared by the design and run views (row F; drawn as ui/mockup's maps, row F2). Each node is a React
// Flow custom node (StatusNode) with role="button", an accessible name starting with its id, `data-status` when
// it has a status, and keyboard select. A run's unit is a compact card (module ui_attention row C: icon, name,
// cost; status dot and word with its time in state; "needs you" while its question waits), its definition and
// model in a tooltip on hover and focus; a design's seat keeps its summary line, problem badge and "root". A ghost
// node (what a seat may spawn) is role="note". `children` are drawn inside React Flow (a `Panel` such as
// `common/FloatingPanel`); `rightInset` keeps the fitted graph clear of such a panel.
import {
  Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, useReactFlow, useViewportStore,
  type Edge, type FitViewOptions, type Node, type NodeProps,
} from '@xyflow/react'
import { BookOpen, FlaskConical, GitBranch, MessageCircleQuestion, Scale, type LucideIcon } from 'lucide-react'
import { memo, useEffect, useMemo, useState, type HTMLAttributes, type ReactNode } from 'react'
import { Cost } from '@/common/Cost'
import { StatusDot, statusVar, statusWords } from '@/common/StatusDot'
import { durationSince, useNow } from '@/common/relativeTime'
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { layoutGraph, type Direction, type Placed } from './layout'
import type { MapEdge, MapNode } from './types'

export interface AgentMapProps {
  nodes: MapNode[]
  edges: MapEdge[]
  selected?: string | null
  onSelect(id: string): void
  /** Accessible name of the map region, e.g. "Team map". */
  label: string
  /** `TB` (default): children below parents, the new-run map; `LR`: children to the right, the run's tree. */
  direction?: Direction
  /** Whether the statuses are live (a running run): a working node pulses only then. Default true. */
  live?: boolean
  /** Drawn inside React Flow, over the map: a `Panel` (the run's inspector). */
  children?: ReactNode
  /** Pixels a panel floating over the map's right part covers: the fit leaves them free (call C-2). Default 0. */
  rightInset?: number
}

interface StatusNodeData extends Record<string, unknown> {
  node: MapNode
  /** For a ghost: the label of the seat that may spawn it. */
  spawnedBy?: string
  selected: boolean
  direction: Direction
  live: boolean
  onSelect(id: string): void
}

/** "<label>[, <status words>][, <n> problem(s)][, needs you]": the node's accessible name (plan §4b). */
export function nodeName(node: MapNode): string {
  const parts = [node.label]
  if (node.status) parts.push(statusWords(node.status))
  if (node.problems) parts.push(`${node.problems} problem${node.problems === 1 ? '' : 's'}`)
  if (node.attention) parts.push('needs you')
  return parts.join(', ')
}

/** A definition's icon (the mockup's DEF_ICON); any other definition reads as an analyst. */
export const DEFINITION_ICON: Record<string, LucideIcon> = { reviewer: Scale, librarian_io: BookOpen, analyst: FlaskConical, colead: GitBranch }

const handle = '!size-1.5 !min-w-0 !min-h-0 !border-0 !bg-transparent'

function Handles({ direction, target = true, source = true }: { direction: Direction; target?: boolean; source?: boolean }) {
  const [inn, out] = direction === 'LR' ? [Position.Left, Position.Right] : [Position.Top, Position.Bottom]
  return (
    <>
      {target && <Handle type="target" position={inn} isConnectable={false} className={handle} />}
      {source && <Handle type="source" position={out} isConnectable={false} className={handle} />}
    </>
  )
}

/** What every node card carries: its role, name, pressed state, status and select handlers. */
type CardProps = HTMLAttributes<HTMLDivElement> & { 'data-status'?: string }

export const StatusNode = memo(function StatusNode({ data }: NodeProps<Node<StatusNodeData>>) {
  const { node, spawnedBy, selected, direction, live, onSelect } = data
  if (node.ghost) {
    return (
      <div
        role="note"
        aria-label={`${spawnedBy ?? '?'} may spawn ${node.label}`}
        className="h-full w-full rounded-xl border border-dashed border-muted-foreground/45 bg-canvas/70 px-3 py-2"
      >
        <Handles direction={direction} source={false} />
        <p className="text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">may spawn</p>
        <div className="mt-1 flex flex-wrap gap-1">
          {node.label.split(/,\s*/).map((name) => (
            <span key={name} className="rounded-md border border-dashed border-muted-foreground/40 px-1.5 py-px text-[11px] text-foreground/75">
              {name}
            </span>
          ))}
        </div>
      </div>
    )
  }
  const select = () => onSelect(node.id)
  const status = node.status
  const Icon = node.definition ? (DEFINITION_ICON[node.definition] ?? FlaskConical) : null
  const card: CardProps = {
    role: 'button',
    tabIndex: 0,
    'aria-label': nodeName(node),
    'aria-pressed': selected,
    'data-status': status,
    onClick: select,
    onKeyDown: (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault()
        select()
      }
    },
  }
  const frame = cn(
    // nopan: a press on a node selects it and starts no pan
    'nopan relative h-full w-full cursor-pointer rounded-xl border bg-card text-card-foreground shadow-xs outline-none transition-shadow focus-visible:ring-[3px] focus-visible:ring-ring/50',
    // the needs-you halo is a shadow too: hover leaves it
    !node.attention && 'hover:shadow-md',
    node.definition === 'colead' && 'border-dashed',
    selected && 'ring-2 ring-ring ring-offset-2 ring-offset-canvas focus-visible:ring-2 focus-visible:ring-ring',
    node.problems ? 'border-destructive/60' : undefined,
  )
  if (status) return <RunCard node={node} status={status} Icon={Icon} live={live} direction={direction} frame={frame} card={card} />
  return (
    <div {...card} className={frame}>
      <Handles direction={direction} />
      <div className="py-2.5 pr-3 pl-3">
        <div className="flex items-center gap-2">
          {Icon && <span aria-hidden="true" className="grid size-6 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground"><Icon className="size-3.5" /></span>}
          <span className="truncate text-[13px] font-semibold">{node.label}</span>
          {node.root && <span aria-hidden="true" className="ml-auto shrink-0 rounded-full bg-primary px-1.5 py-px text-[10px] font-medium text-primary-foreground">root</span>}
          {node.costUsd !== undefined && (
            <Cost usd={node.costUsd} className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground" />
          )}
        </div>
        {node.sublabel && <p className="mt-1.5 truncate font-mono text-[11px] text-muted-foreground">{node.sublabel}</p>}
        {node.detail && <p className="mt-0.5 truncate text-[11.5px] text-muted-foreground">{node.detail}</p>}
      </div>
      {node.problems ? (
        <span aria-hidden="true" className="absolute -top-2 -right-2 grid h-5 min-w-5 place-items-center rounded-full bg-destructive px-1 text-[11px] font-semibold text-primary-foreground shadow-sm">
          {node.problems}
        </span>
      ) : null}
    </div>
  )
})

/** A run's unit (module ui_attention row C): icon, name and cost; the status's dot and word with its time in state
 *  ("· 4m", none once stopped); "needs you" in the waiting colour while its question or report waits. Its
 *  definition and model, and whether it talks with you, show in a tooltip on hover and keyboard focus. */
function RunCard({ node, status, Icon, live, direction, frame, card }: {
  node: MapNode
  status: NonNullable<MapNode['status']>
  Icon: LucideIcon | null
  live: boolean
  direction: Direction
  frame: string
  card: CardProps
}) {
  // the clock ticks each second while the time reads in seconds (its first minute), then every 30 s
  const young = node.since != null && Date.now() - Date.parse(node.since) < 60_000
  const now = useNow(young ? 1000 : 30_000)
  // the tooltip closes when the card is chosen, so the first Escape reaches the inspector it opened
  const [tipOpen, setTipOpen] = useState(false)
  const muted = status === 'stopped' || status === 'not_started'
  const time = status === 'stopped' ? null : durationSince(node.since, now)
  const tip = [node.sublabel, node.root ? 'Talks with you' : null].filter(Boolean)
  return (
    <Tooltip open={tipOpen} onOpenChange={setTipOpen}>
      <TooltipTrigger asChild>
        <div
          {...card}
          onClick={(event) => {
            setTipOpen(false)
            card.onClick?.(event)
          }}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') setTipOpen(false)
            card.onKeyDown?.(event)
          }}
          // the status stripe is clipped to the card's corners
          className={cn(frame, 'overflow-hidden', node.attention && 'shadow-[0_0_0_3px_var(--status-waiting-bg)]')}
          style={{ borderColor: `color-mix(in oklch, ${statusVar(status)} ${status === 'not_started' ? 45 : 70}%, transparent)` }}
        >
          <Handles direction={direction} />
          <div className="absolute inset-y-0 left-0 w-1" style={{ background: statusVar(status) }} />
          <div className="flex h-full flex-col justify-center gap-1 py-2 pr-2.5 pl-3.5">
            <div className="flex items-center gap-1.5">
              {Icon && <Icon aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />}
              <span className={cn('truncate text-[13px] font-semibold', muted && 'text-foreground/70')}>{node.label}</span>
              {node.costUsd !== undefined && (
                <Cost usd={node.costUsd} className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground" />
              )}
            </div>
            <div className="flex min-w-0 items-center gap-1.5 text-[11.5px] leading-4">
              <StatusDot value={status} live={live} className="size-1.5" />
              <span className="truncate font-medium" style={{ color: statusVar(status, '-fg') }}>
                {node.stoppedBy ? `stopped by ${node.stoppedBy}` : statusWords(status)}
              </span>
              {time && <span className="shrink-0 tabular-nums text-muted-foreground">· {time}</span>}
              {node.attention && (
                // the words are in the node's name (nodeName): drawn here for the eye
                <span aria-hidden="true" className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-full bg-status-waiting-bg px-1.5 text-[10.5px] leading-4 font-semibold text-status-waiting-fg ring-1 ring-status-waiting/50">
                  <MessageCircleQuestion className="size-3" /> needs you
                </span>
              )}
            </div>
          </div>
        </div>
      </TooltipTrigger>
      {tip.length > 0 && (
        <TooltipContent side="bottom" className="font-mono text-[11px]">
          {tip.map((line) => <p key={line as string}>{line}</p>)}
        </TooltipContent>
      )}
    </Tooltip>
  )
}

const nodeTypes = { status: StatusNode }

/** Fits the view when nodes come or go (a unit spawned, a seat added), the pane resizes or a floating panel
 *  opens or closes (`rightInset`); a status change keeps the view. */
type Padding = NonNullable<FitViewOptions['padding']>

function FitOnChange({ ids, direction, rightInset, graph }: {
  ids: string
  direction: Direction
  rightInset: number
  graph: { width: number; height: number }
}) {
  const flow = useReactFlow()
  const width = useViewportStore((s) => s.width)
  const height = useViewportStore((s) => s.height)
  const padding = fitPadding(direction, rightInset, width, height, graph)
  const key = JSON.stringify(padding)
  useEffect(() => {
    const frame = requestAnimationFrame(() => void flow.fitView({ padding, maxZoom: 1, duration: 0 }))
    return () => cancelAnimationFrame(frame)
    // `key` stands for `padding` by value: a new object of the same margins refits nothing
  }, [ids, width, height, flow, key])
  return null
}

/** The margin a fitted map keeps around its graph (the mockup's 40px / 32px, widened where the overlays sit: the
 *  design's legend and overseer note on top; the run's overseer chip and banner on top, its legend at the bottom),
 *  in pixels. */
const FIT_MARGIN: Record<Direction, { top: number; bottom: number; x: number }> = {
  TB: { top: 72, bottom: 40, x: 40 },
  LR: { top: 60, bottom: 52, x: 32 },
}

/** The zoom below which a card's words are too small to read: a panel's room is given up before the fit goes under it. */
const READABLE_ZOOM = 0.7

/** The fit's padding: the margin, plus on the right what a floating panel covers (`rightInset`), as far as the graph
 *  (`graph`, its laid-out size) still fits at a readable zoom in the pane (`width` × `height`); past that the panel
 *  overlaps the graph's right part rather than shrinking every card under reading size. An unmeasured pane takes
 *  the whole inset. React Flow reads a bare number as pixels, so the unit is written. */
export function fitPadding(direction: Direction, rightInset: number, width: number, height: number, graph: { width: number; height: number }): Padding {
  const m = FIT_MARGIN[direction]
  let inset = Math.max(0, rightInset)
  if (width > 0 && height > 0 && graph.width > 0 && graph.height > 0) {
    const free = width - 2 * m.x
    const full = Math.min(1, free / graph.width, (height - m.top - m.bottom) / graph.height)
    inset = Math.min(inset, Math.max(0, free - Math.min(full, READABLE_ZOOM) * graph.width))
  }
  return { top: `${m.top}px`, bottom: `${m.bottom}px`, left: `${m.x}px`, right: `${m.x + inset}px` }
}

/** The laid-out graph's width and height. */
function extent(placed: Placed[]): { width: number; height: number } {
  if (placed.length === 0) return { width: 0, height: 0 }
  const xs = placed.flatMap((p) => [p.x, p.x + p.width])
  const ys = placed.flatMap((p) => [p.y, p.y + p.height])
  return { width: Math.max(...xs) - Math.min(...xs), height: Math.max(...ys) - Math.min(...ys) }
}

export function AgentMap({ nodes, edges, selected = null, onSelect, label, direction = 'TB', live = true, children, rightInset = 0 }: AgentMapProps) {
  const placed = useMemo(() => layoutGraph(nodes, edges, direction), [nodes, edges, direction])
  const graph = useMemo(() => extent(placed), [placed])
  const flowNodes = useMemo<Node<StatusNodeData>[]>(() => {
    const labels = new Map(nodes.map((n) => [n.id, n.label]))
    const spawner = new Map(edges.filter((e) => e.kind === 'dashed').map((e) => [e.to, labels.get(e.from)]))
    return nodes.map((node, i) => ({
      id: node.id,
      type: 'status',
      position: { x: placed[i].x, y: placed[i].y },
      width: placed[i].width,
      height: placed[i].height,
      draggable: false,
      selectable: false,
      connectable: false,
      // React Flow turns pointer events off on a node it neither selects nor drags; StatusNode handles its clicks
      style: node.ghost ? undefined : { pointerEvents: 'all' as const },
      data: { node, spawnedBy: spawner.get(node.id), selected: node.id === selected, direction, live, onSelect },
    }))
  }, [nodes, edges, placed, selected, onSelect, direction, live])
  const flowEdges = useMemo<Edge[]>(() => {
    const ids = new Set(nodes.map((n) => n.id))
    const stroke = 'var(--muted-foreground)'
    return edges
      .filter((e) => ids.has(e.from) && ids.has(e.to))
      .map((e) => ({
        id: `${e.from}->${e.to}:${e.kind}`,
        source: e.from,
        target: e.to,
        type: 'smoothstep',
        focusable: false,
        selectable: false,
        ...(e.kind === 'dashed'
          ? { style: { stroke, strokeOpacity: 0.55, strokeWidth: 1.2, strokeDasharray: '5 4' } }
          : { style: { stroke, strokeWidth: 1.4, strokeOpacity: 0.8 }, markerEnd: { type: MarkerType.ArrowClosed, color: stroke, width: 14, height: 14 } }),
      }))
  }, [nodes, edges])
  return (
    // its own tooltip provider (the app's delay), so the map works outside AppProviders too
    <TooltipProvider delayDuration={250}>
    <section aria-label={label} className="h-full min-h-64 w-full bg-canvas">
      <ReactFlow
        nodes={flowNodes}
        edges={flowEdges}
        nodeTypes={nodeTypes}
        nodesDraggable={false}
        nodesConnectable={false}
        nodesFocusable={false}
        edgesFocusable={false}
        elementsSelectable={false}
        fitView
        fitViewOptions={{ padding: fitPadding(direction, 0, 0, 0, graph), maxZoom: 1 }}
        minZoom={0.3}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--canvas-dot)" />
        <Controls showInteractive={false} position="bottom-right" />
        <FitOnChange ids={nodes.map((n) => n.id).join('\n')} direction={direction} rightInset={rightInset} graph={graph} />
        {children}
      </ReactFlow>
    </section>
    </TooltipProvider>
  )
}
