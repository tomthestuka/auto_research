// The frame of the panel of the selected agent or seat (module ui_attention row A; since module ui_launch_nav row P1 a
// pane drawn as a card, placed by `PanelSplit`: beside the map from xl, in the dock's place below it, never over the
// map). A region named `label`, a header holding `title` and the control that closes it (below xl, the way back to
// what it covers, row N1); Escape closes it unless something inside or above it (a menu, a dialog, a popover: Radix
// marks the Escape it used with preventDefault) took the key first; in a text field of the panel holding words,
// Escape leaves the field (blurs it) and a second one closes; in a field outside the panel holding words (the dock's
// Question or Message box) it is that field's, never the panel's (review ui_attention_D finding 1); from an empty
// field it closes the panel. Focus returns to the element that opened it (row N4). One at a time: the caller renders one.
import { ArrowLeft, X } from 'lucide-react'
import { useEffect, useRef, useSyncExternalStore, type ReactNode } from 'react'
import { WIDE, useSidebarChoice } from '@/store/sidebar'

function subscribeWide(onChange: () => void): () => void {
  const query = window.matchMedia?.(WIDE)
  query?.addEventListener?.('change', onChange)
  return () => query?.removeEventListener?.('change', onChange)
}

/** Whether the window is `xl` wide (1280px) or more; follows a resize. */
export function useWide(): boolean {
  return useSyncExternalStore(subscribeWide, () => window.matchMedia?.(WIDE).matches ?? true)
}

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
  /** The close button's accessible name from `xl`, e.g. "Close session"; it reads "Close" beside its ×. */
  closeLabel: string
  /** What the panel covers below `xl` (the dock): the control there reads "← <backTo>" and is named "Back to
   *  <backTo lower-cased>", e.g. "Conversation" (module ui_launch_nav row N1). Absent: the close button at every width. */
  backTo?: string
  /** What waits for the person behind the panel; shown beside the back control and in its name when above 0. */
  waiting?: number
  onClose(): void
  children: ReactNode
}

export function FloatingPanel({ label, title, closeLabel, backTo, waiting = 0, onClose, children }: FloatingPanelProps) {
  // below xl the panel covers the dock: its control is the way back to what it covers
  const wide = useWide()
  const back = wide ? undefined : backTo
  const close = useRef(onClose)
  close.current = onClose
  const panel = useRef<HTMLElement>(null)
  // focus (module ui_launch_nav row N4): the element focused when the panel mounted (the node that opened it) takes the
  // focus back when the panel unmounts with focus lost to the body (its own close button unmounted under it)
  useEffect(() => {
    const opener = document.activeElement
    return () => {
      const lost = document.activeElement === null || document.activeElement === document.body
      if (lost && opener instanceof HTMLElement && opener !== document.body && opener.isConnected) opener.focus()
    }
  }, [])
  // the map takes the sidebar's room while a panel is open (main's finding, 2026-12-08); the person may open it again
  useEffect(() => {
    useSidebarChoice.getState().setFolded(true)
    return () => useSidebarChoice.getState().setFolded(false)
  }, [])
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
    <section
      ref={panel}
      aria-label={label}
      className="flex h-full min-h-0 w-full flex-col overflow-hidden rounded-xl border bg-background text-foreground shadow-lg"
    >
      <div className="flex h-9 shrink-0 items-center gap-1.5 border-b bg-muted/40 pr-1 pl-3 text-[12px] font-medium text-muted-foreground">
        {back !== undefined && (
          <button
            type="button"
            onClick={onClose}
            aria-label={`Back to ${back.toLowerCase()}${waiting > 0 ? `, ${waiting} needs you` : ''}`}
            title={`Back to ${back.toLowerCase()} (Esc)`}
            className="-ml-1.5 flex h-7 shrink-0 items-center gap-1 rounded-md px-1.5 text-[12px] font-medium text-foreground outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            <ArrowLeft aria-hidden="true" className="size-3.5" />
            {back}
            {waiting > 0 && (
              <span aria-hidden="true" className="grid h-4 min-w-4 place-items-center rounded-full bg-status-waiting-bg px-1 text-[10px] font-semibold text-status-waiting-fg">{waiting}</span>
            )}
          </button>
        )}
        <span className="flex min-w-0 flex-1 items-center gap-1.5 truncate">{title}</span>
        {back === undefined && (
          <button
            type="button"
            onClick={onClose}
            aria-label={closeLabel}
            title={`${closeLabel} (Esc)`}
            className="flex h-7 shrink-0 items-center gap-1 rounded-md px-1.5 text-[12px] text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/50"
          >
            Close
            <X aria-hidden="true" className="size-3.5" />
          </button>
        )}
      </div>
      <div className="min-h-0 flex-1">{children}</div>
    </section>
  )
}
