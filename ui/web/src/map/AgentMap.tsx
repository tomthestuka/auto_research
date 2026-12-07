// The map shared by the design and run views (row F). Each node is a React Flow custom node (StatusNode) with
// role="button", an accessible name starting with its id, `data-status` when it has a status, and keyboard select.
import { Handle, Position, ReactFlow, useReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import { memo, useEffect, useMemo } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { Cost } from '@/common/Cost'
import { StatusDot, statusWords } from '@/common/StatusDot'
import { cn } from '@/lib/utils'
import { layoutGraph } from './layout'
import type { MapEdge, MapNode } from './types'

export interface AgentMapProps {
  nodes: MapNode[]
  edges: MapEdge[]
  selected?: string | null
  onSelect(id: string): void
  /** Accessible name of the map region, e.g. "Team map". */
  label: string
}

interface StatusNodeData extends Record<string, unknown> {
  node: MapNode
  /** For a ghost: the label of the seat that may spawn it. */
  spawnedBy?: string
  selected: boolean
  onSelect(id: string): void
}

/** "<label>[, <status words>][, <n> problem(s)]": the node's accessible name (plan §4b). */
export function nodeName(node: MapNode): string {
  const parts = [node.label]
  if (node.status) parts.push(statusWords(node.status))
  if (node.problems) parts.push(`${node.problems} problem${node.problems === 1 ? '' : 's'}`)
  return parts.join(', ')
}

const hidden = '!size-1 !min-w-0 !min-h-0 !border-0 !bg-transparent'

export const StatusNode = memo(function StatusNode({ data }: NodeProps<Node<StatusNodeData>>) {
  const { node, spawnedBy, selected, onSelect } = data
  if (node.ghost) {
    return (
      <div
        role="note"
        aria-label={`${spawnedBy ?? '?'} may spawn ${node.label}`}
        className="flex h-full w-full items-center justify-center rounded-md border border-dashed bg-background/60 px-2 text-xs text-muted-foreground"
      >
        <Handle type="target" position={Position.Top} isConnectable={false} className={hidden} />
        {node.label}
      </div>
    )
  }
  const select = () => onSelect(node.id)
  return (
    <Card
      role="button"
      tabIndex={0}
      aria-label={nodeName(node)}
      aria-pressed={selected}
      data-status={node.status}
      onClick={select}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault()
          select()
        }
      }}
      className={cn(
        // nopan: a press on a node selects it and starts no pan
        'nopan h-full w-full cursor-pointer gap-0.5 rounded-lg border-2 px-3 py-2 shadow-xs outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50',
        selected && 'ring-2 ring-ring',
      )}
      style={node.status ? { borderColor: `var(--status-${node.status})` } : undefined}
    >
      <Handle type="target" position={Position.Top} isConnectable={false} className={hidden} />
      <div className="flex items-center gap-1.5">
        {node.status && <StatusDot value={node.status} />}
        <span className="truncate text-sm font-medium">{node.label}</span>
        {node.problems ? (
          <Badge variant="destructive" className="ml-auto px-1.5 py-0" aria-hidden="true">{node.problems}</Badge>
        ) : null}
      </div>
      {node.sublabel && <div className="truncate text-xs text-muted-foreground">{node.sublabel}</div>}
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        {node.costUsd !== undefined && <Cost usd={node.costUsd} />}
        {node.stoppedBy && <span className="truncate">stopped by {node.stoppedBy}</span>}
      </div>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className={hidden} />
    </Card>
  )
})

const nodeTypes = { status: StatusNode }

/** Fits the view again when nodes come or go (a unit spawned, a seat added); a status change keeps the view. */
function RefitOnNewNodes({ ids }: { ids: string }) {
  const flow = useReactFlow()
  useEffect(() => {
    void flow.fitView({ padding: 0.15 })
  }, [ids, flow])
  return null
}

export function AgentMap({ nodes, edges, selected = null, onSelect, label }: AgentMapProps) {
  const placed = useMemo(() => layoutGraph(nodes, edges), [nodes, edges])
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
      data: { node, spawnedBy: spawner.get(node.id), selected: node.id === selected, onSelect },
    }))
  }, [nodes, edges, placed, selected, onSelect])
  const flowEdges = useMemo<Edge[]>(() => {
    const ids = new Set(nodes.map((n) => n.id))
    return edges
      .filter((e) => ids.has(e.from) && ids.has(e.to))
      .map((e) => ({
        id: `${e.from}->${e.to}:${e.kind}`,
        source: e.from,
        target: e.to,
        type: 'smoothstep',
        focusable: false,
        selectable: false,
        style: e.kind === 'dashed'
          ? { stroke: 'var(--muted-foreground)', strokeDasharray: '5 4', strokeWidth: 1.25 }
          : { stroke: 'var(--foreground)', strokeWidth: 1.5 },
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
        fitViewOptions={{ padding: 0.15 }}
        minZoom={0.2}
        proOptions={{ hideAttribution: true }}
      >
        <RefitOnNewNodes ids={nodes.map((n) => n.id).join('\n')} />
      </ReactFlow>
    </section>
  )
}
