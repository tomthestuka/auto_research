// Row D of module ui_attention: the design view's two levels. The dock holds the run level (the Request, then the
// Problems), never tabbed with a seat; a seat opens in the floating inspector over the canvas, with a hand-built
// form (Name, Definition, Parent, Human edge on the root only, Model, Summary, Brief, May spawn, Author tools,
// Agents, Depth; one help line each), and "More fields" keeping the schema's form for the other edits only (main's
// ruling 4). An untouched control writes nothing into the seat's edits.
import { screen, waitFor, within } from '@testing-library/react'
import { renderAt } from '@/test/render'
import { requestsTo } from '@/test/server'
import * as f from '@/test/fixtures'
import { viewport } from '@/test/viewport'
import type { SeatSpec, Topology } from '@/types/api'

const map = () => screen.findByRole('region', { name: 'Team map' })
const seatNode = async (name: string) => within(await map()).findByRole('button', { name: new RegExp(`^${name}\\b`) })
const seatForm = (name: string) => screen.findByRole('region', { name: `Seat ${name}` })
const checked = async (user: ReturnType<typeof renderAt>['user']) => {
  await user.click(screen.getByRole('button', { name: 'Check' }))
  await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
  return (requestsTo('POST', '/api/design/check')[0].body as { topology: Topology }).topology.seats
}
const seatOf = (seats: SeatSpec[], name: string) => seats.find((s) => s.name === name)!

describe('row D — the seat inspector and the request dock', () => {
  test('D1 a seat opens in a pane beside the map; the request stays in the dock, untabbed', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the panel is a pane beside the map and the dock, below it in the dock's place
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    expect(await screen.findByRole('region', { name: 'Seat analyst_lead' })).toBeInTheDocument()
    expect(within(await map()).queryByRole('region', { name: 'Seat analyst_lead' })).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Request' })).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: 'Question' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Request/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Request$/ })).not.toBeInTheDocument()
  })

  test('D1 Escape closes the seat', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    await seatForm('analyst_lead')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Seat analyst_lead' })).not.toBeInTheDocument())
  })

  test('D2 the form reads the seat: each field by its label, each with one line of help', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    const form = await seatForm('analyst_lead')
    const lead = f.defaultTopology.seats[2]
    const controls = [
      within(form).getByRole('textbox', { name: 'Name' }),
      within(form).getByRole('combobox', { name: 'Definition' }),
      within(form).getByRole('combobox', { name: 'Parent' }),
      within(form).getByRole('combobox', { name: 'Model' }),
      within(form).getByRole('textbox', { name: 'Summary' }),
      within(form).getByRole('textbox', { name: 'Brief' }),
      within(form).getByRole('textbox', { name: 'Author tools' }),
      within(form).getByRole('spinbutton', { name: 'Agents' }),
      within(form).getByRole('spinbutton', { name: 'Depth' }),
    ]
    for (const control of controls) expect(control).toHaveAccessibleDescription(/\w+/)
    expect(controls[0]).toHaveValue('analyst_lead')
    expect(controls[1]).toHaveTextContent('analyst')
    expect(controls[2]).toHaveTextContent('reviewer')
    expect(controls[3]).toHaveTextContent('analyst/claude_opus_5')
    expect(controls[4]).toHaveValue((lead.edits as Record<string, string>).summary)
    expect(controls[5]).toHaveValue(lead.brief)
    expect(controls[6]).toHaveValue('research_toolkit')
    const spawn = within(form).getByRole('group', { name: 'May spawn' })
    expect(within(spawn).getByRole('checkbox', { name: 'analyst' })).toBeChecked()
    expect(within(spawn).getByRole('checkbox', { name: 'librarian_io' })).not.toBeChecked()
    expect(within(form).queryByRole('switch', { name: 'Human edge' })).not.toBeInTheDocument()
  })

  test('D2 the root holds the human edge and has no parent', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('reviewer'))
    const form = await seatForm('reviewer')
    expect(within(form).getByRole('switch', { name: 'Human edge' })).toBeChecked()
    expect(within(form).queryByRole('combobox', { name: 'Parent' })).not.toBeInTheDocument()
  })

  // a guard: RJSF's form wrote no default either (`skipDefaults`); the hand-built form must keep it so
  test('D3 opening and closing a seat writes nothing into it', async () => {
    viewport(1440) // from xl the control is "Close seat"; below it, "Back to request" (row N1)
    const { user } = renderAt('/new')
    await user.click(await seatNode('librarian_io'))
    await user.click(within(await seatForm('librarian_io')).getByRole('button', { name: 'Close seat' }))
    await user.click(await seatNode('analyst_lead'))
    await seatForm('analyst_lead')
    expect(await checked(user)).toEqual(f.defaultTopology.seats)
  })

  test('D3 a model chosen is the seat\'s model edit', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    await user.click(within(await seatForm('analyst_lead')).getByRole('combobox', { name: 'Model' }))
    await user.click(await screen.findByRole('option', { name: 'analyst/gpt_5_6' }))
    expect(seatOf(await checked(user), 'analyst_lead').edits).toMatchObject({ model: 'analyst/gpt_5_6' })
  })

  test('D3 a spawn unticked writes the whole grant, the template\'s other parts kept', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('librarian_io'))
    const form = await seatForm('librarian_io')
    await user.click(within(within(form).getByRole('group', { name: 'May spawn' })).getByRole('checkbox', { name: 'reviewer' }))
    const grant = f.templates.librarian_io.grant as Record<string, unknown>
    expect(seatOf(await checked(user), 'librarian_io').edits).toEqual({
      model: 'librarian_io/claude_sonnet_5', grant: { ...grant, spawn: ['analyst', 'librarian_io'] },
    })
  })

  test('D3 author tools are read comma-separated into the seat\'s grant', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    const tools = within(await seatForm('analyst_lead')).getByRole('textbox', { name: 'Author tools' })
    await user.type(tools, ', other_kit')
    expect((seatOf(await checked(user), 'analyst_lead').edits as { grant: { author_tools: string[] } }).grant.author_tools)
      .toEqual(['research_toolkit', 'other_kit'])
  })

  test('D3 the human edge moves with the switch on the root only', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('reviewer'))
    await user.click(within(await seatForm('reviewer')).getByRole('switch', { name: 'Human edge' }))
    expect(seatOf(await checked(user), 'reviewer').human).toBe(false)
  })

  test('D4 "More fields" holds the other edits only, closed until asked', async () => {
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    const form = await seatForm('analyst_lead')
    const more = within(form).getByRole('button', { name: 'More fields' })
    expect(more).toHaveAttribute('aria-expanded', 'false')
    expect(within(form).queryByRole('textbox', { name: /^Prompt/ })).not.toBeInTheDocument()
    await user.click(more)
    expect(await within(form).findByRole('textbox', { name: /^Prompt/ })).toBeInTheDocument()
    expect(within(form).getAllByRole('combobox', { name: /^Model/ })).toHaveLength(1)
    // RJSF's shadcn select is no combobox named by its label, so the labels are counted too
    expect(within(form).getAllByText(/^Model\*?$/, { selector: 'label' })).toHaveLength(1)
    expect(within(form).getAllByRole('textbox', { name: /^Summary/ })).toHaveLength(1)
  })
})

describe('row D review (logs/dev/reviews/ui_attention_D.md finding 5)', () => {
  test('More fields on a seat holding a whole reach edit keeps it; a field written there joins the edits', async () => {
    const { user } = renderAt('/new')
    await seatNode('reviewer')
    await user.click(screen.getByRole('button', { name: /Load/ }))
    await user.click(await screen.findByRole('menuitem', { name: /from a past run/i }))
    await user.click(await screen.findByRole('menuitem', { name: new RegExp(f.runById('r-done').question!) }))
    await user.click(await seatNode('worker'))
    const form = await seatForm('worker')
    await user.click(within(form).getByRole('button', { name: 'More fields' }))
    const prompt = await within(form).findByRole('textbox', { name: /^Prompt/ })
    await user.type(within(form).getByRole('textbox', { name: 'Brief' }), '!')
    expect(seatOf(await checked(user), 'worker').edits).toEqual(f.pastTopology.seats[1].edits)
    await user.type(prompt, 'x')
    await user.click(screen.getByRole('button', { name: 'Check' }))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(2))
    const seats = (requestsTo('POST', '/api/design/check')[1].body as { topology: Topology }).topology.seats
    expect(seatOf(seats, 'worker').edits).toEqual({ ...f.pastTopology.seats[1].edits, prompt: 'x' })
  }, 15_000) // a long flow: a load, two checks, RJSF re-drawn per keystroke
})

describe('module ui_attention — added after the code (review ui_attention_D finding 1)', () => {
  test('an Escape typed in the dock\'s Question box is the box\'s: the open seat stays', async () => {
    viewport(1440) // main's ruling P1 option 1: from xl the panel is a pane beside the map and the dock, below it in the dock's place
    const { user } = renderAt('/new')
    await user.click(await seatNode('analyst_lead'))
    await seatForm('analyst_lead')
    await user.type(screen.getByRole('textbox', { name: 'Question' }), 'Is it broadened?{Escape}')
    expect(screen.getByRole('region', { name: 'Seat analyst_lead' })).toBeInTheDocument()
  })
})
