// One cited value in its box (row F2, after ui/mockup's value-box.tsx), drawn only from a server-sent box segment:
// colour, background and border style as report.html draws them (no class letter: the kind is named in the tooltip); a tooltip names the kind, its meaning, the handle
// and (a paper value) its locator, which are also the box's accessible description.
import { useId } from 'react'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import type { BoxSegment } from '@/types/api'
import type { BoxKind } from '@/types/view'

/** provenance.boxes / report.render's meanings, word for word (as ui/mockup quotes them). */
export const BOX_MEANING: Record<BoxKind, string> = {
  evidence: 'a value a toolkit tool computed from data',
  choice: 'not from data: a value someone chose (what a call was given, the request\'s words), or one a tool computed only from choices',
  fixed: 'a value fixed by code: a tool\'s default or constant at its commit, or a commit record',
  paper: 'a value attributed to a paper at the stated place, not checked against its text: verify it in the PDF',
}

const BORDER: Record<BoxKind, string> = { evidence: '1px solid', choice: '1px dashed', fixed: '1px dotted', paper: '3px double' }

/** "<handle>[ · <locator>]": where the value comes from. */
export const boxSource = (box: BoxSegment) => (box.locator ? `${box.handle} · ${box.locator}` : box.handle)

export function ValueBox({ box }: { box: BoxSegment }) {
  const id = useId()
  const kind = box.kind
  // under a TooltipProvider: the app's, or Segments' own
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          data-box={kind}
          aria-describedby={id}
          className="mx-px inline-flex cursor-default items-baseline rounded-[4px] px-[3px] align-baseline font-mono text-[0.86em] leading-[1.35] tabular-nums focus-visible:outline-2"
          style={{ color: `var(--box-${kind})`, background: `var(--box-${kind}-bg)`, border: `${BORDER[kind]} var(--box-${kind})` }}
        >
          <span>{box.shown}</span>
          <span id={id} hidden>{`${kind}: ${BOX_MEANING[kind]}. ${boxSource(box)}`}</span>
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" className="max-w-80 text-left">
        <div className="mb-1 flex items-center gap-1.5 font-medium capitalize">
          <span className="inline-block size-2 rounded-[2px]" style={{ background: `var(--box-${kind})` }} />
          {kind}
        </div>
        <p className="opacity-85">{BOX_MEANING[kind]}.</p>
        <p className="mt-1.5 font-mono text-[11px] opacity-90">{boxSource(box)}</p>
      </TooltipContent>
    </Tooltip>
  )
}
