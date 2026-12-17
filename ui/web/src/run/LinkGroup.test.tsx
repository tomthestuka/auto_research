// Module small_defects row 2 (user ruling 2026-12-17; step 7's map: ten links under analyst_lead made one unreadable
// row): a holder's coding links fold into one group node, "<n> coding links", its second line the links' states
// with counts, its spend their sum; folded by default; a click expands it into the per-link nodes (each with its
// co-lead) and a second click folds it back; a selection inside a folded group (the URL, the palette) expands it.
// `test.fails` is Vitest's strict xfail: each fails on today's code, and its marker comes off once the row lands.
import { screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import type { LinkUpdate, UnitUpdate } from '@/types/api'
import { openRun, teamMap, unitNode } from '@/test/openRun'
import { server } from '@/test/server'
import * as f from '@/test/fixtures'
import { treeOf } from './RunMap'

const link = (n: number, status: LinkUpdate['status'], cost: number): LinkUpdate => ({
  id: `analyst_lead/c${n}#spec${n}`, holder: 'analyst_lead', number: n, tool: `tool_${n}`, toolkit: 'research_toolkit',
  coder: 'deepseek-flash', runtime: null, colead: `analyst_lead_l${n}_colead`, status, cost_usd: cost,
  commit: status === 'committed' ? `sha${n}` : null, call: `c${n}`, brief_index: 0, last_seq: null, submissions: [],
} as LinkUpdate)
const LINKS = [link(1, 'committed', 1), link(2, 'committed', 2), link(3, 'closed', 0.5)]
const colead = (n: number): UnitUpdate => ({ ...f.unitById('analyst_lead_l1_colead'), instance: `analyst_lead_l${n}_colead`,
  link: `analyst_lead/c${n}#spec${n}` })
const GROUP = /^3 coding links/

describe('small_defects row 2 — a holder\'s coding links fold into one group node', () => {
  test.fails('treeOf: a holder with several links draws one group node under it, the links folded away', () => {
    const units = f.units.filter((u) => u.kind !== 'colead').concat([colead(1), colead(2), colead(3)])
    const { nodes, edges } = treeOf(units, true, null, LINKS)
    const group = nodes.find((n) => n.label.startsWith('3 coding links'))
    expect(group).toBeDefined()
    expect(group?.sublabel ?? group?.detail ?? '').toMatch(/2 committed, 1 closed/)
    expect(group?.costUsd).toBeCloseTo(3.5)
    expect(edges).toContainEqual({ from: 'analyst_lead', to: group?.id, kind: 'solid' })
    expect(nodes.some((n) => n.id.startsWith('link:'))).toBe(false)
    expect(nodes.some((n) => /_l\d_colead$/.test(n.id))).toBe(false)
  })

  test('treeOf: a holder with one link keeps it as its own node (guard: a group holds two or more)', () => {
    const { nodes } = treeOf(f.units, true, null, [LINKS[0]])
    expect(nodes.some((n) => n.id === `link:${LINKS[0].id}`)).toBe(true)
    expect(nodes.some((n) => /coding links/.test(n.label))).toBe(false)
  })

  test.fails('the map shows the folded group; a click expands it into the links with their co-leads, a second folds it back', async () => {
    server.use(http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: '', entries: [] })))
    const { user, conn } = await openRun('/runs/r-live')
    let seq = 300
    for (const n of [1, 2, 3]) conn.send('unit', seq++, colead(n))
    for (const l of LINKS) conn.send('link', seq++, l)
    const map = await teamMap()
    const group = await within(map).findByRole('button', { name: GROUP })
    expect(within(map).queryByRole('button', { name: /^link 1 · tool_1/ })).not.toBeInTheDocument()
    await user.click(group)
    expect(await within(map).findByRole('button', { name: /^link 1 · tool_1/ })).toBeInTheDocument()
    expect(within(map).getByRole('button', { name: /^link 3 · tool_3/ })).toBeInTheDocument()
    expect(await unitNode('analyst_lead_l3_colead')).toBeInTheDocument()
    await user.click(within(map).getByRole('button', { name: GROUP }))
    await waitFor(() => expect(within(map).queryByRole('button', { name: /^link 1 · tool_1/ })).not.toBeInTheDocument())
    expect(screen.queryByRole('region', { name: /^Link / })).not.toBeInTheDocument() // a group opens no panel
  })

  // guard: passes today (every link is drawn); it must keep passing once a group folds its links away
  test('a link selected inside a folded group (the URL) expands it and its panel opens', async () => {
    server.use(http.get('*/api/runs/r-live/links/:link/activity', () => HttpResponse.json({ link: '', entries: [] })))
    const { conn } = await openRun('/runs/r-live?link=' + encodeURIComponent(LINKS[1].id))
    let seq = 300
    for (const l of LINKS) conn.send('link', seq++, l)
    const map = await teamMap()
    expect(await within(map).findByRole('button', { name: /^link 2 · tool_2/ })).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'Link 2 tool_2' })).toBeInTheDocument()
  })
})
