// Words waiting for a unit's steer box (module ui_attention, row A): a `/steer <agent> <text>` typed in the thread
// places its text here and opens that agent's inspector; the agent's steer box takes it, unsent (main's ruling 3).
import { create } from 'zustand'

export interface SteerDraftState {
  /** Drafts by instance, until that instance's steer box takes them. */
  drafts: Record<string, string>
  put(instance: string, text: string): void
  /** The instance's draft, removed; '' when none. */
  take(instance: string): string
}

export const useSteerDraft = create<SteerDraftState>((set, get) => ({
  drafts: {},
  put: (instance, text) => set((state) => ({ drafts: { ...state.drafts, [instance]: text } })),
  take: (instance) => {
    const text = get().drafts[instance]
    if (text === undefined) return ''
    set((state) => {
      const drafts = { ...state.drafts }
      delete drafts[instance]
      return { drafts }
    })
    return text
  },
}))
