import { toast } from "sonner";
import { ChevronDown, FileText, MessagesSquare, OctagonX, RotateCcw, X } from "lucide-react";
import { useStore } from "@/data/store";
import { RunStatePill, STATUS_LABEL, StatusDot } from "@/components/common/status";
import { ConfirmPopover } from "@/components/common/confirm-popover";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { ago, dateLabel, span, usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import { InstanceMap, OverseerCard } from "./instance-map";
import { ConversationPanel } from "./conversation-panel";
import { SessionPanel } from "./session-panel";
import type { RunSummary, UnitStatus } from "@/data/types";

const CHANNEL: Record<RunSummary["channel"], string> = { ui: "this page", telegram: "Telegram + this page", cli: "terminal + this page", unattended: "unattended" };

function Banner({ run }: { run: RunSummary }) {
  if (run.state === "running") return null;
  const tone = run.state === "finished" ? "filed" : run.state === "stopped" ? "stopped" : run.state === "starting" ? "working" : "failed";
  const text =
    run.state === "starting"
      ? "Launched. Preflight checks run before any model call; the seats start when it passes."
      : run.state === "finished"
        ? `Finished ${dateLabel(run.ended!)} after ${span(run.started, run.ended)}. ${run.ended_reason ?? ""}`
        : run.ended_reason ?? "";
  return (
    <div className="absolute top-3 left-1/2 z-10 flex w-max max-w-[min(640px,calc(100%-2rem))] -translate-x-1/2 items-center gap-3 rounded-xl border px-3.5 py-2 text-[12.5px] shadow-sm backdrop-blur" style={{ background: `color-mix(in oklch, var(--status-${tone}-bg) 92%, transparent)`, color: `var(--status-${tone}-fg)`, borderColor: `color-mix(in oklch, var(--status-${tone}) 35%, transparent)` }}>
      <span className="leading-snug">{text}</span>
    </div>
  );
}

/** Run view: the instance tree in the middle, the human edge or an agent's session on the right. */
export function RunPage({ runId, unitName }: { runId: string; unitName?: string }) {
  const { runs, units, go, stop, resume } = useStore();
  const run = runs.find((r) => r.run_id === runId);
  if (!run) return <div className="grid flex-1 place-items-center text-sm text-muted-foreground">No run {runId}.</div>;
  const list = units[runId] ?? [];
  const unit = list.find((u) => u.instance === unitName);
  const live = run.state === "running";
  const resumable = ["stopped", "failed", "died"].includes(run.state);
  const counts = list.filter((u) => u.kind !== "overseer").reduce<Partial<Record<UnitStatus, number>>>((a, u) => ({ ...a, [u.status]: (a[u.status] ?? 0) + 1 }), {});

  const resumeButton = (size: "sm" | "xs") => (
    <ConfirmPopover
      title="Resume this run?"
      confirm="Resume"
      body={
        <>
          It restarts from its ledger: units continue mid-turn, calls in flight are answered as interrupted, stopped units stay stopped. Spend continues from <span className="font-medium text-foreground">{usd(run.cost)}</span>.
        </>
      }
      onConfirm={() => {
        resume(runId);
        toast.success("Resumed from the ledger");
      }}
    >
      <Button size={size} variant={size === "xs" ? "outline" : "default"} className={cn(size === "xs" && "h-7 shrink-0 bg-background/70")}>
        <RotateCcw /> Resume
      </Button>
    </ConfirmPopover>
  );

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <header className="flex min-h-14 shrink-0 items-center gap-4 border-b px-5 py-2">
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-[15px] leading-5 font-semibold" title={run.question}>
            {run.question}
          </h1>
          <p className="mt-0.5 flex items-center gap-2 text-[12px] text-muted-foreground">
            <RunStatePill state={run.state} />
            <span className="font-mono text-[11px]">{run.run_id}</span>
            <span aria-hidden>·</span>
            <span>
              started {dateLabel(run.started)}, {live || run.state === "starting" ? `${ago(run.started)} ago` : `ran ${span(run.started, run.ended)}`}
            </span>
            <span aria-hidden>·</span>
            <span>{CHANNEL[run.channel]}</span>
          </p>
        </div>
        <div className="text-right">
          <p className="font-mono text-[15px] font-semibold tabular-nums">{usd(run.cost)}</p>
          <p className="text-[11px] text-muted-foreground">spent</p>
        </div>
        <div className="flex items-center gap-2">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" disabled={run.reports.length === 0}>
                <FileText /> Report{run.reports.length ? ` v${Math.max(...run.reports)}` : ""} <ChevronDown className="opacity-60" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56">
              {[...run.reports].reverse().map((v, i) => (
                <div key={v}>
                  {i > 0 && <DropdownMenuSeparator />}
                  <DropdownMenuLabel className="text-xs text-muted-foreground">Version {v}{i === 0 ? " · latest" : ""}</DropdownMenuLabel>
                  {["report.html", "report.pdf", "report.tex"].map((f) => (
                    <DropdownMenuItem key={f} onSelect={() => toast(`Opens v${v}/${f}`, { description: "In a new tab, served from the run's folder." })}>
                      <span className="font-mono text-[12px]">{f}</span>
                    </DropdownMenuItem>
                  ))}
                </div>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          {resumable && resumeButton("sm")}
          {(live || run.state === "starting") && (
            <ConfirmPopover
              destructive
              title="Stop this run?"
              confirm="Stop run"
              body="Every unit stops, leaf to root; a report already accepted is still delivered. Nothing new starts. You can resume it later from its ledger."
              onConfirm={() => {
                stop(runId);
                toast("Run stopped", { description: "Units stopped leaf to root." });
              }}
            >
              <Button variant="outline" size="sm" className="hover:border-destructive/40 hover:text-destructive">
                <OctagonX /> Stop
              </Button>
            </ConfirmPopover>
          )}
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <section className="relative min-w-0 flex-1 bg-canvas">
          <InstanceMap runId={runId} live={live} />
          <div className="absolute bottom-10 left-3 z-10">
            <OverseerCard runId={runId} />
          </div>
          <Banner run={run} />
          <div className="pointer-events-none absolute bottom-3 left-3 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md bg-canvas/85 px-2 py-1 text-[11px] text-muted-foreground backdrop-blur">
            {(Object.keys(STATUS_LABEL) as UnitStatus[]).map((s) => (
              <span key={s} className={cn("flex items-center gap-1.5", !counts[s] && "opacity-45")}>
                <StatusDot status={s} live={false} />
                {STATUS_LABEL[s]}
                {counts[s] ? <span className="tabular-nums">{counts[s]}</span> : null}
              </span>
            ))}
          </div>
        </section>

        <aside className="flex w-[440px] shrink-0 flex-col border-l bg-background">
          <div className="flex h-11 shrink-0 items-end gap-1 border-b px-2">
            <button
              onClick={() => go({ page: "run", runId })}
              className={cn("flex h-9 items-center gap-1.5 rounded-t-md border-b-2 border-transparent px-3 text-[13px] text-muted-foreground transition-colors hover:text-foreground", !unit && "border-foreground font-medium text-foreground")}
            >
              <MessagesSquare className="size-4" /> Conversation
            </button>
            {unit && (
              <span className="flex h-9 items-center gap-1.5 rounded-t-md border-b-2 border-foreground pr-1 pl-3 text-[13px] font-medium">
                <StatusDot status={unit.status} live={live} />
                {unit.instance}
                <button onClick={() => go({ page: "run", runId })} className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground" aria-label="Close session">
                  <X className="size-3.5" />
                </button>
              </span>
            )}
          </div>
          <div className="min-h-0 flex-1">{unit ? <SessionPanel runId={runId} unit={unit} live={live} /> : <ConversationPanel run={run} />}</div>
        </aside>
      </div>
    </div>
  );
}
