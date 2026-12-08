// Whether the runs sidebar is open (module ui_attention, rows C and P): the person's choice, kept in this browser
// under SIDEBAR_KEY ("open" | "closed"); `open` is null while nothing is chosen, and the shell then follows the
// breakpoint (`sidebarOpen`: open from WIDE, 1280px, main's ruling 5). The sidebar's own button and the palette's
// "Collapse sidebar" / "Expand sidebar" write it; the sidebar (row C) draws from it.
import { create } from 'zustand'

/** The localStorage key of the choice. */
export const SIDEBAR_KEY = 'auto_research.sidebar'
/** The width from which the sidebar is open when no choice was made (Tailwind's `xl`). */
export const WIDE = '(min-width: 1280px)'

/** The kept choice: true (open), false (closed) or null (none, or storage unreadable). */
export function readSidebarChoice(): boolean | null {
  try {
    const value = window.localStorage.getItem(SIDEBAR_KEY)
    return value === 'open' ? true : value === 'closed' ? false : null
  } catch {
    return null
  }
}

export interface SidebarChoice {
  /** The choice made in this browser; null: none yet. */
  open: boolean | null
  setOpen(open: boolean): void
  /** Folded for an open floating panel (module ui_attention: the map gets the room beside the panel); never kept,
   *  and the person's own open or close ends it. */
  folded: boolean
  setFolded(folded: boolean): void
}

export const useSidebarChoice = create<SidebarChoice>((set) => ({
  open: readSidebarChoice(),
  setOpen: (open) => {
    try {
      window.localStorage.setItem(SIDEBAR_KEY, open ? 'open' : 'closed')
    } catch {
      // a browser without storage keeps the choice for this page only
    }
    set({ open, folded: false })
  },
  folded: false,
  setFolded: (folded) => set({ folded }),
}))

/** Whether the sidebar is open: folded for a panel, else the choice, else the window's width. */
export function sidebarOpen(choice: boolean | null, folded = false): boolean {
  return !folded && (choice ?? (window.matchMedia?.(WIDE).matches ?? true))
}
