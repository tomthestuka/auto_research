// The person's choice of an open or collapsed sidebar (module ui_attention, rows P and C): kept in this browser
// under SIDEBAR_KEY ("open" | "closed"); null until a choice is made, when the window's width decides
// (`sidebarOpen`: open from WIDE, 1280px, main's ruling 5). The palette's "Collapse sidebar" / "Expand sidebar"
// writes it; the sidebar (row C) draws from it.
import { create } from 'zustand'

export const SIDEBAR_KEY = 'auto_research.sidebar'
/** The width from which the sidebar is open when no choice was made (Tailwind's `xl`). */
export const WIDE = '(min-width: 1280px)'

function stored(): boolean | null {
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
}

export const useSidebarChoice = create<SidebarChoice>((set) => ({
  open: stored(),
  setOpen: (open) => {
    try {
      window.localStorage.setItem(SIDEBAR_KEY, open ? 'open' : 'closed')
    } catch {
      // a browser without storage keeps the choice for this page only
    }
    set({ open })
  },
}))

/** Whether the sidebar is open: the choice, else the window's width. */
export function sidebarOpen(choice: boolean | null): boolean {
  return choice ?? (window.matchMedia?.(WIDE).matches ?? true)
}
