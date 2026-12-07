// Draws server-sent segments (row F): text as markdown (streamdown), each box inline in its colour
// (`data-box` = kind, its shown value as text, its handle in the title / popover). No ⟦ ⟧ parsing here: the
// server decided every box with production's parser and box code (main's ruling Q4).
import { useId, useMemo, useRef, useState, type ComponentProps, type JSX } from 'react'
import { defaultRehypePlugins, Streamdown } from 'streamdown'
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

/** A per-mount secret in each box token, so no text a model wrote can pose as a box. */
function useNonce(): string {
  const [nonce] = useState(() => {
    const bytes = new Uint8Array(8)
    crypto.getRandomValues(bytes)
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  })
  return nonce
}

// Private-use characters around a box token: markdown gives them no meaning, so a token survives in any context
// (prose, emphasis, a code span, a code block, after "!").
const OPEN = '\uE000'
const CLOSE = '\uE001'

/** The segments as one markdown text, each box a token `<OPEN><nonce>:<index><CLOSE>` that `rehypeBoxes` turns
 *  into an `arbox` element drawn as the box. Anything that is not a box segment is text. */
export function segmentsMarkdown(segments: Segment[], nonce: string): string {
  return segments.map((s, i) => (s.type === 'box' ? `${OPEN}${nonce}:${i}${CLOSE}` : (s as { text?: string }).text ?? '')).join('')
}

interface HastNode { type: string; value?: string; tagName?: string; properties?: Record<string, unknown>; children?: HastNode[] }

/** A rehype step, run after streamdown's sanitiser: every token carrying this mount's nonce, in any text node,
 *  becomes an `arbox` element. */
function rehypeBoxes(nonce: string) {
  const token = new RegExp(`${OPEN}${nonce}:(\\d+)${CLOSE}`, 'g')
  const walk = (node: HastNode) => {
    if (!node.children) return
    const out: HastNode[] = []
    for (const child of node.children) {
      if (child.type === 'text' && child.value?.includes(OPEN)) {
        let last = 0
        for (const m of child.value.matchAll(token)) {
          if (m.index > last) out.push({ type: 'text', value: child.value.slice(last, m.index) })
          out.push({ type: 'element', tagName: 'arbox', properties: { dataIndex: m[1] }, children: [] })
          last = m.index + m[0].length
        }
        if (last < child.value.length) out.push({ type: 'text', value: child.value.slice(last) })
      } else {
        walk(child)
        out.push(child)
      }
    }
    node.children = out
  }
  return () => (tree: HastNode) => walk(tree)
}

type Rendered<T extends keyof JSX.IntrinsicElements> = ComponentProps<T> & { node?: unknown }

export function Segments({ segments, className }: { segments: Segment[]; className?: string }) {
  const nonce = useNonce()
  // read through a ref, so a refetch with equal segments does not remount every element
  const current = useRef(segments)
  current.current = segments
  const rehypePlugins = useMemo(() => [...Object.values(defaultRehypePlugins), rehypeBoxes(nonce)], [nonce])
  const components = useMemo(() => ({
    arbox: ({ 'data-index': index }: { 'data-index'?: string }) => {
      const segment = current.current[Number(index)]
      return segment?.type === 'box' ? <ValueBox box={segment} /> : null
    },
    a: ({ href, children, node: _node, ...props }: Rendered<'a'>) => (
      <a {...props} href={href} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2">{children}</a>
    ),
    // a code block as plain preformatted text: streamdown's own block keeps only its text, which would drop a box
    pre: ({ node: _node, ...props }: Rendered<'pre'>) => (
      <pre {...props} className="my-2 overflow-x-auto rounded-md border bg-muted p-3 font-mono text-xs [&_code]:bg-transparent [&_code]:p-0" />
    ),
    code: ({ node: _node, ...props }: Rendered<'code'>) => <code {...props} className="rounded bg-muted px-1 font-mono text-[0.9em]" />,
    // the semantic elements (streamdown draws emphasis as spans)
    strong: ({ node: _node, ...props }: Rendered<'strong'>) => <strong className="font-semibold" {...props} />,
    em: ({ node: _node, ...props }: Rendered<'em'>) => <em {...props} />,
  }), [])
  return (
    <Streamdown
      mode="static"
      parseIncompleteMarkdown={false}
      className={cn('text-sm leading-relaxed [&_p]:my-1', className)}
      rehypePlugins={rehypePlugins}
      components={components}
    >
      {segmentsMarkdown(segments, nonce)}
    </Streamdown>
  )
}
