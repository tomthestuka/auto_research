// Row F, added after the code: the confirm button calls only onConfirm; Cancel only onCancel.
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ConfirmPopover } from './ConfirmPopover'

test('confirm and cancel each call only their own callback', async () => {
  const user = userEvent.setup()
  const onConfirm = vi.fn()
  const onCancel = vi.fn()
  const { rerender } = render(<ConfirmPopover open title="Stop the run?" confirmLabel="Stop" onConfirm={onConfirm} onCancel={onCancel} />)
  const dialog = screen.getByRole('alertdialog', { name: 'Stop the run?' })
  await user.click(within(dialog).getByRole('button', { name: 'Stop' }))
  expect(onConfirm).toHaveBeenCalledTimes(1)
  expect(onCancel).not.toHaveBeenCalled()
  rerender(<ConfirmPopover open title="Stop the run?" confirmLabel="Stop" onConfirm={onConfirm} onCancel={onCancel} />)
  await user.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Cancel' }))
  expect(onCancel).toHaveBeenCalledTimes(1)
  expect(onConfirm).toHaveBeenCalledTimes(1)
})
