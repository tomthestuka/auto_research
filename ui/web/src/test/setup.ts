import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { toast } from 'sonner'
import { afterAll, afterEach, beforeAll } from 'vitest'
import { server, resetRecorded } from './server'
import { resetStreams } from './stream'
import { resetViewport } from './viewport'
import { resetIntersections } from './intersection'
import { resetLaunchedStore } from '@/store/launched'
import { resetRunViewStore } from '@/store/runView'
import { usePalette } from '@/store/palette'
import { SIDEBAR_KEY, useSidebarChoice } from '@/store/sidebar'
import { useSteerDraft } from '@/store/steerDraft'
import { useAuth } from '@/store/auth'

beforeAll(() => server.listen({ onUnhandledFrame: 'error' }))
afterEach(() => {
  // sonner keeps its toasts module-wide and hands every active one to the next Toaster that mounts
  toast.dismiss()
  cleanup()
  server.resetHandlers()
  resetRecorded()
  resetStreams()
  resetViewport()
  resetIntersections()
  resetRunViewStore()
  resetLaunchedStore()
  usePalette.setState({ open: false, text: '' })
  window.localStorage.removeItem(SIDEBAR_KEY)
  // the resizable split keeps its layout in localStorage by page: no test sees another's
  for (const key of Object.keys(window.localStorage)) if (key.includes('auto_research.split.')) window.localStorage.removeItem(key)
  useSidebarChoice.setState({ open: null, folded: false })
  useSteerDraft.setState({ drafts: {} })
  useAuth.setState({ signedOut: false })
})
afterAll(() => server.close())
