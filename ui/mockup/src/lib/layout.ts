// Deterministic layout (top-down or left-right) of a tree with dagre (no layout file: ruling, round 3 (d)).
import dagre from "@dagrejs/dagre";

export interface Box { id: string; width: number; height: number; rank?: "same-bottom" }
export interface Link { source: string; target: string; weight?: number }

export function layoutTree(boxes: Box[], links: Link[], opts: { ranksep?: number; nodesep?: number; rankdir?: "TB" | "LR" } = {}) {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: opts.rankdir ?? "TB", ranksep: opts.ranksep ?? 64, nodesep: opts.nodesep ?? 28, marginx: 16, marginy: 16 });
  g.setDefaultEdgeLabel(() => ({}));
  boxes.forEach((b) => g.setNode(b.id, { width: b.width, height: b.height }));
  links.forEach((l) => g.setEdge(l.source, l.target, { weight: l.weight ?? 1 }));
  dagre.layout(g);
  const pos: Record<string, { x: number; y: number }> = {};
  boxes.forEach((b) => {
    const n = g.node(b.id);
    pos[b.id] = { x: n.x - b.width / 2, y: n.y - b.height / 2 };
  });
  return pos;
}
