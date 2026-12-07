import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterAll, afterEach, beforeAll } from 'vitest'
import { server, resetRecorded } from './server'
import { resetStreams } from './stream'
import { resetRunViewStore } from '@/store/runView'
import { useAuth } from '@/store/auth'

beforeAll(() => server.listen({ onUnhandledFrame: 'error' }))
afterEach(() => {
  cleanup()
  server.resetHandlers()
  resetRecorded()
  resetStreams()
  resetRunViewStore()
  useAuth.setState({ signedOut: false })
})
afterAll(() => server.close())
