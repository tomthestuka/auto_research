// Draws server-sent segments (row F): text as markdown (streamdown), each box inline in its colour
// (`data-box` = kind, its shown value as text, its handle in the title / popover). No ⟦ ⟧ parsing here: the
// server decided every box with production's parser and box code (main's ruling Q4).
import { useId, useMemo, useState, type ComponentProps, type JSX } from 'react'
import { Streamdown } from 'streamdown'
import { cn } from '@/lib/utils'
import type { BoxKind, BoxSegment, Segment } from '@/types/api'

const LETTER: Record<BoxKind, string> = { evidence: 'E', choice: 'C', fixed: 'F', paper: 'P' }
const BORDER: Record<BoxKind, string> = { evidence: 'border-solid', choice: 'border-dashed', fixed: 'border-dotted', paper: 'border-double border-[3px]' }

/** One value box, drawn only from a server-sent segment. Its handle (and kind) is its accessible description. */
export function ValueBox({ box }: { box: BoxSegment }) {
  const id = useId()
  return (
    <span
      data-box={box.kind}
      aria-describedby={id}
      title={`${box.kind} · ${box.handle}`}
      className={cn('mx-0.5 inline-flex items-baseline gap-1 rounded-sm border px-1 font-mono text-[0.9em] tabular-nums', BORDER[box.kind])}
      style={{ color: `var(--box-${box.kind})`, borderColor: `var(--box-${box.kind})`, backgroundColor: `var(--box-${box.kind}-bg)` }}
    >
      <span aria-hidden="true" className="text-[0.7em] font-semibold">{LETTER[box.kind]}</span>
      {box.shown}
      <span id={id} hidden>{`${box.kind}, ${box.handle}`}</span>
    </span>
  )
}

/** A per-mount secret in each box placeholder, so no text a model wrote can pose as a box. */
function useNonce(): string {
  const [nonce] = useState(() => {
    const bytes = new Uint8Array(8)
    crypto.getRandomValues(bytes)
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  })
  return nonce
}

/** The segments as one markdown text, each box a link to `#ar-box-<nonce>-<index>` that the link renderer swaps
 *  for the box itself. */
export function segmentsMarkdown(segments: Segment[], nonce: string): string {
  return segments
    .map((s, i) => (s.type === 'text' ? s.text : `[${i}](#ar-box-${nonce}-${i})`))
    .join('')
}

type Rendered<T extends keyof JSX.IntrinsicElements> = ComponentProps<T> & { node?: unknown }

export function Segments({ segments, className }: { segments: Segment[]; className?: string }) {
  const nonce = useNonce()
  const components = useMemo(() => {
    const prefix = `#ar-box-${nonce}-`
    return {
      a: ({ href, children, node: _node, ...props }: Rendered<'a'>) => {
        if (href?.startsWith(prefix)) {
          const segment = segments[Number(href.slice(prefix.length))]
          if (segment?.type === 'box') return <ValueBox box={segment} />
        }
        return <a {...props} href={href} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2">{children}</a>
      },
      // the semantic elements (streamdown draws emphasis as spans)
      strong: ({ node: _node, ...props }: Rendered<'strong'>) => <strong className="font-semibold" {...props} />,
      em: ({ node: _node, ...props }: Rendered<'em'>) => <em {...props} />,
    }
  }, [nonce, segments])
  return (
    <Streamdown
      mode="static"
      parseIncompleteMarkdown={false}
      className={cn('text-sm leading-relaxed [&_p]:my-1', className)}
      components={components}
    >
      {segmentsMarkdown(segments, nonce)}
    </Streamdown>
  )
}
