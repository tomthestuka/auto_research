// A run's stop in progress (row S2 of ui_launch_nav): the stream's `stop` as the steps the run took, over the map.
// Each step with its time and how long after the request; while the run closes, how long it has been closing;
// "Stopped at <time>" once it ended; a refused stop with the run's reply. Nothing before a stop and after a resume
// (the store holds none then).
import { useRunView } from '@/store/runView'
import { durationSince, useNow } from '@/common/relativeTime'
import type { StopStep } from '@/types/api'
import { clock } from './notify'

function words(step: StopStep): string {
  const text = step.text ? `: ${step.text}` : ''
  switch (step.kind) {
    case 'requested': return `Stop requested${step.source ? ` from ${step.source}` : ''}`
    case 'accepted': return `The run took /stop${text}`
    case 'unit_ended': return `${step.unit ?? 'A unit'} ended${text}`
    case 'link_closed': return `The coding pipeline of ${step.unit ?? 'a unit'} closed${text}`
    case 'notice': return step.text ?? 'Notice from the run'
    case 'ended': return `The run ended${text}`
  }
}

export function Stopping({ runId }: { runId: string }) {
  const stop = useRunView((s) => s.runs[runId]?.stop ?? null)
  const now = useNow(1_000)
  if (!stop) return null
  const first = stop.steps[0]?.at
  const ended = stop.steps.find((s) => s.kind === 'ended')
  return (
    <section aria-label="Stopping" className="pointer-events-auto absolute top-14 left-3 z-20 w-80 max-w-[calc(100%-1.5rem)] rounded-xl border bg-background/95 px-3.5 py-2.5 text-[12.5px] shadow-sm backdrop-blur">
      <p className="font-medium">
        {stop.state === 'stopped' ? `Stopped at ${clock(ended?.at ?? stop.steps.at(-1)?.at)}`
          : stop.state === 'refused' ? 'The run refused the stop'
            : <>Stopping · <span className="tabular-nums">{durationSince(first, now) ?? '0s'}</span></>}
      </p>
      <ol className="mt-1.5 space-y-1">
        {stop.steps.map((step, i) => (
          <li key={`${i}:${step.kind}:${step.at}`} className="flex gap-2">
            <span className="shrink-0 tabular-nums text-muted-foreground">{clock(step.at)}</span>
            <span className="min-w-0 flex-1 break-words">{words(step)}</span>
            {first && i > 0 && <span className="shrink-0 tabular-nums text-muted-foreground">+{durationSince(first, Date.parse(step.at)) ?? '0s'}</span>}
          </li>
        ))}
      </ol>
    </section>
  )
}
