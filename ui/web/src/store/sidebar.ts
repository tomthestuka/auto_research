// Whether the runs sidebar is open (module ui_attention, rows C and P): the person's choice, kept in this browser
// under SIDEBAR_KEY ("open" | "closed"); `open` is null while nothing is chosen, and the shell then follows the
// breakpoint (open from 1280px, main's ruling 5). The sidebar's own button and the palette's "Collapse sidebar" /
// "Expand sidebar" write it.
import { create } from 'zustand'

/** The localStorage key of the choice. */
export const SIDEBAR_KEY = 'auto_research.sidebar'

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
  open: boolean | null
  setOpen(open: boolean): void
}

export const useSidebarChoice = create<SidebarChoice>((set) => ({
  open: readSidebarChoice(),
  setOpen: (open) => {
    try {
      window.localStorage.setItem(SIDEBAR_KEY, open ? 'open' : 'closed')
    } catch {
      // a browser without storage keeps the choice for this page only
    }
    set({ open })
  },
}))
