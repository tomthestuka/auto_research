import { Moon, Plus, Radio, Sun, Waypoints } from "lucide-react";
import { useStore } from "@/data/store";
import { RunDot, runStateLabel } from "@/components/common/status";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { day, usd } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { RunSummary } from "@/data/types";

/** The left rail: New run, then the runs newest first (selecting one connects to it). */
export function Sidebar() {
  const { runs, route, go, theme, setTheme } = useStore();
  const groups = new Map<string, RunSummary[]>();
  for (const r of [...runs].sort((a, b) => b.started.localeCompare(a.started))) {
    const g = day(r.started);
    groups.set(g, [...(groups.get(g) ?? []), r]);
  }
  const selected = route.page === "run" ? route.runId : null;

  return (
    <aside className="flex h-full w-[264px] shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-foreground">
      <div className="flex h-14 items-center gap-2.5 px-4">
        <span className="grid size-7 place-items-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
          <Waypoints className="size-4" />
        </span>
        <span className="text-[15px] font-semibold tracking-tight">auto_research</span>
      </div>

      <div className="px-3 pb-2">
        <button
          onClick={() => go({ page: "new" })}
          className={cn(
            "flex h-9 w-full items-center gap-2 rounded-lg border border-sidebar-border bg-background px-3 text-sm font-medium shadow-xs transition-colors hover:bg-sidebar-accent",
            route.page === "new" && "border-transparent bg-sidebar-accent shadow-none",
          )}
        >
          <Plus className="size-4" />
          New run
        </button>
      </div>

      <nav className="min-h-0 flex-1 overflow-y-auto px-3 pb-3" aria-label="Runs">
        {runs.length === 0 && <p className="px-2 py-6 text-center text-[13px] text-muted-foreground">No runs yet. Start one with New run.</p>}
        {[...groups].map(([label, rs]) => (
          <div key={label} className="mt-3">
            <p className="px-2 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground">{label}</p>
            <ul className="space-y-px">
              {rs.map((r) => {
                const active = r.run_id === selected;
                const live = r.state === "running" || r.state === "starting";
                return (
                  <li key={r.run_id}>
                    <button
                      onClick={() => go({ page: "run", runId: r.run_id })}
                      title={r.question}
                      className={cn(
                        "group flex w-full items-start gap-2.5 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-sidebar-accent/70",
                        active && "bg-sidebar-accent hover:bg-sidebar-accent",
                      )}
                    >
                      <RunDot state={r.state} className="mt-[7px]" />
                      <span className="min-w-0 flex-1">
                        <span className={cn("block truncate text-[13px] leading-5", active ? "font-medium text-sidebar-accent-foreground" : "text-sidebar-foreground/90")}>{r.question}</span>
                        <span className="flex items-center gap-1.5 text-[11px] leading-4 text-muted-foreground">
                          <span>{runStateLabel(r.state)}</span>
                          <span aria-hidden>·</span>
                          <span className="tabular-nums">{usd(r.cost)}</span>
                          {active && live && (
                            <span className="ml-auto inline-flex items-center gap-1 text-status-working-fg">
                              <Radio className="size-3" /> listening
                            </span>
                          )}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
        ))}
      </nav>

      <div className="flex items-center justify-between border-t border-sidebar-border px-4 py-2.5">
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground">
              <span className="size-1.5 rounded-full bg-status-filed" /> 127.0.0.1:8765
            </span>
          </TooltipTrigger>
          <TooltipContent side="top">UI server connected (local only)</TooltipContent>
        </Tooltip>
        <div className="flex rounded-md border border-sidebar-border p-0.5" role="radiogroup" aria-label="Theme">
          {(["light", "dark"] as const).map((t) => (
            <button
              key={t}
              role="radio"
              aria-checked={theme === t}
              aria-label={`${t} theme`}
              onClick={() => setTheme(t)}
              className={cn("grid size-6 place-items-center rounded text-muted-foreground transition-colors", theme === t && "bg-background text-foreground shadow-xs dark:bg-sidebar-accent")}
            >
              {t === "light" ? <Sun className="size-3.5" /> : <Moon className="size-3.5" />}
            </button>
          ))}
        </div>
      </div>
    </aside>
  );
}
