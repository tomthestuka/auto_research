// Sidebar + topbar + the routed page (row F). Sidebar: nav "Runs" with a "New run" link and one link per run
// (name = its question, a StatusDot of its state, aria-current="page" when open), "No runs yet" when empty.
// Topbar: role="status" reading "Reconnecting…" while the open run's stream reconnects.
import type { ReactNode } from 'react'

export function AppShell(_props: { children?: ReactNode }) {
  return null
}
