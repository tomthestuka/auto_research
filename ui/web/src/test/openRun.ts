// The run page opened through the app with the server's snapshot sent on its stream (row R's scaffold, shared by
// the run-view tests of module ui_attention): the run's state, every fixture unit and conversation entry.
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from './render'
import { openConnections } from './stream'
import * as f from './fixtures'

export async function openRun(path: string, options: { before?: string[] } = {}) {
  const runId = path.split('/')[2].split('?')[0]
  const view = renderAt(path, options)
  await waitFor(() => expect(openConnections(runId)).toHaveLength(1))
  const conn = openConnections(runId)[0]
  let seq = 0
  conn.send('run', ++seq, f.runUpdate(runId))
  for (const u of f.units) conn.send('unit', ++seq, u)
  for (const c of f.conversation) conn.send('conversation', c.seq + 100, c)
  return { ...view, conn }
}

export const teamMap = () => screen.findByRole('region', { name: 'Team map' })
export const unitNode = async (name: string) =>
  within(await teamMap()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
export const conversation = () => screen.findByRole('region', { name: 'Conversation' })
/** The one composer of the run's thread, wherever it sits (the Needs-you card or the dock's foot). */
export const message = () => screen.findByRole('textbox', { name: 'Message' })
