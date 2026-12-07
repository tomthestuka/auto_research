// Row F4 (main's ruling F2-b): the theme is drawn before first paint by a same-origin classic script in <head>
// (`public/theme-init.js`, allowed by `script-src 'self'`; no inline script), from the saved choice, else the
// system's setting, with the same key the app's theme store keeps.
import { existsSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { xtest } from '@/test/xfail'

// Vitest runs in ui/web
const web = process.cwd()
const script = join(web, 'public', 'theme-init.js')

function runInit(saved: string | null, systemDark: boolean) {
  document.documentElement.classList.remove('dark')
  window.localStorage.clear()
  if (saved !== null) window.localStorage.setItem('auto_research.theme', saved)
  window.matchMedia = ((q: string) => ({ matches: systemDark && q.includes('dark'), media: q,
    addEventListener() {}, removeEventListener() {} })) as unknown as typeof window.matchMedia
  new Function(readFileSync(script, 'utf8'))()
  return document.documentElement.classList.contains('dark')
}

describe('row F4 — theme before first paint', () => {
  xtest('F4 index.html loads theme-init.js in <head>, before the app and any stylesheet, with no inline script', () => {
    const html = readFileSync(join(web, 'index.html'), 'utf8')
    const head = html.slice(0, html.indexOf('</head>'))
    expect(head).toMatch(/<script src="\/theme-init\.js"><\/script>/)
    expect(head.indexOf('theme-init.js')).toBeLessThan(html.indexOf('/src/main.tsx'))
    expect(html.match(/<script(?![^>]*\bsrc=)[^>]*>/g) ?? []).toEqual([])
    expect(existsSync(script)).toBe(true)
  })

  xtest('F4 the saved choice wins; without one the system\'s setting holds', () => {
    expect(runInit('dark', false)).toBe(true)
    expect(runInit('light', true)).toBe(false)
    expect(runInit(null, true)).toBe(true)
    expect(runInit(null, false)).toBe(false)
    expect(runInit('purple', true)).toBe(true)
  })
})
