// Whether the command palette is open (module ui_attention, rows A and P): the top bar's button, ⌘K / Ctrl+K and
// "/" in the empty thread composer open it; the palette (common/CommandPalette.tsx) reads it.
import { create } from 'zustand'

export interface PaletteState {
  open: boolean
  setOpen(open: boolean): void
}

export const usePalette = create<PaletteState>((set) => ({
  open: false,
  setOpen: (open) => set({ open }),
}))
