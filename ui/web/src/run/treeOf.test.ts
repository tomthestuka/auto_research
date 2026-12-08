// Row E3 review (ui_e2e): the run map's presentational fields: the "you" chip only on the top unit of an attended
// run; a co-lead drawn with its own icon.
import { expect, test } from 'vitest'
import type { UnitUpdate } from '@/types/api'
import { treeOf } from './RunMap'

const unit = (instance: string, parent: string | null, kind: UnitUpdate['kind'] = 'unit'): UnitUpdate => ({
  instance, parent, kind, definition: kind === 'colead' ? 'colead' : 'analyst', status: 'working', cost_usd: 0, can_steer: true,
})
const units = [unit('reviewer', null), unit('lead', 'reviewer'), unit('lead_l1_colead', 'lead', 'colead'), unit('overseer', null, 'overseer')]

test('the top unit of an attended run is the root; no other unit is', () => {
  const { nodes } = treeOf(units, true)
  expect(nodes.filter((n) => n.root).map((n) => n.id)).toEqual(['reviewer'])
})

test('an unattended run marks no root', () => {
  expect(treeOf(units, false).nodes.some((n) => n.root)).toBe(false)
})

test('a co-lead is drawn as a co-lead and the overseer stays off the tree', () => {
  const { nodes } = treeOf(units, true)
  expect(nodes.find((n) => n.id === 'lead_l1_colead')?.definition).toBe('colead')
  expect(nodes.map((n) => n.id)).not.toContain('overseer')
})
