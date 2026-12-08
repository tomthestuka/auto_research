// Whether the command palette is open, and the text in its box (module ui_attention, rows A and P): the top bar's
// button, ⌘K / Ctrl+K and "/" in the empty thread composer open it, the last with "/" already typed (call C-1);
// the palette (common/CommandPalette.tsx) reads and edits it.
import { create } from 'zustand'

export interface PaletteState {
  open: boolean
  /** The words in the palette's box. */
  text: string
  /** Opens (with `text` in the box, '' by default) or closes it; the box is emptied either way. */
  setOpen(open: boolean, text?: string): void
  setText(text: string): void
}

export const usePalette = create<PaletteState>((set) => ({
  open: false,
  text: '',
  setOpen: (open, text = '') => set({ open, text: open ? text : '' }),
  setText: (text) => set({ text }),
}))
