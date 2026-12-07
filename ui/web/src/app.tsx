// Providers and routes (row F): `/` → `/new`; `/new` → NewRunPage (row D); `/runs/:runId` → RunPage (row R);
// while signed out (any 401) the sign-in page replaces every route.
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { Navigate, Route, Routes } from 'react-router'
import { TooltipProvider } from '@/components/ui/tooltip'
import { NewRunPage } from '@/design/NewRunPage'
import { AppShell } from '@/layout/AppShell'
import { SignInPage } from '@/layout/SignInPage'
import { RunPage } from '@/run/RunPage'
import { useAuth } from '@/store/auth'

export function AppProviders({ client, children }: { client: QueryClient; children?: ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <TooltipProvider>{children}</TooltipProvider>
    </QueryClientProvider>
  )
}

export function AppRoutes() {
  const signedOut = useAuth((s) => s.signedOut)
  if (signedOut) return <SignInPage />
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<Navigate to="/new" replace />} />
        <Route path="new" element={<NewRunPage />} />
        <Route path="runs/:runId" element={<RunPage />} />
        <Route path="*" element={<Navigate to="/new" replace />} />
      </Route>
    </Routes>
  )
}
