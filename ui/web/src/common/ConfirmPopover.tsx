// A blocking confirmation (row F): role="alertdialog" titled `title`, buttons `confirmLabel` and "Cancel".
import type { ReactNode } from 'react'

export interface ConfirmPopoverProps {
  open: boolean
  title: string
  children?: ReactNode
  confirmLabel: string
  onConfirm(): void
  onCancel(): void
}

export function ConfirmPopover(_props: ConfirmPopoverProps) {
  return null
}
