import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { ArrowUp, GitBranch } from "lucide-react";
import { useStore } from "@/data/store";
import { sessionFor } from "@/data/sessions";
import { StatusPill } from "@/components/common/status";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { clock, kTokens, span, usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import { SessionEntry } from "./session-items";
import type { SessionItem, Unit } from "@/data/types";

const FILTERS = [
  { id: "all", label: "All" },
  { id: "text", label: "Text", kinds: ["model_text", "brief", "report"] },
  { id: "tools", label: "Tools", kinds: ["tool_call", "spawn"] },
  { id: "messages", label: "Messages", kinds: ["message", "steer", "brief"] },
  { id: "reports", label: "Reports", kinds: ["report"] },
] as const;

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10.5px] text-muted-foreground">{label}</p>
      <p className="text-[12px] font-medium whitespace-nowrap">{children}</p>
    </div>
  );
}

function SteerBox({ runId, unit, live }: { runId: string; unit: Unit; live: boolean }) {
  const steer = useStore((s) => s.steer);
  const [text, setText] = useState("");
  const reachable = live && (unit.status === "working" || unit.status === "waiting") && !unit.kind;
  const why = unit.kind === "link" ? `The coder talks only with its holder; steer ${unit.parent} instead.` : unit.kind === "overseer" ? "The overseer takes no steer: it judges each spawn on its own." : !live ? "The run is not running; resume it to steer." : unit.status === "stopped" ? `${unit.instance} was stopped by ${unit.stopped_by}; a steer cannot reach it.` : unit.status === "filed" ? `${unit.instance} has filed; its parent re-briefs it, or message it from a peer.` : unit.status === "failed" ? `${unit.instance} failed; its parent may spawn it again.` : "Not started yet.";
  const send = () => {
    if (!text.trim()) return;
    steer(runId, unit.instance, text.trim());
    toast.success(`Steer sent to ${unit.instance}`, { description: "It reads it at its next model call." });
    setText("");
  };
  return (
    <div className="border-t bg-background p-3">
      <div className={cn("rounded-xl border bg-card shadow-xs focus-within:ring-2 focus-within:ring-ring/40", !reachable && "opacity-60")}>
        <Textarea
          value={text}
          disabled={!reachable}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
          placeholder={reachable ? `Steer ${unit.instance}…` : why}
          className="min-h-11 resize-none border-0 bg-transparent px-3 py-2.5 text-[13px] shadow-none focus-visible:ring-0 dark:bg-transparent"
          rows={1}
        />
        <div className="flex items-center justify-between px-2 pb-2">
          <span className="pl-1 text-[11px] text-muted-foreground">{reachable ? "Direction, not evidence: it mints no receipt." : ""}</span>
          <Button size="icon-sm" className="rounded-lg" disabled={!reachable || !text.trim()} onClick={send} aria-label={`Steer ${unit.instance}`}>
            <ArrowUp />
          </Button>
        </div>
      </div>
    </div>
  );
}

/** One agent's session: its turns, model text, tool calls, messages, briefs, reports and compactions. */
export function SessionPanel({ runId, unit, live }: { runId: string; unit: Unit; live: boolean }) {
  const steers = useStore((s) => s.steers[`${runId}/${unit.instance}`]);
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("all");
  const session = useMemo(() => sessionFor(runId, unit), [runId, unit]);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => end.current?.scrollIntoView({ block: "end" }), [unit.instance, steers?.length]);

  const turns = session.turns.map((t, i) => (i === session.turns.length - 1 && steers ? { ...t, items: [...t.items, ...steers] } : t));
  const keep = (it: SessionItem) => {
    const f = FILTERS.find((x) => x.id === filter)!;
    return !("kinds" in f) || (f.kinds as readonly string[]).includes(it.kind) || it.kind === "end";
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="border-b px-4 pt-3 pb-3">
        <div className="flex items-center gap-2">
          {unit.kind === "link" && <GitBranch className="size-4 text-muted-foreground" />}
          <h2 className="truncate text-[15px] font-semibold">{unit.instance}</h2>
          <StatusPill status={unit.status} live={live}>
            {unit.status === "stopped" ? `Stopped by ${unit.stopped_by}` : undefined}
          </StatusPill>
          <span className="ml-auto font-mono text-[13px] font-medium tabular-nums">{usd(unit.cost)}</span>
        </div>
        <div className="mt-2.5 flex flex-wrap gap-x-6 gap-y-2">
          {unit.kind === "link" && unit.link ? (
            <>
              <Fact label="Tool">{unit.link.tool.split(".").pop()}</Fact>
              <Fact label="Coder">{unit.link.coder.split(" · ")[0]}</Fact>
              <Fact label="Co-lead">{unit.link.colead}</Fact>
              <Fact label="Submissions">{unit.link.submissions} of 3</Fact>
            </>
          ) : (
            <>
              <Fact label="Definition">{unit.definition}</Fact>
              <Fact label="Model">{unit.model}</Fact>
              <Fact label="Harness">{unit.runtime}</Fact>
              <Fact label="Parent">{unit.parent ?? (unit.human ? "you" : "run")}</Fact>
            </>
          )}
        </div>
        <div className="mt-3 flex gap-1">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              onClick={() => setFilter(f.id)}
              className={cn("rounded-full px-2.5 py-0.5 text-[12px] text-muted-foreground transition-colors hover:bg-muted", filter === f.id && "bg-secondary font-medium text-foreground")}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {turns.length === 0 && (
          <div className="grid h-full place-items-center px-8 text-center">
            <div>
              <p className="text-sm font-medium">No turns yet</p>
              <p className="mt-1 text-[13px] text-muted-foreground">{unit.instance} starts when its parent briefs it. Its turns appear here as they happen.</p>
            </div>
          </div>
        )}
        {turns.map((turn) => (
          <section key={turn.key} className="pb-2">
            <div className="sticky top-0 z-10 flex items-center gap-2 border-b bg-background/95 px-4 py-1.5 text-[11.5px] backdrop-blur">
              <span className="font-mono font-medium">{turn.key}</span>
              <span className="text-muted-foreground">
                {clock(turn.started)}–{turn.ended ? clock(turn.ended) : "now"} · {span(turn.started, turn.ended)}
              </span>
              <span className="ml-auto font-mono tabular-nums text-muted-foreground">
                {kTokens(turn.tokens)} ctx · {usd(turn.cost)}
              </span>
            </div>
            <div className="space-y-3 px-4 pt-3">
              {turn.items.filter(keep).map((it, i) => (
                <SessionEntry key={i} item={it} />
              ))}
            </div>
          </section>
        ))}
        <div ref={end} className="h-2" />
      </div>
      <SteerBox runId={runId} unit={unit} live={live} />
    </div>
  );
}
