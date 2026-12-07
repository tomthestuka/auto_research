import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { RunStatePill } from "@/components/common/status";
import { ago, dateLabel, usd } from "@/lib/format";
import type { RunSummary } from "@/data/types";

interface Props {
  dup: RunSummary | null;
  onClose: () => void;
  onOpen: (id: string) => void;
  onResume: (id: string) => void;
  onNew: () => void;
}

/** Blocking: the same request and team already ran (409 duplicate from POST /api/runs). */
export function DuplicateDialog({ dup, onClose, onOpen, onResume, onNew }: Props) {
  const running = dup?.state === "running" || dup?.state === "starting";
  const resumable = dup && ["stopped", "failed", "died"].includes(dup.state);
  return (
    <AlertDialog open={!!dup} onOpenChange={(o) => !o && onClose()}>
      <AlertDialogContent className="sm:max-w-md">
        <AlertDialogHeader>
          <AlertDialogTitle>{running ? "This run is already running" : "This run has run before"}</AlertDialogTitle>
          <AlertDialogDescription>
            {running
              ? "The same question with the same team is running now. Open it to listen and talk, or launch a separate run with its own id."
              : "The same question with the same team ran before. Open it to read its reports, resume it from its ledger, or launch a new run."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {dup && (
          <div className="rounded-lg border bg-muted/40 p-3">
            <div className="flex items-center gap-2">
              <RunStatePill state={dup.state} />
              <span className="font-mono text-[11px] text-muted-foreground">{dup.run_id}</span>
              <span className="ml-auto text-xs tabular-nums text-muted-foreground">{usd(dup.cost)}</span>
            </div>
            <p className="mt-2 text-[13px] leading-snug">{dup.question}</p>
            <p className="mt-1 text-[11px] text-muted-foreground">
              Started {dateLabel(dup.started)} · {ago(dup.started)} ago{dup.reports.length ? ` · ${dup.reports.length} report${dup.reports.length > 1 ? "s" : ""}` : ""}
            </p>
          </div>
        )}
        <AlertDialogFooter className="gap-2 sm:justify-between">
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <div className="flex flex-col-reverse gap-2 sm:flex-row">
            <Button variant="outline" onClick={onNew}>
              Launch as new run
            </Button>
            {resumable && (
              <Button variant="outline" onClick={() => dup && onResume(dup.run_id)}>
                Resume it
              </Button>
            )}
            <Button onClick={() => dup && onOpen(dup.run_id)}>Open it</Button>
          </div>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
