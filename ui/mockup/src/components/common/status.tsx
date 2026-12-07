import { cn } from "@/lib/utils";
import type { RunState, UnitStatus } from "@/data/types";

export const STATUS_LABEL: Record<UnitStatus, string> = {
  not_started: "Not started",
  working: "Working",
  waiting: "Waiting",
  filed: "Filed",
  failed: "Failed",
  stopped: "Stopped",
};

/** CSS colours of a unit status, from the theme (--status-<value>). */
export const statusVar = (s: UnitStatus, part: "" | "-fg" | "-bg" = "") => `var(--status-${s}${part})`;

export function StatusDot({ status, live = true, className }: { status: UnitStatus; live?: boolean; className?: string }) {
  return (
    <span
      aria-hidden
      className={cn("inline-block size-2 shrink-0 rounded-full", status === "working" && live && "animate-status-pulse", className)}
      style={{ background: statusVar(status) }}
    />
  );
}

export function StatusPill({ status, live = true, children }: { status: UnitStatus; live?: boolean; children?: React.ReactNode }) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium leading-4"
      style={{ background: statusVar(status, "-bg"), color: statusVar(status, "-fg") }}
    >
      <StatusDot status={status} live={live} className="size-1.5" />
      {children ?? STATUS_LABEL[status]}
    </span>
  );
}

const RUN_STATE: Record<RunState, { label: string; status: UnitStatus; ring?: boolean }> = {
  starting: { label: "Starting", status: "working", ring: true },
  running: { label: "Running", status: "working" },
  finished: { label: "Finished", status: "filed" },
  stopped: { label: "Stopped", status: "stopped" },
  failed: { label: "Failed", status: "failed" },
  died: { label: "Died", status: "failed", ring: true },
};

export const runStateLabel = (s: RunState) => RUN_STATE[s].label;

export function RunDot({ state, className }: { state: RunState; className?: string }) {
  const r = RUN_STATE[state];
  return (
    <span
      aria-label={r.label}
      className={cn("inline-block size-2 shrink-0 rounded-full", state === "running" && "animate-status-pulse", className)}
      style={r.ring ? { boxShadow: `inset 0 0 0 1.5px ${statusVar(r.status)}` } : { background: statusVar(r.status) }}
    />
  );
}

export function RunStatePill({ state }: { state: RunState }) {
  const r = RUN_STATE[state];
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium"
      style={{ background: statusVar(r.status, "-bg"), color: statusVar(r.status, "-fg") }}
    >
      <RunDot state={state} className="size-1.5" />
      {r.label}
    </span>
  );
}
