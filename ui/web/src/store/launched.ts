// The question this browser launched, by run id (row L3 of ui_launch_nav): the run page titles a launching run
// with it until the run's own summary carries its question. Kept in the tab's session storage, so a reload of the
// page during the launch keeps it; dropped (`drop`) once the summary has the question.
import { create } from 'zustand'

const PREFIX = 'auto_research.launched.'

function read(runId: string): string | null {
  try {
    return window.sessionStorage.getItem(PREFIX + runId)
  } catch {
    return null
  }
}

function write(runId: string, question: string | null): void {
  try {
    if (question === null) window.sessionStorage.removeItem(PREFIX + runId)
    else window.sessionStorage.setItem(PREFIX + runId, question)
  } catch {
    // storage refused (private mode, quota): the memory copy still serves this page
  }
}

export interface LaunchedStore {
  questions: Record<string, string>
  put(runId: string, question: string): void
  drop(runId: string): void
}

export const useLaunched = create<LaunchedStore>((set) => ({
  questions: {},
  put: (runId, question) => {
    write(runId, question)
    set((state) => ({ questions: { ...state.questions, [runId]: question } }))
  },
  drop: (runId) => {
    write(runId, null)
    set((state) => {
      const { [runId]: _gone, ...rest } = state.questions
      return { questions: rest }
    })
  },
}))

/** The question launched here for `runId`: this page's memory, else the tab's session storage; null when none. */
export function useLaunchedQuestion(runId: string): string | null {
  return useLaunched((s) => s.questions[runId] ?? read(runId))
}

/** Forgets every launched question: the memory and the tab's session storage (tests; a reload forgets only the memory). */
export function resetLaunchedStore(): void {
  try {
    for (const key of Object.keys(window.sessionStorage)) if (key.startsWith(PREFIX)) window.sessionStorage.removeItem(key)
  } catch {
    // no storage to clear
  }
  useLaunched.setState({ questions: {} })
}
