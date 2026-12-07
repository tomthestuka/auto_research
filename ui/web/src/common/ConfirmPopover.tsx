// A blocking confirmation (row F): role="alertdialog" titled `title`, buttons `confirmLabel` and "Cancel".
import type { ReactNode } from 'react'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'

export interface ConfirmPopoverProps {
  open: boolean
  title: string
  children?: ReactNode
  confirmLabel: string
  onConfirm(): void
  onCancel(): void
}

/** The caller owns `open`. The confirm button calls `onConfirm` only; "Cancel" and Escape call `onCancel` only. */
export function ConfirmPopover({ open, title, children, confirmLabel, onConfirm, onCancel }: ConfirmPopoverProps) {
  const body = children !== undefined && children !== null
  return (
    <AlertDialog open={open} onOpenChange={(next) => { if (!next) onCancel() }}>
      <AlertDialogContent {...(body ? {} : { 'aria-describedby': undefined })}>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {body && <AlertDialogDescription asChild><div>{children}</div></AlertDialogDescription>}
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          {/* preventDefault keeps Radix from closing (and so from calling onCancel); the caller closes it */}
          <AlertDialogAction onClick={(event) => { event.preventDefault(); onConfirm() }}>{confirmLabel}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
