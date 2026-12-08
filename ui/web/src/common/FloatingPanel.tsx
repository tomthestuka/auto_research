// A panel floating over the map's right part (module ui_attention, row A; the Figma / tldraw inspector pattern):
// React Flow's own `Panel`, so it must be rendered inside `AgentMap`'s `children`. A region named `label`, a header
// holding `title` and a close button named `closeLabel`; Escape closes it unless something inside or above it (a
// menu, a dialog, a popover: Radix marks the Escape it used with preventDefault) took the key first; in a text
// field of the panel holding words, Escape leaves the field (blurs it) and a second one closes; in a field outside the
// panel holding words (the dock's Question or Message box) it is that field's, never the panel's (review
// ui_attention_D finding 1); from an empty field it closes the panel. One at a time: the caller renders one.
import { Panel } from '@xyflow/react'
import { X } from 'lucide-react'
import { useEffect, useRef, type ReactNode } from 'react'

/** The room a map leaves on its right for an open panel (its width at xl, 400px, and its 12px margin twice), so the
 *  fit keeps the graph clear of it (call C-2): `AgentMap`'s `rightInset`. */
export const PANEL_INSET = 424

/** A field a person types in: its Escape is its own. */
function typing(target: EventTarget | null): target is HTMLElement {
  return target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement
    || (target instanceof HTMLElement && target.isContentEditable)
}

export interface FloatingPanelProps {
  /** The region's accessible name, e.g. "Session a1". */
  label: string
  /** What the header shows beside the close button. */
  title?: ReactNode
  /** The close button's accessible name, e.g. "Close session". */
  closeLabel: string
  onClose(): void
  children: ReactNode
}

export function FloatingPanel({ label, title, closeLabel, onClose, children }: FloatingPanelProps) {
  const close = useRef(onClose)
  close.current = onClose
  const panel = useRef<HTMLElement>(null)
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      // bubbling, so a Radix layer (capture phase on the document) has had its turn and marked what it used
      if (event.key !== 'Escape' || event.defaultPrevented) return
      const target = event.target
      if (typing(target)) {
        const words = !(target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) || target.value !== ''
        if (words && panel.current?.contains(target)) return void target.blur()
        if (words) return // a field outside the panel holding words: its Escape is its own
      }
      close.current()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  return (
    <Panel
      position="top-right"
      // nowheel / nopan / nodrag: a scroll or a drag inside the panel stays in it, the map does not move; its foot
      // stays clear of the zoom controls (bottom right). Inline: React Flow's panel CSS is unlayered.
      className="nowheel nopan nodrag flex w-[380px] max-w-[calc(100%-1.5rem)] xl:w-[400px]"
      style={{ margin: 12, bottom: '5.5rem' }}
    >
      <section
        ref={panel}
        aria-label={label}
        className="flex min-h-0 w-full flex-col overflow-hidden rounded-xl border bg-background text-foreground shadow-lg"
      >
        <div className="flex h-9 shrink-0 items-center gap-1.5 border-b bg-muted/40 pr-1 pl-3 text-[12px] font-medium text-muted-foreground">
          <span className="flex min-w-0 flex-1 items-center gap-1.5 truncate">{title}</span>
          <button
            type="button"
            onClick={onClose}
            aria-label={closeLabel}
            title={`${closeLabel} (Esc)`}
            className="grid size-7 place-items-center rounded-md text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            <X aria-hidden="true" className="size-3.5" />
          </button>
        </div>
        <div className="min-h-0 flex-1">{children}</div>
      </section>
    </Panel>
  )
}
