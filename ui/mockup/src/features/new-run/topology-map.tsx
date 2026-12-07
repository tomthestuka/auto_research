import { useMemo } from "react";
import { Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { BookOpen, Eye, FlaskConical, Scale, User } from "lucide-react";
import { useStore } from "@/data/store";
import { FitOnResize } from "@/components/common/fit-on-resize";
import { TEMPLATES } from "@/data/design";
import { layoutTree } from "@/lib/layout";
import { cn } from "@/lib/utils";
import type { SeatSpec } from "@/data/types";

const W = 236;
const H = 88;

export const DEF_ICON: Record<string, React.ComponentType<{ className?: string }>> = {
  reviewer: Scale,
  librarian_io: BookOpen,
  analyst: FlaskConical,
  overseer: Eye,
};

type SeatData = { seat: SeatSpec; problems: number; selected: boolean };
type TemplateData = { names: string[] };

function SeatNode({ data }: NodeProps<Node<SeatData>>) {
  const { seat, problems, selected } = data;
  const Icon = DEF_ICON[seat.definition] ?? FlaskConical;
  const tpl = TEMPLATES.find((t) => t.name === seat.definition);
  const model = seat.edits.model ?? tpl?.model ?? "";
  return (
    <div
      className={cn(
        "relative w-[236px] cursor-pointer rounded-xl border bg-card px-3 py-2.5 text-card-foreground shadow-[0_1px_2px_rgb(0_0_0/0.04)] transition-shadow hover:shadow-md",
        selected && "ring-2 ring-ring ring-offset-2 ring-offset-canvas",
        problems > 0 && "border-destructive/60",
      )}
    >
      <Handle type="target" position={Position.Top} className="!size-1.5 !border-0 !bg-transparent" />
      <div className="flex items-center gap-2">
        <span className="grid size-6 place-items-center rounded-md bg-muted text-muted-foreground">
          <Icon className="size-3.5" />
        </span>
        <span className="truncate text-[13px] font-semibold">{seat.name}</span>
        {seat.human && <span className="ml-auto rounded-full bg-primary px-1.5 py-px text-[10px] font-medium text-primary-foreground">root</span>}
      </div>
      <p className="mt-1.5 truncate font-mono text-[11px] text-muted-foreground">
        {seat.definition} · {model.split("/")[1] ?? model}
      </p>
      <p className="mt-0.5 truncate text-[11.5px] text-muted-foreground/90">{seat.edits.summary ?? tpl?.summary}</p>
      {problems > 0 && (
        <span className="absolute -top-2 -right-2 grid h-5 min-w-5 place-items-center rounded-full bg-destructive px-1 text-[11px] font-semibold text-white shadow-sm">{problems}</span>
      )}
      <Handle type="source" position={Position.Bottom} className="!size-1.5 !border-0 !bg-transparent" />
    </div>
  );
}

function TemplateNode({ data }: NodeProps<Node<TemplateData>>) {
  return (
    <div className="w-[236px] rounded-xl border border-dashed border-muted-foreground/45 bg-canvas/70 px-3 py-2">
      <Handle type="target" position={Position.Top} className="!size-1.5 !border-0 !bg-transparent" />
      <p className="text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">may spawn</p>
      <div className="mt-1 flex flex-wrap gap-1">
        {data.names.map((n) => (
          <span key={n} className="rounded-md border border-dashed border-muted-foreground/40 px-1.5 py-px text-[11px] text-foreground/75">
            {n}
          </span>
        ))}
      </div>
    </div>
  );
}

function HumanNode() {
  return (
    <div className="flex items-center gap-1.5 rounded-full border bg-card px-3 py-1.5 text-[12px] font-medium shadow-xs">
      <User className="size-3.5" /> You
      <Handle type="source" position={Position.Bottom} className="!size-1.5 !border-0 !bg-transparent" />
    </div>
  );
}

export function OverseerNote() {
  return (
    <div className="w-[210px] rounded-xl border bg-card/90 px-3 py-2 text-muted-foreground shadow-xs backdrop-blur">
      <div className="flex items-center gap-1.5 text-[12px] font-medium text-foreground/80">
        <Eye className="size-3.5" /> overseer
      </div>
      <p className="mt-0.5 text-[10.5px] leading-snug">every run · reviews each spawn before it starts</p>
    </div>
  );
}

const nodeTypes = { seat: SeatNode, template: TemplateNode, human: HumanNode };

/** The topology as a map: solid edges to starting children, dashed edges to what a seat may spawn. */
export function TopologyMap() {
  const { topology, check, seat: selected, openSeat } = useStore();
  const { nodes, edges } = useMemo(() => {
    const seats = topology.seats;
    const spawnOf = (s: SeatSpec) => s.edits.grant?.spawn ?? TEMPLATES.find((t) => t.name === s.definition)?.grant.spawn ?? [];
    const spawners = seats.filter((s) => spawnOf(s).length > 0);
    const boxes = [
      { id: "human", width: 80, height: 32 },
      ...seats.map((s) => ({ id: `seat:${s.name}`, width: W, height: H })),
      ...spawners.map((s) => ({ id: `tpl:${s.name}`, width: 236, height: 52 })),
    ];
    const solid = seats.filter((s) => s.parent).map((s) => ({ source: `seat:${s.parent}`, target: `seat:${s.name}`, weight: 4 }));
    const root = seats.find((s) => !s.parent);
    const dashed = spawners.map((s) => ({ source: `seat:${s.name}`, target: `tpl:${s.name}`, weight: 1 }));
    const links = [...(root ? [{ source: "human", target: `seat:${root.name}`, weight: 4 }] : []), ...solid, ...dashed];
    const pos = layoutTree(boxes, links, { ranksep: 56, nodesep: 28 });
    const problemsBySeat = (name: string) => (check?.problems ?? []).filter((p) => p.seat === name).length;
    const nodes: Node[] = [
      { id: "human", type: "human", position: pos.human, data: {}, selectable: false, draggable: false },
      ...seats.map((s) => ({ id: `seat:${s.name}`, type: "seat", position: pos[`seat:${s.name}`], data: { seat: s, problems: problemsBySeat(s.name), selected: selected === s.name } satisfies SeatData, draggable: false })),
      ...spawners.map((s) => ({ id: `tpl:${s.name}`, type: "template", position: pos[`tpl:${s.name}`], data: { names: spawnOf(s) } satisfies TemplateData, selectable: false, draggable: false })),
    ];
    const strong = "var(--muted-foreground)";
    const edges: Edge[] = [
      ...(root ? [{ id: "human-root", source: "human", target: `seat:${root.name}`, type: "smoothstep", style: { stroke: "var(--foreground)", strokeWidth: 1.6 }, markerEnd: { type: MarkerType.ArrowClosed, color: "var(--foreground)", width: 14, height: 14 } }] : []),
      ...solid.map((l) => ({ id: `${l.source}-${l.target}`, source: l.source, target: l.target, type: "smoothstep", style: { stroke: strong, strokeWidth: 1.5 }, markerEnd: { type: MarkerType.ArrowClosed, color: strong, width: 14, height: 14 } })),
      ...dashed.map((l) => ({ id: `${l.source}-${l.target}`, source: l.source, target: l.target, type: "smoothstep", style: { stroke: "var(--muted-foreground)", strokeOpacity: 0.55, strokeWidth: 1.2, strokeDasharray: "5 4" } })),
    ];
    return { nodes, edges };
  }, [topology, check, selected]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      fitViewOptions={{ padding: "40px", maxZoom: 1 }}
      minZoom={0.3}
      maxZoom={1.6}
      nodesConnectable={false}
      proOptions={{ hideAttribution: true }}
      onNodeClick={(_e, n) => n.type === "seat" && openSeat((n.data as SeatData).seat.name)}
      onPaneClick={() => openSeat(null)}
    >
      <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--canvas-dot)" />
      <Controls showInteractive={false} position="bottom-right" />
      <FitOnResize watch={nodes.map((n) => n.id).join()} padding="40px" />
    </ReactFlow>
  );
}
