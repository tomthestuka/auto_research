// Row F: the shared map (F5). Accessible name of a node: "<label>[, <status words>][, <n> problem(s)]";
// a ghost node (the target of a dashed edge) is role="note" named "<from label> may spawn <label>".
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AgentMap } from './AgentMap'
import type { MapEdge, MapNode } from './types'

const nodes: MapNode[] = [
  { id: 'analyst_lead', label: 'analyst_lead', sublabel: 'analyst · analyst/m', status: 'working', costUsd: 0.5 },
  { id: 'a2', label: 'a2', sublabel: 'analyst', status: 'stopped', stoppedBy: 'analyst_lead', costUsd: 0 },
  { id: 'a3', label: 'a3', status: 'not_started', problems: 2 },
  { id: 'analyst_lead:spawn:reviewer', label: 'reviewer', ghost: true },
]
const edges: MapEdge[] = [
  { from: 'analyst_lead', to: 'a2', kind: 'solid' },
  { from: 'analyst_lead', to: 'a3', kind: 'solid' },
  { from: 'analyst_lead', to: 'analyst_lead:spawn:reviewer', kind: 'dashed' },
]

describe('row F — AgentMap', () => {
  test('F5 a node shows its name, status, cost and who stopped it', () => {
    render(<div style={{ width: 800, height: 600 }}><AgentMap label="Team map" nodes={nodes} edges={edges} onSelect={() => {}} /></div>)
    expect(screen.getByRole('region', { name: 'Team map' })).toBeInTheDocument()
    const lead = screen.getByRole('button', { name: 'analyst_lead, working' })
    expect(lead).toHaveAttribute('data-status', 'working')
    expect(lead).toHaveTextContent('$0.50')
    // a run's card is compact (module ui_attention row C): definition and model in its tooltip, not on the card
    expect(lead).not.toHaveTextContent('analyst/m')
    expect(screen.getByRole('button', { name: 'a2, stopped' })).toHaveTextContent('stopped by analyst_lead')
    expect(screen.getByRole('button', { name: 'a3, not started, 2 problems' })).toBeInTheDocument()
    expect(screen.getByRole('note', { name: 'analyst_lead may spawn reviewer' })).toBeInTheDocument()
  })

  test('F5 click and Enter select a node; the selected one is pressed', async () => {
    const onSelect = vi.fn()
    const user = userEvent.setup()
    const { rerender } = render(<AgentMap label="Team map" nodes={nodes} edges={edges} onSelect={onSelect} />)
    await user.click(screen.getByRole('button', { name: /^a2\b/ }))
    expect(onSelect).toHaveBeenLastCalledWith('a2')
    screen.getByRole('button', { name: /^a3\b/ }).focus()
    await user.keyboard('{Enter}')
    expect(onSelect).toHaveBeenLastCalledWith('a3')
    rerender(<AgentMap label="Team map" nodes={nodes} edges={edges} onSelect={onSelect} selected="a2" />)
    expect(screen.getByRole('button', { name: /^a2\b/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /^a3\b/ })).toHaveAttribute('aria-pressed', 'false')
  })
})
