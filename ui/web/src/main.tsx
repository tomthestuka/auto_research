// Entry (row F): BrowserRouter + AppProviders + AppRoutes, the theme CSS.
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import { AppProviders, AppRoutes, createQueryClient } from '@/app'
import './index.css'

const client = createQueryClient()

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
