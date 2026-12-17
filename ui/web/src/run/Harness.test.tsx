// Module ui_harness row H3 (tmp_plan_module_ui_harness.md; the user's request of 2026-12-17, main's rulings 2 and 3):
// the agent harness is shown with the model string, labelled by that string's place, never as a row of its own: an
// agent's Details "Model" row reads `provider · model id · harness`; the map's hover adds it after the member; a coding
// link names its coder's harness after the coder in its header, its Coder row and its map hover. An old run that
// recorded no harness shows the model string alone.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import type { LinkUpdate, UnitUpdate } from '@/types/api'
import { openRun } from '@/test/openRun'
import { server } from '@/test/server'
import * as f from '@/test/fixtures'
import { treeOf, linkNodeId } from './RunMap'

const panel = (instance: string) => screen.findByRole('region', { name: `Session ${instance}` })

/** The value of the fact `label` in a list of facts (`<dt>label</dt><dd>value</dd>`), or null when it has none. */
function fact(scope: HTMLElement, label: string): string | null {
  const term = Array.from(scope.querySelectorAll('dt')).find((dt) => dt.textContent?.trim() === label)
  return term?.nextElementSibling?.textContent?.trim() ?? null
}

async function details(unit: object) {
  const { user, conn } = await openRun('/runs/r-live?unit=a1')
  conn.send('unit', 200, unit)
  const p = await panel('a1')
  await user.click(within(p).getByRole('tab', { name: 'Details' }))
  return { conn, details: within(p).getByRole('tabpanel') }
}

const recorded = { ...f.unitById('a1'), provider: 'anthropic', model_id: 'claude-opus-5', runtime: 'claude-agent-sdk' }

describe('row H3 — the harness beside the model string', () => {
  test('H3 Details: the Model row reads provider · model id · harness, and no row is named Runtime', async () => {
    const { details: d } = await details(recorded)
    await waitFor(() => expect(fact(d, 'Model')).toBe('anthropic · claude-opus-5 · claude-agent-sdk'))
    expect(fact(d, 'Runtime')).toBeNull()
    expect(fact(d, 'Member')).toBe('analyst/m')
  })

  test('H3 Details of an old run: the model string alone, no filler for the harness', async () => {
    const { details: d } = await details({ ...recorded, runtime: null })
    await waitFor(() => expect(fact(d, 'Model')).toBe('anthropic · claude-opus-5'))
    expect(d).not.toHaveTextContent(/not recorded/)
    expect(fact(d, 'Runtime')).toBeNull()
  })

  test('H3 Details before the first turn: the harness its spawn named follows "not recorded" for the model', async () => {
    const { details: d } = await details({ ...recorded, provider: null, model_id: null })
    await waitFor(() => expect(fact(d, 'Model')).toBe('not recorded · claude-agent-sdk'))
  })

  test('H3 the map\'s hover of an agent adds its harness after its member, the same way', () => {
    const unit = (runtime: string | null): UnitUpdate => ({
      instance: 'a1', parent: null, kind: 'unit', definition: 'analyst', model: 'analyst/m', runtime,
      status: 'working', cost_usd: 0, can_steer: true,
    })
    expect(treeOf([unit('claude-agent-sdk')]).nodes[0].sublabel).toBe('analyst · analyst/m · claude-agent-sdk')
    expect(treeOf([unit(null)]).nodes[0].sublabel).toBe('analyst · analyst/m')
  })

  test('H3 a starting seat records no model: its hover still carries the harness (review ui_harness F2)', () => {
    const seat = (runtime: string | null): UnitUpdate => ({
      instance: 'reviewer', parent: null, kind: 'unit', definition: 'reviewer', model: null, runtime,
      status: 'working', cost_usd: 0, can_steer: true,
    })
    expect(treeOf([seat('claude-agent-sdk')]).nodes[0].sublabel).toBe('reviewer · claude-agent-sdk')
    expect(treeOf([seat(null)]).nodes[0].sublabel).toBe('reviewer')
  })

  const LINK_ID = 'analyst_lead/c1#spec1'
  const LINK = {
    id: LINK_ID, holder: 'analyst_lead', number: 1, tool: 'band_totals', toolkit: 'research_toolkit',
    coder: 'deepseek-flash', runtime: 'openai-codex', colead: 'analyst_lead_l1_colead', status: 'coding',
    cost_usd: 0.25, commit: null, call: 'c1', brief_index: 1, last_seq: 51, submissions: [],
  }

  test('H3 a link\'s map hover names its coder\'s harness after the coder', () => {
    const { nodes } = treeOf([], true, null, [LINK as unknown as LinkUpdate])
    expect(nodes.find((n) => n.id === linkNodeId(LINK_ID))?.sublabel).toBe('deepseek-flash · openai-codex · research_toolkit')
    const { nodes: old } = treeOf([], true, null, [{ ...LINK, runtime: null } as unknown as LinkUpdate])
    expect(old.find((n) => n.id === linkNodeId(LINK_ID))?.sublabel).toBe('deepseek-flash · research_toolkit')
  })

  test('H3 a link with no coder shows no harness in its hover or its panel (review ui_harness F6)', async () => {
    const bare = { ...LINK, coder: null } as unknown as LinkUpdate
    const { nodes } = treeOf([], true, null, [bare])
    expect(nodes.find((n) => n.id === linkNodeId(LINK_ID))?.sublabel).toBe('research_toolkit')
    server.use(http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: LINK_ID, entries: [] })))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, bare)
    const p = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(within(p).getByTitle('Coder and toolkit')).toHaveTextContent(/^research_toolkit$/)
    await waitFor(() => expect(fact(p, 'Toolkit')).toBe('research_toolkit'))
    expect(fact(p, 'Coder')).toBeNull()
  })

  test('H3 a link\'s panel names its coder\'s harness in its header and its Coder row', async () => {
    server.use(http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: LINK_ID, entries: [] })))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINK_ID))
    conn.send('link', 300, LINK)
    const p = await screen.findByRole('region', { name: 'Link 1 band_totals' })
    expect(within(p).getByTitle('Coder and toolkit')).toHaveTextContent(/^deepseek-flash · openai-codex · research_toolkit$/)
    await waitFor(() => expect(fact(p, 'Coder')).toBe('deepseek-flash · openai-codex'))
  })
})
