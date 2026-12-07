// Row F, added after the code: the committed bundle runs under the CSP the UI server sends (no inline script, no
// eval, no WebAssembly, nothing loaded from another origin). jsdom enforces no CSP, so a package that needs
// `unsafe-eval` (ajv's code generation, for one) would pass every other test and fail in the browser.
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const dist = join(__dirname, '..', 'dist')
const read = (name: string) => readFileSync(join(dist, name), 'utf8')
const assets = readdirSync(join(dist, 'assets'))

test('no script evaluates text, compiles WebAssembly or imports scripts', () => {
  const scripts = [...assets.filter((f) => f.endsWith('.js')).map((f) => join('assets', f)), 'theme-init.js']
  expect(scripts.length).toBeGreaterThan(1)
  for (const f of scripts) {
    const js = read(f)
    for (const banned of [/\beval\(/, /new Function\(/, /\bFunction\("/, /WebAssembly\./, /importScripts\(/]) {
      expect(js, `${f}: ${banned}`).not.toMatch(banned)
    }
  }
})

test('the page has no inline script and loads nothing from another origin', () => {
  const html = read('index.html')
  // the app's module from /assets, and the theme's classic script drawn before first paint (row F4)
  for (const tag of html.match(/<script\b[^>]*>/g) ?? []) expect(tag).toMatch(/\bsrc="\/(assets\/|theme-init\.js")/)
  expect(html).not.toMatch(/<script\b[^>]*>\s*[^<\s]/)
  expect(html).not.toMatch(/(src|href)="(https?:)?\/\//)
  for (const f of assets.filter((a) => a.endsWith('.css'))) {
    const css = read(join('assets', f))
    expect(css, f).not.toMatch(/url\(\s*['"]?(https?:)?\/\//)
    expect(css, f).not.toMatch(/@import/)
  }
})
