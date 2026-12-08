// Row P of module ui_attention: run commands in one place. A ⌘K / Ctrl+K command palette (shadcn's Command on
// cmdk) and the top bar's "Commands" button open it; "/" in the empty thread composer too. On a run: Ask status,
// Stop run or Resume run (behind their confirmations), Open report v<n>, each agent (its inspector), Steer
// <agent>…; everywhere: the theme, the sidebar, New run; on the new-run page: its seats, Check and Launch.
import { screen, waitFor, within } from '@testing-library/react'
import { xtest } from '@/test/xfail'
import { renderAt } from '@/test/render'
import { conversation, message, openRun } from '@/test/openRun'
import { useSidebarChoice } from '@/store/sidebar'
import { requestsTo } from '@/test/server'

const palette = () => screen.findByRole('dialog', { name: 'Commands' })
const location = () => screen.getByTestId('location').textContent
const option = async (name: string | RegExp) => within(await palette()).findByRole('option', { name })

describe('row P — the command palette', () => {
  xtest('P1 Ctrl+K and ⌘K open it; Escape closes it', async () => {
    const { user } = await openRun('/runs/r-live')
    await screen.findByRole('heading', { level: 1 })
    await user.keyboard('{Control>}k{/Control}')
    expect(within(await palette()).getByRole('combobox')).toHaveFocus()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Commands' })).not.toBeInTheDocument())
    await user.keyboard('{Meta>}k{/Meta}')
    expect(await palette()).toBeInTheDocument()
  })

  xtest('P1 the top bar\'s Commands button and "/" in the empty composer open it', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.click(await screen.findByRole('button', { name: /^Commands/ }))
    expect(await palette()).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Commands' })).not.toBeInTheDocument())
    await user.type(await message(), '/')
    expect(await palette()).toBeInTheDocument()
  })

  xtest('P2 a running run offers Ask status, Stop run and its reports, not Resume', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    expect(await option('Ask status')).toBeInTheDocument()
    expect(await option('Stop run')).toBeInTheDocument()
    expect(await option('Open report v1')).toBeInTheDocument()
    expect(within(await palette()).queryByRole('option', { name: 'Resume run' })).not.toBeInTheDocument()
  })

  xtest('P2 Ask status asks the run', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Ask status'))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/status')[0]?.body).toEqual({ question: '' }))
  })

  xtest('P2 Stop run asks first, behind the same confirmation as the top bar', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Stop run'))
    const confirm = await screen.findByRole('alertdialog', { name: 'Stop this run?' })
    expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(0)
    await user.click(within(confirm).getByRole('button', { name: 'Stop run' }))
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(1))
  })

  xtest('P2 a stopped run offers Resume run, behind its confirmation, and no Stop run', async () => {
    const { user } = await openRun('/runs/r-stopped')
    await user.keyboard('{Control>}k{/Control}')
    expect(within(await palette()).queryByRole('option', { name: 'Stop run' })).not.toBeInTheDocument()
    await user.click(await option('Resume run'))
    expect(await screen.findByRole('alertdialog', { name: 'Resume this run?' })).toBeInTheDocument()
  })

  xtest('P3 Open report v<n> opens its report.html in a new tab without an opener', async () => {
    const opened = vi.spyOn(window, 'open').mockImplementation(() => null)
    try {
      const { user } = await openRun('/runs/r-live')
      await user.keyboard('{Control>}k{/Control}')
      await user.click(await option('Open report v1'))
      expect(opened).toHaveBeenCalledWith(`${window.location.origin}/api/runs/r-live/reports/1/report.html`, '_blank', expect.stringContaining('noopener'))
    } finally {
      opened.mockRestore()
    }
  })

  xtest('P4 an agent opens its inspector; the overseer is one of them', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    expect(await option(/^overseer\b/)).toBeInTheDocument()
    await user.click(await option(/^a1\b/))
    await waitFor(() => expect(location()).toBe('/runs/r-live?unit=a1'))
    expect(await screen.findByRole('region', { name: 'Session a1' })).toBeInTheDocument()
  })

  xtest('P4 Steer <agent>… opens its inspector with the steer box focused; only steerable agents', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    expect(within(await palette()).queryByRole('option', { name: /^Steer a2/ })).not.toBeInTheDocument()
    await user.click(await option(/^Steer a1/))
    const panel = await screen.findByRole('region', { name: 'Session a1' })
    await waitFor(() => expect(within(panel).getByRole('textbox', { name: 'Steer a1' })).toHaveFocus())
  })

  xtest('P5 the theme and the sidebar from anywhere', async () => {
    window.localStorage.removeItem('auto_research.theme')
    const { user } = renderAt('/new')
    await screen.findByRole('textbox', { name: 'Question' })
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Dark theme'))
    await waitFor(() => expect(document.documentElement).toHaveClass('dark'))
    await user.keyboard('{Control>}k{/Control}')
    expect(await option(/^(Collapse|Expand) sidebar$/)).toBeInTheDocument()
    expect(await option('New run')).toBeInTheDocument()
    await user.click(await option('Light theme'))
    await waitFor(() => expect(document.documentElement).not.toHaveClass('dark'))
  })

  xtest('P6 the new-run page offers its seats, Check and Launch', async () => {
    const { user } = renderAt('/new')
    await screen.findByRole('textbox', { name: 'Question' })
    await user.keyboard('{Control>}k{/Control}')
    expect(await option('Check')).toBeInTheDocument()
    expect(await option('Launch')).toBeInTheDocument()
    await user.click(await option(/^analyst_lead\b/))
    expect(await screen.findByRole('region', { name: 'Seat analyst_lead' })).toBeInTheDocument()
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Check'))
    await waitFor(() => expect(requestsTo('POST', '/api/design/check')).toHaveLength(1))
  })
})

describe('row P — added after the code', () => {
  test('P7 a "/" command typed in the palette is its first item, selected, and runs through the dock\'s handler', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    await user.keyboard('/status why so slow')
    const first = within(await palette()).getAllByRole('option')[0]
    expect(first).toHaveAccessibleName(/^Run \/status why so slow/)
    expect(first).toHaveAttribute('aria-selected', 'true')
    expect(within(await palette()).queryByText('No command matches.')).not.toBeInTheDocument()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(requestsTo('POST', '/api/runs/r-live/status')[0]?.body).toEqual({ question: 'why so slow' }))
    expect(screen.queryByRole('dialog', { name: 'Commands' })).not.toBeInTheDocument()
  })

  test('P7 "Run <text>" stays first over an item the text also finds; /stop asks first', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    await user.keyboard('/stop')
    expect(await option('Stop run')).toBeInTheDocument()
    const first = within(await palette()).getAllByRole('option')[0]
    expect(first).toHaveAccessibleName(/^Run \/stop/)
    expect(first).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{Enter}')
    expect(await screen.findByRole('alertdialog', { name: 'Stop this run?' })).toBeInTheDocument()
    expect(requestsTo('POST', '/api/runs/r-live/stop')).toHaveLength(0)
  })

  test('P7 a palette command\'s hint shows under the dock\'s box; nothing sent', async () => {
    const { user } = await openRun('/runs/r-live')
    await user.keyboard('{Control>}k{/Control}')
    await user.keyboard('/steer zz hello{Enter}')
    expect(await within(await conversation()).findByRole('status')).toHaveTextContent(/No agent named zz/)
    expect(requestsTo('POST', '/api/runs/r-live/steer')).toHaveLength(0)
  })

  test('P8 a run not running runs no typed command from the palette', async () => {
    const { user } = await openRun('/runs/r-stopped')
    await user.keyboard('{Control>}k{/Control}')
    await user.keyboard('/status')
    expect(within(await palette()).queryByRole('option', { name: /^Run / })).not.toBeInTheDocument()
  })

  test('P9 the sidebar choice is kept in this browser and the item says what it will do next', async () => {
    useSidebarChoice.setState({ open: true })
    const { user } = renderAt('/new')
    await screen.findByRole('textbox', { name: 'Question' })
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Collapse sidebar'))
    expect(window.localStorage.getItem('auto_research.sidebar')).toBe('closed')
    await user.keyboard('{Control>}k{/Control}')
    await user.click(await option('Expand sidebar'))
    expect(window.localStorage.getItem('auto_research.sidebar')).toBe('open')
  })
})
