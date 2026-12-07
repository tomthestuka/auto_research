import { useMemo } from "react";
import { Background, BackgroundVariant, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { GitBranch, User } from "lucide-react";
import { useStore } from "@/data/store";
import { FitOnResize } from "@/components/common/fit-on-resize";
import { StatusDot, statusVar } from "@/components/common/status";
import { DEF_ICON } from "@/features/new-run/topology-map";
import { layoutTree } from "@/lib/layout";
import { ago, usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { Unit } from "@/data/types";

const W = 220;
const H = 92;

type UnitData = { unit: Unit; selected: boolean; live: boolean };

function UnitNode({ data }: NodeProps<Node<UnitData>>) {
  const { unit: u, selected, live } = data;
  const isLink = u.kind === "link";
  const Icon = isLink ? GitBranch : (DEF_ICON[u.definition] ?? DEF_ICON.analyst);
  const muted = u.status === "stopped" || u.status === "not_started";
  return (
    <div
      className={cn(
        "relative w-[220px] cursor-pointer overflow-hidden rounded-xl border bg-card text-card-foreground shadow-[0_1px_2px_rgb(0_0_0/0.05)] transition-shadow hover:shadow-md",
        isLink && "border-dashed",
        selected && "ring-2 ring-ring ring-offset-2 ring-offset-canvas",
      )}
      style={{ borderColor: `color-mix(in oklch, ${statusVar(u.status)} ${u.status === "not_started" ? 45 : 70}%, transparent)` }}
    >
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0 !bg-transparent" />
      <div className="absolute inset-y-0 left-0 w-1" style={{ background: statusVar(u.status) }} />
      <div className="py-2.5 pr-3 pl-4">
        <div className="flex items-center gap-2">
          <Icon className={cn("size-3.5 shrink-0 text-muted-foreground")} />
          <span className={cn("truncate text-[13px] font-semibold", muted && "text-foreground/70")}>{u.instance}</span>
          {u.human && (
            <span className="inline-flex items-center gap-0.5 rounded-full border px-1.5 text-[10px] leading-4 text-muted-foreground" title="The root: it holds the human edge">
              <User className="size-2.5" /> you
            </span>
          )}
          <span className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-muted-foreground">{usd(u.cost)}</span>
        </div>
        <p className="mt-1 truncate font-mono text-[11px] text-muted-foreground">
          {isLink ? u.link?.tool : `${u.definition} · ${u.model}`}
        </p>
        <div
          className="mt-2 flex items-center gap-1.5 rounded-md px-1.5 py-1 text-[11.5px] leading-4 font-medium"
          style={{ background: statusVar(u.status, "-bg"), color: statusVar(u.status, "-fg") }}
        >
          <StatusDot status={u.status} live={live} className="size-1.5" />
          <span className="truncate">{isLink ? u.link?.stage : u.status_line}</span>
          {live && u.status !== "not_started" && <span className="ml-auto shrink-0 font-normal opacity-75 tabular-nums">{ago(u.since)}</span>}
        </div>
      </div>
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0 !bg-transparent" />
    </div>
  );
}

const nodeTypes = { unit: UnitNode };

/** The overseer sits beside the tree, not in it: it reviews every spawn and holds no edge. */
export function OverseerCard({ runId }: { runId: string }) {
  const { units, go, route } = useStore();
  const u = (units[runId] ?? []).find((x) => x.kind === "overseer");
  if (!u) return null;
  const Icon = DEF_ICON.overseer;
  const selected = route.page === "run" && route.unit === "overseer";
  return (
    <button
      onClick={() => go({ page: "run", runId, unit: "overseer" })}
      title="The overseer reviews every spawn before it starts; it judges how the work is cut, never the science."
      className={cn("flex w-[200px] items-start gap-2 rounded-xl border bg-card/90 px-3 py-2 text-left shadow-xs backdrop-blur transition-shadow hover:shadow-md", selected && "ring-2 ring-ring")}
    >
      <Icon className="mt-0.5 size-3.5 text-muted-foreground" />
      <span className="min-w-0 flex-1">
        <span className="flex items-center text-[12px] font-medium">
          overseer <span className="ml-auto font-mono text-[11px] font-normal tabular-nums text-muted-foreground">{usd(u.cost)}</span>
        </span>
        <span className="block text-[11px] text-muted-foreground">{u.status_line}</span>
      </span>
    </button>
  );
}

/** The run's instance tree, built from unit events alone: spawned units under their parents. */
export function InstanceMap({ runId, live }: { runId: string; live: boolean }) {
  const { units, route, go } = useStore();
  const list = units[runId] ?? [];
  const selected = route.page === "run" ? route.unit : undefined;

  const { nodes, edges } = useMemo(() => {
    const tree = list.filter((u) => u.kind !== "overseer");
    const boxes = tree.map((u) => ({ id: u.instance, width: W, height: H }));
    const links = tree.filter((u) => u.parent).map((u) => ({ source: u.parent!, target: u.instance }));
    const pos = layoutTree(boxes, links, { ranksep: 52, nodesep: 14, rankdir: "LR" });
    const nodes: Node[] = [
      ...tree.map((u) => ({ id: u.instance, type: "unit", position: pos[u.instance], data: { unit: u, selected: selected === u.instance, live } satisfies UnitData, draggable: false })),
    ];
    const edges: Edge[] = links.map((l) => {
      const child = tree.find((u) => u.instance === l.target);
      const color = "var(--muted-foreground)";
      return {
        id: `${l.source}-${l.target}`,
        source: l.source,
        target: l.target,
        type: "smoothstep",
        style: { stroke: color, strokeWidth: 1.4, strokeOpacity: child?.status === "stopped" ? 0.4 : 0.8 },
        markerEnd: { type: MarkerType.ArrowClosed, color, width: 14, height: 14 },
      };
    });
    return { nodes, edges };
  }, [list, selected, live]);

  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      fitView
      fitViewOptions={{ padding: "32px", maxZoom: 1 }}
      minZoom={0.3}
      maxZoom={1.6}
      nodesConnectable={false}
      proOptions={{ hideAttribution: true }}
      onNodeClick={(_e, n) => n.type === "unit" && go({ page: "run", runId, unit: (n.data as UnitData).unit.instance })}
    >
      <Background variant={BackgroundVariant.Dots} gap={18} size={1.2} color="var(--canvas-dot)" />
      <Controls showInteractive={false} position="bottom-right" />
      <FitOnResize watch={nodes.map((n) => n.id).join()} padding="32px" />
    </ReactFlow>
  );
}
