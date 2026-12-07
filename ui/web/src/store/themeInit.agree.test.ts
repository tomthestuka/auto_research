// Row F4, added after the code (review ui_web_F3 finding F3): the head script and the theme store share one key,
// and the script survives a browser whose storage throws.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { THEME_KEY } from './theme'

const script = readFileSync(join(process.cwd(), 'public', 'theme-init.js'), 'utf8')

test("the head script reads the theme store's key", () => {
  expect(script).toContain(`'${THEME_KEY}'`)
})

test('storage that throws falls back to the system setting', () => {
  const storage = Object.getOwnPropertyDescriptor(window, 'localStorage')!
  Object.defineProperty(window, 'localStorage', { configurable: true, get() { throw new Error('denied') } })
  try {
    document.documentElement.classList.remove('dark')
    window.matchMedia = ((q: string) => ({ matches: q.includes('dark') })) as unknown as typeof window.matchMedia
    new Function(script)()
    expect(document.documentElement).toHaveClass('dark')
  } finally {
    Object.defineProperty(window, 'localStorage', storage)
    document.documentElement.classList.remove('dark')
  }
})
