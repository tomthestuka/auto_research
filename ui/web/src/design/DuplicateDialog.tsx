// Blocking: the same request and team already ran (409 duplicate from POST /api/runs; the mockup's dialog). Resume is
// offered only for a run the server says stopped, failed or died (`run_state`).
import { useRuns } from '@/api/queries'
import { Cost } from '@/common/Cost'
import { relativeAgo } from '@/common/relativeTime'
import { RunStatePill } from '@/common/StatusDot'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import type { Duplicate } from '@/types/api'

const RESUMABLE = new Set(['stopped', 'failed', 'died'])

interface Props {
  dup: Duplicate | null
  busy: boolean
  onClose(): void
  onOpen(runId: string): void
  onResume(runId: string): void
  onNew(): void
}

export function DuplicateDialog({ dup, busy, onClose, onOpen, onResume, onNew }: Props) {
  const listed = useRuns().data?.find((r) => r.id === dup?.run_id)
  const running = dup?.run_state === 'running' || (dup?.run_state == null && dup?.duplicate === 'running')
  const resumable = dup?.run_state != null && RESUMABLE.has(dup.run_state)
  const ago = relativeAgo(listed?.started)
  const state = dup?.run_state ?? listed?.state
  return (
    <AlertDialog open={dup !== null} onOpenChange={(open) => !open && onClose()}>
      <AlertDialogContent className="sm:max-w-md">
        <AlertDialogHeader>
          <AlertDialogTitle>{running ? 'This run is already running' : 'This run has run before'}</AlertDialogTitle>
          <AlertDialogDescription>
            {running
              ? 'The same question with the same team is running now. Open it to listen and talk, or launch a separate run with its own id.'
              : resumable
                ? 'The same question with the same team ran before. Open it to read its reports, resume it from its ledger, or launch a new run.'
                : 'The same question with the same team ran before. Open it to read its reports, or launch a new run.'}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {dup && (
          <div className="min-w-0 rounded-lg border bg-muted/40 p-3">
            <div className="flex items-center gap-2 text-[12px]">
              {state && <RunStatePill value={state} live={false} />}
              <span className="min-w-0 truncate font-mono text-[11px] text-muted-foreground" title={dup.run_id}>{dup.run_id}</span>
              {listed?.cost_usd != null && <Cost usd={listed.cost_usd} className="ml-auto shrink-0 text-xs tabular-nums text-muted-foreground" />}
            </div>
            {ago && <p className="mt-2 text-[12px] text-muted-foreground">Started {ago}</p>}
            {listed?.question && <p className="mt-2 text-[13px] leading-snug">{listed.question}</p>}
          </div>
        )}
        <AlertDialogFooter className="gap-2 sm:justify-between">
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          <div className="flex flex-col-reverse gap-2 sm:flex-row">
            <Button variant="outline" disabled={busy} onClick={onNew}>Launch as new run</Button>
            {resumable && dup && <Button variant="outline" disabled={busy} onClick={() => onResume(dup.run_id)}>Resume it</Button>}
            <Button disabled={busy} onClick={() => dup && onOpen(dup.run_id)}>Open it</Button>
          </div>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
