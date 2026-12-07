import { useState } from "react";
import { ArrowDownLeft, ArrowUpRight, Ban, ChevronRight, CircleCheck, CircleX, FileText, Layers, Loader2, Navigation, Send, Sparkles, UserPlus, Wrench } from "lucide-react";
import { Markdown } from "@/components/common/markdown";
import { clock, kTokens, usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { SessionItem } from "@/data/types";

const shortTool = (t: string) => t.replace(/^research_toolkit\./, "");

/** JSON with short objects and arrays kept on one line. */
function compact(v: unknown, indent = ""): string {
  const flat = JSON.stringify(v);
  if (flat === undefined || flat.length <= 44 || v === null || typeof v !== "object") return flat ?? "";
  const inner = indent + "  ";
  if (Array.isArray(v)) return `[\n${v.map((x) => inner + compact(x, inner)).join(",\n")}\n${indent}]`;
  return `{\n${Object.entries(v).map(([k, x]) => `${inner}${JSON.stringify(k)}: ${compact(x, inner)}`).join(",\n")}\n${indent}}`;
}

function Meta({ children }: { children: React.ReactNode }) {
  return <span className="font-mono text-[10.5px] tabular-nums text-muted-foreground">{children}</span>;
}

function ToolCall({ item }: { item: Extract<SessionItem, { kind: "tool_call" }> }) {
  const [open, setOpen] = useState(false);
  const toolkit = item.tool.startsWith("research_toolkit.");
  return (
    <div className={cn("rounded-lg border bg-card", item.running && "border-status-working/50")}>
      <button className="flex w-full items-center gap-2 px-2.5 py-1.5 text-left" onClick={() => setOpen(!open)} aria-expanded={open}>
        <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
        {item.running ? <Loader2 className="size-3.5 shrink-0 animate-spin text-status-working" /> : toolkit ? <Wrench className="size-3.5 shrink-0 text-muted-foreground" /> : <Navigation className="size-3.5 shrink-0 text-muted-foreground" />}
        <span className="truncate font-mono text-[12px]">{shortTool(item.tool)}</span>
        <span className="ml-auto flex shrink-0 items-center gap-2">
          {item.receipt ? (
            <span className="rounded border px-1 font-mono text-[10.5px] text-foreground/80" title="The receipt the runtime minted for this call">
              {item.receipt}
            </span>
          ) : (
            !item.running && <span className="text-[10.5px] text-muted-foreground">{toolkit ? "navigation" : "harness"}</span>
          )}
          <Meta>{item.running ? "running" : item.duration_s !== undefined ? (item.duration_s < 60 ? `${item.duration_s.toFixed(1)}s` : `${Math.round(item.duration_s / 60)}m`) : ""}</Meta>
        </span>
      </button>
      {open && (
        <div className="space-y-2 border-t px-3 py-2.5">
          <div>
            <p className="mb-1 text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">Arguments</p>
            <pre className="overflow-x-auto rounded-md bg-muted/60 p-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all">{compact(item.args)}</pre>
          </div>
          <div>
            <p className="mb-1 text-[10.5px] font-medium tracking-wide text-muted-foreground uppercase">Result</p>
            {item.running ? (
              <p className="text-[12px] text-muted-foreground">Running since {clock(item.ts)}…</p>
            ) : (
              <pre className="max-h-64 overflow-auto rounded-md bg-muted/60 p-2 font-mono text-[11.5px] leading-relaxed whitespace-pre-wrap break-all">{item.result}</pre>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

/** One entry of an agent's session. */
export function SessionEntry({ item }: { item: SessionItem }) {
  switch (item.kind) {
    case "brief":
      return (
        <div className="rounded-lg border border-l-2 border-l-foreground/40 bg-muted/30 px-3 py-2.5">
          <p className="mb-1 flex items-center gap-1.5 text-[11.5px] font-medium text-muted-foreground">
            <FileText className="size-3.5" /> Brief from {item.from} · v{item.version}
            <span className="ml-auto">
              <Meta>{clock(item.ts)}</Meta>
            </span>
          </p>
          <Markdown text={item.text} />
        </div>
      );
    case "model_text":
      return (
        <div className="flex gap-2.5">
          <Sparkles className="mt-1 size-3.5 shrink-0 text-muted-foreground" />
          <Markdown text={item.text} className="min-w-0 flex-1" />
        </div>
      );
    case "tool_call":
      return <ToolCall item={item} />;
    case "message":
      return (
        <div className={cn("flex", item.direction === "out" ? "justify-end" : "justify-start")}>
          <div className={cn("max-w-[88%] rounded-2xl px-3 py-2", item.direction === "out" ? "rounded-br-md bg-secondary" : "rounded-bl-md border bg-card")}>
            <p className="mb-0.5 flex items-center gap-1 text-[11px] font-medium text-muted-foreground">
              {item.direction === "out" ? <ArrowUpRight className="size-3" /> : <ArrowDownLeft className="size-3" />}
              {item.direction === "out" ? `to ${item.peer}` : `from ${item.peer}`} · {clock(item.ts)}
            </p>
            <p className="text-[13px] leading-snug">{item.text}</p>
          </div>
        </div>
      );
    case "steer":
      return (
        <div className="flex justify-end">
          <div className="max-w-[88%] rounded-2xl rounded-br-md border border-status-waiting/40 bg-status-waiting-bg px-3 py-2">
            <p className="mb-0.5 flex items-center gap-1 text-[11px] font-medium text-status-waiting-fg">
              <Send className="size-3" /> Steer from you · {clock(item.ts)}
            </p>
            <p className="text-[13px] leading-snug">{item.text}</p>
          </div>
        </div>
      );
    case "report": {
      const ok = item.status === "succeeded";
      return (
        <div className="rounded-lg border bg-card">
          <div className="flex items-center gap-2 border-b px-3 py-2">
            {ok ? <CircleCheck className="size-4 text-status-filed" /> : <CircleX className="size-4 text-status-failed" />}
            <span className="text-[12.5px] font-medium">Filed {item.report_class.replace("_", " ")}</span>
            <span className="text-[11.5px] text-muted-foreground">to {item.to}</span>
            <span className="ml-auto">
              <Meta>{clock(item.ts)}</Meta>
            </span>
          </div>
          <Markdown text={item.summary} className="px-3 py-2.5" />
        </div>
      );
    }
    case "spawn":
      return (
        <div>
          <div className="flex items-center gap-2 text-[12.5px]">
            <UserPlus className="size-3.5 shrink-0 text-muted-foreground" />
            <span className="min-w-0 truncate">
              Spawned <span className="font-medium">{item.child}</span> <span className="text-muted-foreground">({item.definition} · {item.model})</span>
            </span>
            <span className={cn("ml-auto shrink-0 rounded-full px-1.5 text-[10.5px] font-medium", item.verdict === "approved" ? "bg-status-filed-bg text-status-filed-fg" : "bg-status-failed-bg text-status-failed-fg")}>
              overseer {item.verdict}
            </span>
          </div>
          {item.reason && <p className="mt-1 ml-5.5 rounded-md bg-status-failed-bg px-2 py-1 text-[11.5px] leading-snug text-status-failed-fg">{item.reason}</p>}
        </div>
      );
    case "compaction":
      return (
        <div className="flex items-center gap-2 py-1 text-[11.5px] text-muted-foreground">
          <span className="h-px flex-1 bg-border" />
          <Layers className="size-3.5" />
          Context compacted ({item.trigger}) · {kTokens(item.before)} → {kTokens(item.after)} tokens · {usd(item.cost)}
          <span className="h-px flex-1 bg-border" />
        </div>
      );
    case "end":
      return (
        <div
          className={cn(
            "flex items-start gap-2 rounded-lg px-3 py-2 text-[12.5px]",
            item.tone === "error" && "bg-status-failed-bg text-status-failed-fg",
            item.tone === "stopped" && "bg-status-stopped-bg text-status-stopped-fg",
            item.tone === "ok" && "bg-status-filed-bg text-status-filed-fg",
          )}
        >
          {item.tone === "error" ? <CircleX className="mt-0.5 size-3.5 shrink-0" /> : <Ban className="mt-0.5 size-3.5 shrink-0" />}
          {item.reason}
        </div>
      );
  }
}

