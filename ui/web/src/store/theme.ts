// Light or dark (row F2): the class `dark` on <html> (contract D). The person's choice is kept in this browser;
// without one the system's setting holds. public/theme-init.js draws the same before first paint (row F4): one
// key (KEY), one rule (stored, else system); keep the two in step.
import { create } from 'zustand'

export type Theme = 'light' | 'dark'
/** The localStorage key of the choice; public/theme-init.js reads the same. */
export const THEME_KEY = 'auto_research.theme'
const KEY = THEME_KEY

function stored(): Theme | null {
  try {
    const value = window.localStorage.getItem(KEY)
    return value === 'light' || value === 'dark' ? value : null
  } catch {
    return null
  }
}

function system(): Theme {
  return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function apply(theme: Theme) {
  document.documentElement.classList.toggle('dark', theme === 'dark')
}

export const useTheme = create<{ theme: Theme; setTheme(theme: Theme): void }>((set) => ({
  theme: stored() ?? system(),
  setTheme: (theme) => {
    apply(theme)
    try {
      window.localStorage.setItem(KEY, theme)
    } catch {
      // a browser without storage keeps the choice for this page only
    }
    set({ theme })
  },
}))

/** Draws the current theme on <html> (at start); until the person chooses, it follows the system's setting. */
export function applyTheme(): void {
  apply(useTheme.getState().theme)
  const query = window.matchMedia?.('(prefers-color-scheme: dark)')
  const follow = () => {
    if (stored() !== null) return
    const theme = system()
    apply(theme)
    useTheme.setState({ theme })
  }
  // Safari before 14 has only the older addListener
  if (query?.addEventListener) query.addEventListener('change', follow)
  else query?.addListener?.(follow)
}
