// The run's typed commands (module ui_attention, rows A and P; call C-1): one handler for the thread's composer
// and the palette's "Run /…" item. `/status [question]` asks the run, `/stop` opens the page's stop confirmation,
// `/steer <agent> <text>` opens that agent's inspector with the words in its steer box, unsent (main's ruling 3);
// any other text, one starting with "/" included, is no command: the composer tells it to the team, unchanged
// (main's ruling, 2026-12-08: only the commands' own names are commands; module announce, the user's ruling
// 2026-12-17: the dock's words are announced).
import type { UnitUpdate } from '@/types/api'

/** The commands, named in every hint. */
export const COMMAND_WORDS = 'The commands are /status [question], /steer <agent> <text> and /stop; ⌘K lists every command.'

/** What a command does on the page that runs it. */
export interface CommandActions {
  /** The run's units by instance: a `/steer` must name one. */
  units: Record<string, UnitUpdate>
  /** Asks the run's status, with the question typed after it ('' when none). */
  status(question: string): void
  /** Opens the page's stop confirmation. */
  stop(): void
  /** Opens `agent`'s inspector with `words` placed in its steer box, unsent. */
  steer(agent: string, words: string): void
  /** Shows `text` under the composer. */
  hint(text: string): void
}

/** The commands' names: only these are commands. */
export const COMMAND_NAMES = ['status', 'stop', 'steer'] as const

/** The command `text` names (`/status`, `/stop` or `/steer`, then a space or the end), else null. */
export function commandOf(text: string): (typeof COMMAND_NAMES)[number] | null {
  const word = /^\/([A-Za-z]+)(?=\s|$)/.exec(text.trim())?.[1]
  return COMMAND_NAMES.find((name) => name === word) ?? null
}

/** Runs `text` when it is a command, through `actions`; false (and nothing done) when it is not one. */
export function runCommand(text: string, actions: CommandActions): boolean {
  const t = text.trim()
  const word = commandOf(t)
  if (word === null) return false
  if (word === 'status') {
    actions.status(t.slice('/status'.length).trim())
  } else if (word === 'stop') {
    if (t !== '/stop') actions.hint('Usage: /stop (it asks first).')
    else actions.stop()
  } else {
    const m = /^\/steer\s+(\S+)(?:\s+([\s\S]*\S))?$/.exec(t)
    if (!m) {
      actions.hint('Usage: /steer <agent> <text>. Press ⌘K to pick an agent.')
    } else {
      const [, agent, words = ''] = m
      if (!Object.hasOwn(actions.units, agent)) actions.hint(`No agent named ${agent} in this run. Press ⌘K to pick one.`)
      else actions.steer(agent, words)
    }
  }
  return true
}
