// A dollar figure (row F): "$1.23"; under a cent "<$0.01"; zero "$0.00".
import { cn } from '@/lib/utils'

export function formatCost(usd: number): string {
  if (!Number.isFinite(usd)) return '$?'
  if (usd > 0 && usd < 0.01) return '<$0.01'
  return `$${usd.toFixed(2)}`
}

export function Cost({ usd, className }: { usd: number; className?: string }) {
  return <span className={cn('tabular-nums', className)}>{formatCost(usd)}</span>
}
