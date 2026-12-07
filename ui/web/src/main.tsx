// Entry (row F): BrowserRouter + AppProviders + AppRoutes, the theme CSS.
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import { AppProviders, AppRoutes, createQueryClient } from '@/app'
import { applyTheme } from '@/store/theme'
import './index.css'

const client = createQueryClient()

// light or dark: the person's last choice, else the system's (store/theme)
applyTheme()

createRoot(document.getElementById('root') as HTMLElement).render(
  <StrictMode>
    <BrowserRouter>
      <AppProviders client={client}>
        <AppRoutes />
      </AppProviders>
    </BrowserRouter>
  </StrictMode>,
)
