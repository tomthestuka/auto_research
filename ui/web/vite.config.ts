import { createHash } from 'node:crypto'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'

const web = fileURLToPath(new URL('.', import.meta.url))
const ui = join(web, '..')

/** Every file the bundle is built from (DOCS.md, "Freshness"; the same set as tests/test_ui_web.py): every file
 *  under ui/web/ except the top-level dist/ and node_modules/, any DOCS.md or vitest.config.ts, src/test/ and
 *  *.test.ts(x); plus every .css under ui/theme/. */
function bundleSources(): string[] {
  const files: string[] = []
  // As Python's rglob: real directories are entered (a symlinked one is not), a file counts when it, or the
  // file a symlink points at, is a regular file (a dangling symlink, e.g. an editor's lock link, is skipped).
  const isFile = (path: string) => {
    try {
      return statSync(path).isFile()
    } catch {
      return false
    }
  }
  const walk = (dir: string, keep: (rel: string, name: string) => boolean) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name)
      if (dir === web && (entry.name === 'dist' || entry.name === 'node_modules')) continue
      if (entry.isDirectory()) walk(path, keep)
      else if (isFile(path) && keep(relative(web, path).split(sep).join('/'), entry.name)) files.push(path)
    }
  }
  walk(web, (rel, name) => {
    const top = rel.split('/')[0]
    if (top === 'dist' || top === 'node_modules') return false
    if (name === 'DOCS.md' || name === 'vitest.config.ts') return false
    if (rel.startsWith('src/test/') || /\.test\.tsx?$/.test(name)) return false
    return true
  })
  const theme = join(ui, 'theme')
  try {
    if (statSync(theme).isDirectory()) walk(theme, (_rel, name) => name.endsWith('.css'))
  } catch {
    // no ui/theme yet: nothing to add
  }
  return files
}

/** `sha256:<hex>` over `<path from ui/>\0<sha256 of bytes>\n`, sorted by path. */
export function sourceHash(): string {
  const lines = bundleSources()
    .map((path) => [relative(ui, path).split(sep).join('/'), path] as const)
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    .map(([rel, path]) => `${rel}\0${createHash('sha256').update(readFileSync(path)).digest('hex')}\n`)
    .join('')
  return `sha256:${createHash('sha256').update(lines, 'utf8').digest('hex')}`
}

/** Writes dist/source-hash.txt, read by tests/test_ui_web.py to tell a stale bundle. */
function sourceHashFile(): Plugin {
  return {
    name: 'auto-research-source-hash',
    apply: 'build',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'source-hash.txt', source: `${sourceHash()}\n` })
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), sourceHashFile()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
      // @rjsf/core's index imports Ajv for a test helper; Ajv compiles with `new Function`, which the CSP forbids.
      // The forms pass their own validator (src/design/validator.ts), so the import resolves to an empty stub.
      '@rjsf/validator-ajv8': fileURLToPath(new URL('./src/lib/rjsf-no-ajv.ts', import.meta.url)),
    },
  },
  server: { fs: { allow: ['..'] } },
  build: { outDir: 'dist', emptyOutDir: true },
})
