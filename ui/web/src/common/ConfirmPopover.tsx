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
  /** Look only: the confirm button in the destructive colour (a stop). */
  destructive?: boolean
}

/** The caller owns `open`. The confirm button calls `onConfirm` only; "Cancel" and Escape call `onCancel` only. */
export function ConfirmPopover({ open, title, children, confirmLabel, onConfirm, onCancel, destructive = false }: ConfirmPopoverProps) {
  const body = children !== undefined && children !== null
  return (
    <AlertDialog open={open} onOpenChange={(next) => { if (!next) onCancel() }}>
      {/* the mockup's small confirmation card: compact, the body in the app's 13px muted text */}
      <AlertDialogContent className="gap-0 p-4 data-[size=default]:sm:max-w-sm" {...(body ? {} : { 'aria-describedby': undefined })}>
        <AlertDialogHeader className="gap-0">
          <AlertDialogTitle className="text-sm font-semibold">{title}</AlertDialogTitle>
          {body && <AlertDialogDescription asChild><div className="mt-1.5 text-[13px] leading-relaxed">{children}</div></AlertDialogDescription>}
        </AlertDialogHeader>
        <AlertDialogFooter className="mt-4">
          <AlertDialogCancel variant="ghost" size="sm">Cancel</AlertDialogCancel>
          {/* preventDefault keeps Radix from closing (and so from calling onCancel); the caller closes it */}
          <AlertDialogAction variant={destructive ? 'destructive' : 'default'} size="sm" onClick={(event) => { event.preventDefault(); onConfirm() }}>{confirmLabel}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
