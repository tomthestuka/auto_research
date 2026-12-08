// The map shared by the design and run views (row F; drawn as ui/mockup's maps, row F2). Each node is a React
// Flow custom node (StatusNode) with role="button", an accessible name starting with its id, `data-status` when
// it has a status, and keyboard select. A ghost node (what a seat may spawn) is role="note". `children` are drawn
// inside React Flow (a `Panel` such as `common/FloatingPanel`).
import {
  Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, useReactFlow, useViewportStore,
  type Edge, type FitViewOptions, type Node, type NodeProps,
} from '@xyflow/react'
import { BookOpen, FlaskConical, GitBranch, MessageCircleQuestion, Scale, User, type LucideIcon } from 'lucide-react'
import { memo, useEffect, useMemo, type ReactNode } from 'react'
import { Cost } from '@/common/Cost'
import { StatusPill, statusVar, statusWords } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { layoutGraph, type Direction } from './layout'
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
  const muted = status === 'stopped' || status === 'not_started'
  const Icon = node.definition ? (DEFINITION_ICON[node.definition] ?? FlaskConical) : null
  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={nodeName(node)}
      aria-pressed={selected}
      data-status={status}
      onClick={select}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          select()
        }
      }}
      className={cn(
        // nopan: a press on a node selects it and starts no pan
        'nopan relative h-full w-full cursor-pointer rounded-xl border bg-card text-card-foreground shadow-xs outline-none transition-shadow hover:shadow-md focus-visible:ring-[3px] focus-visible:ring-ring/50',
        // the status stripe is clipped to the card's corners; a design card keeps its problem badge on the corner
        status && 'overflow-hidden',
        node.definition === 'colead' && 'border-dashed',
        selected && 'ring-2 ring-ring ring-offset-2 ring-offset-canvas',
        node.problems ? 'border-destructive/60' : undefined,
        node.attention && 'shadow-[0_0_0_3px_var(--status-waiting-bg)]',
      )}
      style={status ? { borderColor: `color-mix(in oklch, ${statusVar(status)} ${status === 'not_started' ? 45 : 70}%, transparent)` } : undefined}
    >
      <Handles direction={direction} />
      {status && <div className="absolute inset-y-0 left-0 w-1" style={{ background: statusVar(status) }} />}
      <div className={cn('py-2.5 pr-3', status ? 'pl-4' : 'pl-3')}>
        <div className="flex items-center gap-2">
          {Icon && (status
            ? <Icon aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
            : <span aria-hidden="true" className="grid size-6 shrink-0 place-items-center rounded-md bg-muted text-muted-foreground"><Icon className="size-3.5" /></span>)}
          <span className={cn('truncate text-[13px] font-semibold', muted && 'text-foreground/70')}>{node.label}</span>
          {node.root && (status
            ? (
              <span aria-hidden="true" className="inline-flex shrink-0 items-center gap-0.5 rounded-full border px-1.5 text-[10px] leading-4 text-muted-foreground">
                <User className="size-2.5" /> you
              </span>
            )
            : <span aria-hidden="true" className="ml-auto shrink-0 rounded-full bg-primary px-1.5 py-px text-[10px] font-medium text-primary-foreground">root</span>)}
          {node.costUsd !== undefined && (
            <Cost usd={node.costUsd} className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground" />
          )}
        </div>

        {node.sublabel && <p className={cn('truncate font-mono text-[11px] text-muted-foreground', status ? 'mt-1' : 'mt-1.5')}>{node.sublabel}</p>}
        {node.detail && <p className="mt-0.5 truncate text-[11.5px] text-muted-foreground">{node.detail}</p>}
        {status && (
          <StatusPill value={status} live={live} className="mt-2 flex w-full rounded-md px-1.5 py-1 text-[11.5px]">
            <span className="truncate">{node.stoppedBy ? `stopped by ${node.stoppedBy}` : statusWords(status)}</span>
            {node.attention && (
              // the card's height is fixed (layout's NODE_SIZE): the badge rides in the status row
              <span aria-hidden="true" className="ml-auto inline-flex shrink-0 items-center gap-1 rounded-full bg-background/70 px-1.5 text-[10.5px] leading-4 font-semibold text-status-waiting-fg">
                <MessageCircleQuestion className="size-3" /> needs you
              </span>
            )}
          </StatusPill>
        )}
      </div>
      {node.problems ? (
        <span aria-hidden="true" className={cn(
          'absolute grid h-5 min-w-5 place-items-center rounded-full bg-destructive px-1 text-[11px] font-semibold text-primary-foreground shadow-sm',
          status ? 'top-1 right-1' : '-top-2 -right-2',
        )}>
          {node.problems}
        </span>
      ) : null}
    </div>
  )
})

const nodeTypes = { status: StatusNode }

/** Fits the view when nodes come or go (a unit spawned, a seat added) or the pane resizes (a side panel opens);
 *  a status change keeps the view. */
type Padding = NonNullable<FitViewOptions['padding']>

function FitOnChange({ ids, padding }: { ids: string; padding: Padding }) {
  const flow = useReactFlow()
  const width = useViewportStore((s) => s.width)
  const height = useViewportStore((s) => s.height)
  useEffect(() => {
    const frame = requestAnimationFrame(() => void flow.fitView({ padding, maxZoom: 1, duration: 0 }))
    return () => cancelAnimationFrame(frame)
  }, [ids, width, height, flow, padding])
  return null
}

/** The margin a fitted map keeps around its graph (the mockup's 40px / 32px, widened where the overlays sit: the
 *  design's legend and overseer note on top; the run's banner on top, its overseer card and legend at the bottom).
 *  React Flow reads a bare number as pixels, so the unit is written. */
const FIT_PADDING: Record<Direction, Padding> = {
  TB: { top: '72px', bottom: '40px', x: '40px' },
  LR: { top: '56px', bottom: '104px', x: '32px' },
}

export function AgentMap({ nodes, edges, selected = null, onSelect, label, direction = 'TB', live = true, children }: AgentMapProps) {
  const placed = useMemo(() => layoutGraph(nodes, edges, direction), [nodes, edges, direction])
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
        fitViewOptions={{ padding: FIT_PADDING[direction], maxZoom: 1 }}
        minZoom={0.3}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--canvas-dot)" />
        <Controls showInteractive={false} position="bottom-right" />
        <FitOnChange ids={nodes.map((n) => n.id).join('\n')} padding={FIT_PADDING[direction]} />
        {children}
      </ReactFlow>
    </section>
  )
}
