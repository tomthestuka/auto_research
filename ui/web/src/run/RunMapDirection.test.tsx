// Module ui_harness row H4 (tmp_plan_module_ui_harness.md; the user's request of 2026-12-16, main's ruling): the run's
// map lays out top to bottom, as the new-run map does: every agent sits below its parent, its edge leaving the
// parent's bottom and entering the child's top. Read from the positions React Flow gives the nodes (their
// `translate`) and the handles it draws. `test.fails` is Vitest's strict expected failure, removed with the row.
import { openRun, teamMap } from '@/test/openRun'
import * as f from '@/test/fixtures'

function placed(map: HTMLElement): Record<string, { x: number; y: number }> {
  const out: Record<string, { x: number; y: number }> = {}
  for (const node of Array.from(map.querySelectorAll<HTMLElement>('.react-flow__node'))) {
    const m = /translate\(\s*(-?[\d.]+)px,\s*(-?[\d.]+)px\)/.exec(node.style.transform)
    if (m && node.dataset.id) out[node.dataset.id] = { x: Number(m[1]), y: Number(m[2]) }
  }
  return out
}

describe('row H4 — the run map reads top to bottom', () => {
  test.fails('H4 every agent on the run map sits below its parent', async () => {
    await openRun('/runs/r-live')
    const map = await teamMap()
    const tree = f.units.filter((u) => (u.kind === 'unit' || u.kind === 'colead') && u.parent)
    await vi.waitFor(() => expect(Object.keys(placed(map))).toEqual(expect.arrayContaining(tree.map((u) => u.instance))))
    const at = placed(map)
    for (const u of tree) expect(at[u.instance].y, `${u.instance} below ${u.parent}`).toBeGreaterThan(at[u.parent as string].y)
  })

  test.fails('H4 an edge leaves a parent at its bottom and enters a child at its top', async () => {
    await openRun('/runs/r-live')
    const map = await teamMap()
    await vi.waitFor(() => expect(map.querySelector('.react-flow__node[data-id="analyst_lead"]')).not.toBeNull())
    const lead = map.querySelector<HTMLElement>('.react-flow__node[data-id="analyst_lead"]') as HTMLElement
    expect(lead.querySelector('.react-flow__handle-bottom.source')).not.toBeNull()
    expect(lead.querySelector('.react-flow__handle-top.target')).not.toBeNull()
    expect(lead.querySelector('.react-flow__handle-right, .react-flow__handle-left')).toBeNull()
  })
})
