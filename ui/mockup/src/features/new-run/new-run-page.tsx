import { useState } from "react";
import { toast } from "sonner";
import { AlertCircle, CheckCircle2, ChevronDown, Download, FileUp, History, LayoutTemplate, Loader2, MessageSquareText, Play, ShieldCheck, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useStore } from "@/data/store";
import { DEFAULT_TOPOLOGY, DRAFT_TOPOLOGY } from "@/data/design";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { RunDot } from "@/components/common/status";
import { RequestPanel } from "./request-panel";
import { OverseerNote, TopologyMap } from "./topology-map";
import { SeatPanel } from "./seat-panel";
import { DuplicateDialog } from "./duplicate-dialog";
import type { RunSummary } from "@/data/types";

function ProblemsBar() {
  const { check, openSeat, checking } = useStore();
  if (checking)
    return (
      <div className="flex items-center gap-2 border-t bg-background px-4 py-2.5 text-[13px] text-muted-foreground">
        <Loader2 className="size-3.5 animate-spin" /> Checking the team against the run's configuration…
      </div>
    );
  if (!check) return null;
  if (check.problems.length === 0)
    return (
      <div className="flex items-center gap-2 border-t bg-background px-4 py-2.5 text-[13px]">
        <CheckCircle2 className="size-4 text-status-filed" /> No problems. The team is ready to launch.
      </div>
    );
  return (
    <div className="max-h-[38%] shrink-0 overflow-y-auto border-t border-destructive/30 bg-background">
      <p className="sticky top-0 flex items-center gap-2 border-b bg-background px-4 py-2 text-[13px] font-medium text-destructive">
        <AlertCircle className="size-4" /> {check.problems.length} problem{check.problems.length > 1 ? "s" : ""} to fix before launch
      </p>
      <ul className="divide-y">
        {check.problems.map((p) => (
          <li key={p.path}>
            <button className="flex w-full gap-4 px-4 py-2 text-left hover:bg-muted/60" onClick={() => p.seat && openSeat(p.seat)}>
              <span className="w-56 shrink-0 truncate pt-px font-mono text-[11.5px] text-muted-foreground">{p.path}</span>
              <span className="text-[12.5px] leading-snug">{p.message}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** New run: the request on the left, the team as a map on the right, a seat's form beside it. */
export function NewRunPage() {
  const { request, setRequest, topology, topologySource, setTopology, runCheck, checking, launch, runs, seat, openSeat, go, resume, check } = useStore();
  const seatProblems = (check?.problems ?? []).filter((p) => p.seat === seat).length;
  const [dup, setDup] = useState<RunSummary | null>(null);
  const [launching, setLaunching] = useState(false);

  const doLaunch = async (force = false) => {
    if (!request.question.trim()) {
      toast.error("Write a question first.");
      openSeat(null);
      setTimeout(() => document.getElementById("q")?.focus(), 50);
      return;
    }
    setLaunching(true);
    const problems = await runCheck();
    setLaunching(false);
    if (problems.length) return toast.error("Launch refused: fix the problems the check found.");
    const same = runs.find((r) => r.question.trim() === request.question.trim());
    if (same && !force) return setDup(same);
    const id = launch();
    toast.success(`Launched run ${id}`, { description: "Listening to its events." });
  };

  return (
    <div className="flex h-full min-w-0 flex-1 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-3 border-b px-5">
        <div className="min-w-0">
          <h1 className="text-[15px] font-semibold leading-5">New run</h1>
          <p className="text-[12px] leading-4 text-muted-foreground">
            Team: <span className="font-medium text-foreground/80">{topology.name}</span> · {topology.seats.length} seats · from {topologySource}
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm">
                <LayoutTemplate /> Load <ChevronDown className="opacity-60" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-64">
              <DropdownMenuLabel className="text-xs text-muted-foreground">Load a team</DropdownMenuLabel>
              <DropdownMenuItem onSelect={() => setTopology(DEFAULT_TOPOLOGY, "Default team")}>
                <LayoutTemplate /> Default team
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setTopology(DRAFT_TOPOLOGY, "timing_team.yaml")}>
                <FileUp /> From a file…
              </DropdownMenuItem>
              <DropdownMenuSub>
                <DropdownMenuSubTrigger>
                  <History className="mr-2 size-4 text-muted-foreground" /> From a past run
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="w-80">
                  {runs.map((r) => (
                    <DropdownMenuItem
                      key={r.run_id}
                      onSelect={() => {
                        setTopology(DEFAULT_TOPOLOGY, `run ${r.run_id}`);
                        setRequest({ question: r.question });
                      }}
                    >
                      <RunDot state={r.state} />
                      <span className="truncate">{r.question}</span>
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuSubContent>
              </DropdownMenuSub>
              <DropdownMenuSeparator />
              <p className="px-2 py-1 text-[11px] leading-snug text-muted-foreground">A past run loads its question and the team it recorded.</p>
            </DropdownMenuContent>
          </DropdownMenu>
          <Button variant="outline" size="sm" onClick={() => toast(`Saved ${topology.name}.yaml`, { description: "The team as a topology file (downloads folder)." })}>
            <Download /> Save
          </Button>
          <Button variant="outline" size="sm" onClick={() => runCheck()} disabled={checking}>
            {checking && !launching ? <Loader2 className="animate-spin" /> : <ShieldCheck />} Check
          </Button>
          <Button size="sm" onClick={() => doLaunch()} disabled={checking}>
            {launching ? <Loader2 className="animate-spin" /> : <Play />} Launch
          </Button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        <section className="flex min-w-0 flex-1 flex-col bg-canvas">
          <div className="relative min-h-0 flex-1">
            <TopologyMap />
            <div className="pointer-events-none absolute top-3 left-3 flex items-center gap-4 rounded-md bg-canvas/85 px-2 py-1 text-[11px] text-muted-foreground backdrop-blur">
              <span className="flex items-center gap-1.5">
                <svg width="22" height="6" aria-hidden>
                  <line x1="0" y1="3" x2="22" y2="3" stroke="currentColor" strokeWidth="1.5" />
                </svg>
                starting child
              </span>
              <span className="flex items-center gap-1.5">
                <svg width="22" height="6" aria-hidden>
                  <line x1="0" y1="3" x2="22" y2="3" stroke="currentColor" strokeWidth="1.2" strokeDasharray="4 3" />
                </svg>
                may spawn
              </span>
              <span>Click a seat to edit it.</span>
            </div>
            <div className="absolute top-3 right-3">
              <OverseerNote />
            </div>
          </div>
          <ProblemsBar />
        </section>
        <aside className="flex w-[400px] shrink-0 flex-col border-l bg-background">
          <div className="flex h-11 shrink-0 items-end gap-1 border-b px-2">
            <button
              onClick={() => openSeat(null)}
              className={cn("flex h-9 items-center gap-1.5 border-b-2 border-transparent px-3 text-[13px] text-muted-foreground transition-colors hover:text-foreground", !seat && "border-foreground font-medium text-foreground")}
            >
              <MessageSquareText className="size-4" /> Request
            </button>
            {seat && (
              <span className="flex h-9 items-center gap-1.5 border-b-2 border-foreground pr-1 pl-3 text-[13px] font-medium">
                Seat · {seat}
                {seatProblems > 0 && <span className="grid h-4 min-w-4 place-items-center rounded-full bg-destructive px-1 text-[10px] font-semibold text-white">{seatProblems}</span>}
                <button onClick={() => openSeat(null)} className="grid size-6 place-items-center rounded text-muted-foreground hover:bg-muted hover:text-foreground" aria-label="Close seat">
                  <X className="size-3.5" />
                </button>
              </span>
            )}
          </div>
          <div className="min-h-0 flex-1">
            {seat ? (
              <SeatPanel />
            ) : (
              <div className="h-full overflow-y-auto px-5 py-5">
                <RequestPanel />
              </div>
            )}
          </div>
        </aside>
      </div>

      <DuplicateDialog
        dup={dup}
        onClose={() => setDup(null)}
        onOpen={(id) => {
          setDup(null);
          go({ page: "run", runId: id });
        }}
        onResume={(id) => {
          setDup(null);
          resume(id);
          go({ page: "run", runId: id });
          toast.success(`Resumed run ${id}`);
        }}
        onNew={() => {
          setDup(null);
          void doLaunch(true);
        }}
      />
    </div>
  );
}
