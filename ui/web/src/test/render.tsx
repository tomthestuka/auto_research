// Renders the whole app at a path, as production composes it (AppProviders + AppRoutes), on a fresh query client.
import { QueryClient } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { act } from '@testing-library/react'
import { MemoryRouter, useLocation, useNavigate, type NavigateFunction } from 'react-router'
import { AppProviders, AppRoutes } from '@/app'

/** `before`: history entries under `path` (the browser's Back reaches them); `back()` is the browser's Back. */
export function renderAt(path: string, { before = [] }: { before?: string[] } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const user = userEvent.setup()
  const view = render(
    <MemoryRouter initialEntries={[...before, path]} initialIndex={before.length}>
      <AppProviders client={client}>
        <AppRoutes />
        <LocationProbe />
        <NavProbe />
      </AppProviders>
    </MemoryRouter>,
  )
  const back = () => act(() => { void navigate.current?.(-1) })
  return { ...view, client, user, back }
}

/** The current path and query, read by tests as `screen.getByTestId('location')`. */
function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location" hidden>{location.pathname + location.search}</output>
}

const navigate: { current: NavigateFunction | null } = { current: null }

/** Keeps the router's navigate for `back()`. */
function NavProbe() {
  navigate.current = useNavigate()
  return null
}
