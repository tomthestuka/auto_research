// Strict expected failure (CLAUDE.md §3, tests first): `xtest` passes only while the test fails, and fails once
// the code makes it pass, until the row's marker comes off (`xtest` → `test`, a commit changing nothing else).
// XFAIL_OFF=1 runs them as plain tests, to read why each fails today.
import { test } from 'vitest'

export const xtest = process.env.XFAIL_OFF ? test : test.fails
