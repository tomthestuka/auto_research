// Providers and routes (row F): `/` → `/new`; `/new` → NewRunPage (row D); `/runs/:runId` → RunPage (row R);
// while signed out (any 401) the sign-in page replaces every route. AppProviders also holds the tooltips and the
// notices (sonner's Toaster).
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { Navigate, Route, Routes } from 'react-router'
import { Toaster } from '@/components/ui/sonner'
import { TooltipProvider } from '@/components/ui/tooltip'
import { NewRunPage } from '@/design/NewRunPage'
import { AppShell } from '@/layout/AppShell'
import { SignInPage } from '@/layout/SignInPage'
import { RunPage } from '@/run/RunPage'
import { ApiError } from '@/api/client'
import { ErrorBoundary } from '@/layout/ErrorBoundary'
import { useAuth } from '@/store/auth'

/** The app's query client: an answer the server gave (4xx) is not retried, it would not change; a 5xx or a dropped
 *  connection is retried twice. */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: (failures, error) => !(error instanceof ApiError && error.status < 500) && failures < 2 },
      mutations: { retry: false },
    },
  })
}

export function AppProviders({ client, children }: { client: QueryClient; children?: ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <TooltipProvider delayDuration={250}>
        {children}
        {/* notices: a view raises one with sonner's toast(...) */}
        <Toaster position="bottom-left" />
      </TooltipProvider>
    </QueryClientProvider>
  )
}

export function AppRoutes() {
  const signedOut = useAuth((s) => s.signedOut)
  if (signedOut) return <SignInPage />
  // a drawing error in the shell itself shows too; the shell has its own boundary around the page
  return (
    <ErrorBoundary>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/new" replace />} />
          <Route path="new" element={<NewRunPage />} />
          <Route path="runs/:runId" element={<RunPage />} />
          <Route path="*" element={<Navigate to="/new" replace />} />
        </Route>
      </Routes>
    </ErrorBoundary>
  )
}
