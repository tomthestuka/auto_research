// Providers and routes (row F): `/` → `/new`; `/new` → NewRunPage (row D); `/runs/:runId` → RunPage (row R);
// while signed out (any 401) the sign-in page replaces every route.
import type { QueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'

export function AppProviders(_props: { client: QueryClient; children?: ReactNode }) {
  return null
}

export function AppRoutes() {
  return null
}
