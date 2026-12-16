// The question this browser launched, by run id (row L3 of ui_launch_nav): the run page titles a launching run
// with it until the run's own summary carries its question.
import { create } from 'zustand'

export interface LaunchedStore {
  questions: Record<string, string>
  put(runId: string, question: string): void
}

export const useLaunched = create<LaunchedStore>((set) => ({
  questions: {},
  put: (runId, question) => set((state) => ({ questions: { ...state.questions, [runId]: question } })),
}))

export function resetLaunchedStore(): void {
  useLaunched.setState({ questions: {} })
}
