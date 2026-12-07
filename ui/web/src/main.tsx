// Entry (row F): BrowserRouter + AppProviders + AppRoutes, the theme CSS.
import { QueryClient } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import { ApiError } from '@/api/client'
import { AppProviders, AppRoutes } from '@/app'
import './index.css'

// An answer the server gave (4xx) will not change on a retry; a 5xx or a dropped connection may.
const client = new QueryClient({
  defaultOptions: {
    queries: { retry: (failures, error) => !(error instanceof ApiError && error.status < 500) && failures < 2 },
    mutations: { retry: false },
  },
})

// The theme's dark variables follow the system setting (the class "dark" on <html>, contract D).
const dark = window.matchMedia('(prefers-color-scheme: dark)')
const followSystem = () => document.documentElement.classList.toggle('dark', dark.matches)
followSystem()
dark.addEventListener('change', followSystem)

createRoot(document.getElementById('root') as HTMLElement).render(
  <StrictMode>
    <BrowserRouter>
      <AppProviders client={client}>
        <AppRoutes />
      </AppProviders>
    </BrowserRouter>
  </StrictMode>,
)
