// A run before it starts (row L3 of ui_launch_nav): the launch's checks as the stream sends them, in place of the
// map. One line per check (its name, result and note), "<passed> of <total> checks passed" once the checklist
// summed them, and a refused launch's error; the run view replaces it at `started`. A run that ended without starting
// keeps it, with "The run's process ended before it started." in place of the spinner.
import { CircleAlert, CircleCheck, CircleDashed, CircleX, Loader2, TriangleAlert } from 'lucide-react'
import { useRunView } from '@/store/runView'
import type { LaunchCheck } from '@/types/api'

const MARK: Record<LaunchCheck['result'], { icon: typeof CircleCheck; tone: string }> = {
  passed: { icon: CircleCheck, tone: 'text-status-filed-fg' },
  warning: { icon: TriangleAlert, tone: 'text-status-waiting-fg' },
  failed: { icon: CircleX, tone: 'text-destructive' },
  not_run: { icon: CircleDashed, tone: 'text-muted-foreground' },
}

export function Launching({ runId, running }: { runId: string; running: boolean }) {
  const launch = useRunView((s) => s.runs[runId]?.launch ?? null)
  const checks = launch?.checks ?? []
  const summed = launch?.passed != null && launch.total != null
  return (
    <section aria-label="Launch" className="grid min-w-0 flex-1 place-items-start justify-center overflow-y-auto bg-canvas px-6 py-10">
      <div className="w-full max-w-xl space-y-4">
        <p className="flex items-center gap-2 text-[13px] text-muted-foreground">
          {launch?.state === 'refused'
            ? <><CircleAlert aria-hidden="true" className="size-4 text-destructive" /> The launch was refused.</>
            : !running
              ? <><CircleAlert aria-hidden="true" className="size-4 text-destructive" /> The run did not start.</>
              : <><Loader2 aria-hidden="true" className="size-4 animate-spin" /> {checks.length === 0 ? 'Starting the run; its checks appear here as they finish.' : 'Checking before the run starts.'}</>}
        </p>
        {checks.length > 0 && (
          <ul className="divide-y rounded-lg border bg-background">
            {checks.map((check) => {
              const { icon: Icon, tone } = MARK[check.result]
              return (
                <li key={check.name} aria-label={check.name} className="flex items-start gap-2.5 px-3 py-2 text-[13px]">
                  <Icon aria-hidden="true" className={`mt-0.5 size-4 shrink-0 ${tone}`} />
                  <span className="min-w-0 flex-1">
                    <span className="font-mono text-[12px]">{check.name}</span>{' '}
                    <span className={tone}>{check.result.replace('_', ' ')}</span>
                    {check.note && <span className="block text-[12px] text-muted-foreground">{check.note}</span>}
                  </span>
                </li>
              )
            })}
          </ul>
        )}
        {summed && <p className="text-[12.5px] text-muted-foreground">{launch.passed} of {launch.total} checks passed</p>}
        {!running && launch?.state !== 'refused' && (
          <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-[13px] text-destructive">The run's process ended before it started.</p>
        )}
        {launch?.error && <p role="alert" className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-[13px] text-destructive">{launch.error}</p>}
      </div>
    </section>
  )
}
