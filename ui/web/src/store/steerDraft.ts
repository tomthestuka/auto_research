// Words waiting for a unit's steer box (module ui_attention, row A): a `/steer <agent> <text>` typed in the thread
// places its text here and opens that agent's inspector; the agent's steer box takes it, unsent (main's ruling 3).
import { create } from 'zustand'

/** A draft's key: the run and the unit, since a unit's name is unique only within its run (review
 *  ui_attention.md finding 1: a draft keyed by name alone reached another run's unit of the same name). */
export function draftKey(runId: string, instance: string): string {
  return `${runId}/${instance}`
}

export interface SteerDraftState {
  /** Drafts by `draftKey(run, instance)`, until that unit's steer box takes them. */
  drafts: Record<string, string>
  put(key: string, text: string): void
  /** The key's draft, removed; '' when none. */
  take(key: string): string
}

export const useSteerDraft = create<SteerDraftState>((set, get) => ({
  drafts: {},
  put: (key, text) => set((state) => ({ drafts: { ...state.drafts, [key]: text } })),
  take: (key) => {
    const text = get().drafts[key]
    if (text === undefined) return ''
    set((state) => {
      const drafts = { ...state.drafts }
      delete drafts[key]
      return { drafts }
    })
    return text
  },
}))
