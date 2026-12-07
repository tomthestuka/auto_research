# ui/web — the agent map's browser app (step 6b)

## Purpose

The browser half of the agent map UI (CLAUDE.md §9.10 row 6b): a React + TypeScript single-page app, built
by Vite into `dist/`, which the UI server (`ui/server/`) serves. It draws what the server sends and sends what
the person types; it never reads a ledger, folds events or decides a permission itself. Every "may I" (the run
is resumable, attended, a question is open, a unit can be steered) is a server-sent flag (main's ruling Q5),
and every value box is a server-sent segment decided by production's parser and box code (Q4).

Two pages: the design view `/new` (row D, `src/design/`) and the run view `/runs/:runId` (row R, `src/run/`),
inside one shell (row F) with the runs list on the left and the open run's state on top.

## Architecture

```
ui/web/
  index.html            the page: one <div id="root">, one module script (no inline script: the CSP)
  vite.config.ts        React + Tailwind v4 plugins; the source-hash plugin (dist/source-hash.txt)
  vitest.config.ts      jsdom, the test setup files (not part of the bundle)
  components.json       shadcn/ui CLI settings (new-york style, Tailwind v4, `@/` aliases)
  scripts/gen-types.mjs src/types/api.ts from the server's OpenAPI file (`npm run types`)
  dist/                 the built bundle, committed (running the UI needs no Node)
  src/
    main.tsx            entry: BrowserRouter, a QueryClient, the theme CSS, dark mode from the system
    app.tsx             AppProviders (react-query, tooltips) and AppRoutes (the routes; sign-in when signed out)
    index.css           Tailwind, tw-animate-css, shadcn's variants, React Flow's base CSS, the theme
    theme-fallback.css  contract D's variables until ui/theme/theme.css lands (one import to swap)
    api/                client.ts (contract C calls), events.ts (the SSE stream), queries.ts (react-query
                        hooks and keys), stream.ts (one run's stream wired to the store)
    store/              zustand: runView.ts (the open runs' views), auth.ts (signed out)
    layout/             AppShell (sidebar + topbar + page), SignInPage, ErrorBoundary
    map/                AgentMap (React Flow), StatusNode, layoutGraph (dagre), the map's types
    common/             Segments + ValueBox (markdown with boxes), StatusDot, Cost, ConfirmPopover
    components/ui/      shadcn/ui components, copied by its CLI (button, card, badge, input, textarea, label,
                        select, popover, alert-dialog, dropdown-menu, collapsible, scroll-area, separator,
                        tooltip)
    lib/utils.ts        cn (clsx + tailwind-merge), shadcn's helper
    types/api.ts        generated from the OpenAPI file; never edited by hand
    design/  run/       rows D and R
    test/               Vitest helpers: MSW server and fixtures, a controllable event stream, renderAt
```

**Data flow.** Server data the page asks for (runs list, a unit's session, design schemas, templates,
channels, topologies) lives in react-query's cache. The open run's live view comes over one SSE stream:

```
 UI server ── GET /api/runs/{id}/events (SSE, id = ledger seq) ──► api/events.connectRunEvents
   │                                                                   │ onEvent / onConnection
   │                                                                   ▼
   │                                              api/stream.useRunStream (called by AppShell only)
   │                                                ├─► store/runView.apply(runId, event)  ──► run view, map, topbar
   │                                                └─► activity → invalidate queryKeys.session(run, instance)
   └── GET/POST /api/... ◄── api/client (fetch, same-origin cookie) ◄── api/queries hooks, page actions
                                   └─ any 401 → store/auth.signedOut → AppRoutes shows SignInPage
```

- **One stream at a time.** `AppShell` reads the run id from the URL (`useMatch('/runs/:runId')`) and calls
  `useRunStream`; leaving the run (or switching runs) closes it. Pages read the store and never open a stream.
- **Snapshot then live** (Q6). A new connection resets that run's view and the server sends its snapshot,
  then live updates. A dropped connection is retried by the browser's own EventSource, which sends
  `Last-Event-ID`, so the server resumes after the last seq; the topbar shows "Reconnecting…" meanwhile. A
  conversation entry is identified by its own `seq`: the server re-sends an entry under its seq when it changes
  (a question closes, a report opens for the human's reply), so the store replaces it, and a replay after a
  reconnect changes nothing. A `run` event carries only `state` and `cost_usd` (contract C); `useRunSummary`
  draws them over the fetched summary (`GET /api/runs/{id}`, and the runs list's newer copy).
- **A stream the browser gave up on** (a non-200 answer) reports `closed`; the shell then asks
  `GET /api/runs/{id}` once, so a 401 (the UI server restarted with a new cookie key) shows the sign-in page,
  and anything else shows "Disconnected" in the topbar.
- **Errors are shown, never blank** (F6): an API error shows its server message (`errorText`); a page that
  throws while drawing shows the error in the shell (`ErrorBoundary`, cleared on navigation), and one around the
  whole shell catches the shell's own. A 4xx answer is not retried by react-query (it would not change); a 5xx or
  a dropped connection is retried twice (`createQueryClient`, used by `main.tsx`).
- **Boxes are drawn only from segments.** `Segments` renders the text segments as markdown (streamdown) and
  each box segment as a `ValueBox`: the segments are joined into one markdown text in which each box is a token
  `U+E000 <nonce>:<index> U+E001` (private-use characters, which markdown gives no meaning, so a token survives in
  prose, emphasis, a code span, a code block or after `!`); a rehype step after streamdown's sanitiser turns each
  token into an `arbox` element, drawn as the box. The nonce is random per mount, so text a model wrote cannot pose
  as a box; raw HTML in a text passes the sanitiser, which drops `data-*` attributes
  (`Segments.forgery.test.tsx`). Code blocks are drawn as plain `<pre><code>` (streamdown's own block keeps only
  its text). Any segment that is not a box is text, whatever its `type` is called (the server's file names it
  `plain`).
- **The map** (`AgentMap`) lays nodes out with dagre, top to bottom, from the nodes and edges alone (no stored
  positions, ruling round 3 (d)); nodes are not draggable, the view fits the graph and refits when nodes come or
  go. A node is a `StatusNode`: a shadcn `Card` with `role="button"`, its own click and Enter/Space handling,
  `aria-pressed` when selected; React Flow's own selection, dragging and node focus are off. A ghost node (a
  definition a seat may spawn, the target of a dashed edge) is `role="note"`.

**Why each package** (each checked for adoption and maintenance, master plan §6):
React 19 and react-dom; react-router (routes, `NavLink`'s `aria-current`); @tanstack/react-query (server data:
caching, refetch interval and focus, invalidation); zustand (the live run views, outside React's tree so the
stream writes without re-rendering the shell); @xyflow/react (the map) with @dagrejs/dagre (layout; the old
`dagre` is unmaintained and refused); streamdown (markdown with a sanitiser; static mode); shadcn/ui via its CLI
on radix-ui, class-variance-authority, clsx, tailwind-merge, lucide-react, tw-animate-css; Tailwind v4 through
@tailwindcss/vite. Tests: Vitest on jsdom, Testing Library, MSW 3 (the server mocked at the network edge),
`eventsource` (EventSource for jsdom). Types: json-schema-to-typescript (Q1).

**CSP the server sends** (ui_server's ruling 6): `default-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. The bundle holds no inline
script, no `eval` or `new Function`, no WebAssembly, no external font or CDN; React Flow sets inline styles
(allowed). Keep it so: a package needing `unsafe-eval` (e.g. ajv's code generation) cannot be bundled.

**Freshness.** `dist/` is committed and `dist/source-hash.txt` holds a hash of every file the bundle is built
from; `tests/test_ui_web.py` recomputes it without Node and fails when a source changed without a rebuild. The
set: every file under `ui/web/` except the top-level `dist/` and `node_modules/`, any `DOCS.md` or
`vitest.config.ts`, `src/test/` and `*.test.ts(x)`; plus every `.css` under `ui/theme/`. Each file is the line
`<path from ui/>\0<sha256 of its bytes>\n`, sorted by path; the hash is `sha256:` + SHA-256 of the lines
(`sourceHash` in `vite.config.ts`; as Python's `rglob`, a symlinked directory is not entered and a dangling
symlink is skipped). Both sides hash every file on disk, untracked ones included: build in a clean tree. After any source change: `npm run build` and commit `dist/`. Tailwind
scans only that set (`src/index.css`: `source(none)`, then `src/` without its tests, and streamdown's classes), so
an edit to this file or a test does not change the built CSS.

**Types.** `npm run types` regenerates `src/types/api.ts` from `ui/server/openapi.json` (the hand-kept
`src/test/openapi.fixture.json` until the server commits its file); its second line names the source and its
SHA-256, which `tests/test_ui_web.py` checks.

**Commands** (in `ui/web/`, Node 22 from `.nvmrc`): `npm ci` (install scripts off, `.npmrc`), `npm run build`
(type check, then the bundle), `npx vitest run` (the suite), `npm run dev` (Vite's dev server),
`npx shadcn@4.24.1 add <component>` (then point its `cn` import at `@/lib/utils`: the CLI's own `cn` package
is not used; revert any package it adds).

## Interfaces / Contracts

**`api/client.ts`** — one call per contract-C endpoint; URLs absolute on `window.location.origin`; JSON in and
out; `credentials: 'same-origin'`.
- `RUNS_REFETCH_MS = 10_000`; `class ApiError {status, body}` (body parsed JSON, else the text);
  `apiUrl(path)`.
- `listRuns()`, `getRun(runId)`, `getSession(runId, instance)`, `launchRun(LaunchBody)` (201 `LaunchCreated`;
  409 ApiError with a `Duplicate` body; 422 with `Problems`), `resumeRun(runId)`, `answer(runId, AnswerBody)`,
  `steer(runId, SteerBody)`, `status(runId, StatusBody)`, `stop(runId)` (each a `Reply`), `designSchemas()`,
  `templates()`, `channels()`, `defaultTopology()`, `runTopology(runId)`, `check(CheckBody)` (`Problem[]`).
- Any non-2xx rejects with `ApiError`; any 401 also sets `useAuth.signedOut`.
- `reportUrl(runId, version)` → `<origin>/api/runs/<id>/reports/<version>/report.html`.
- `errorText(error)`: the body's `detail` (a string, or FastAPI's list of `{msg}` joined), `text` or `reason`;
  else "the server answered <status>" (with a short plain-text body appended); a plain `Error`'s message.

**`api/events.ts`** — `connectRunEvents(runId, {onEvent, onConnection}) → close()`; `eventsUrl(runId)`;
`RunUpdate` (`{state, cost_usd}` and optionally more of a `RunSummary`). Named events `run` (`RunUpdate`), `unit` (`UnitView`), `conversation` (`ConversationEntry`), `activity`
(`ActivityUpdate`), each with `seq` = the SSE id. `Connection`: `connecting` (at open), `live` (open),
`reconnecting` (a dropped connection the browser retries), `closed` (by `close()`, or refused by the server).
An event whose data is not JSON is logged to the console and skipped.

**`api/queries.ts`** — `queryKeys` (`runs`, `run(id)`, `session(id, instance)`, `design(what)`,
`runTopology(id)`; all run keys sit under `['runs']`, so invalidate `queryKeys.runs` with `exact: true` to refetch
only the list); `useRuns()` (refetch every `RUNS_REFETCH_MS` and on focus), `useRun(runId?)`,
`useRunSummary(runId?) → RunSummary | null` (fetched, then listed, then the stream's update), `useSession(runId, instance |
null)` (idle for null), `useDesignSchemas()`, `useTemplates()`, `useChannels()`, `useDefaultTopology()` (never
stale).

**`api/stream.ts`** — `useRunStream(runId | undefined) → Connection`: resets the run's view, connects, applies
every event to the store, invalidates `queryKeys.session(runId, instance)` (exactly) on `activity`; closes on
unmount or a run change. Called by `AppShell` only.

**`store/runView.ts`** — `useRunView` {`runs: Record<runId, RunViewState>`, `apply(runId, event)`,
`setConnection(runId, c)`, `reset(runId)`}; `RunViewState` {`run` (the stream's `RunUpdate`; read the whole
summary through `useRunSummary`), `units` (by instance), `conversation` (in seq order), `lastSeq`, `connection`};
`emptyRunView()`, `resetRunViewStore()` (tests). `apply`: `run` merges, `unit` upserts by instance,
`conversation` upserts by entry `seq` in seq order, `activity` only moves `lastSeq` (the highest seq applied). **`store/auth.ts`** — `useAuth {signedOut, setSignedOut}`.

**`layout/`** — `AppShell({children?})` (the routed page through `<Outlet/>` when no children);
`SignInPage`; `ErrorBoundary({children, resetKey?})` (a new `resetKey` clears the error without a remount).

**`map/`** — `AgentMap({nodes, edges, selected?, onSelect(id), label})`; `MapNode {id, label, sublabel?,
status?, costUsd?, stoppedBy?, ghost?, problems?}`; `MapEdge {from, to, kind: solid | dashed}`; `StatusNode`;
`nodeName(node)`; `layoutGraph(nodes, edges) → Placed[] {id, x, y (top-left), width, height}`; `NODE_SIZE`,
`GHOST_SIZE`. An edge naming an unknown node is not drawn (the node lays out as a root until its parent
arrives). A ghost is named after the one seat whose dashed edge reaches it, so give each (seat, definition) its
own ghost id; edge ids are `<from>-><to>:<kind>`. Siblings are placed in the order of `nodes`.

**`common/`** — `Segments({segments, className?})`, `ValueBox({box})`, `segmentsMarkdown(segments, nonce)` (the
markdown with box tokens);
`StatusDot({value, className?})` (a run state takes its status's colour: running → working, finished → filed,
died → failed), `statusWords(value)`; `Cost({usd, className?})`, `formatCost(usd)` ("$1.23", "<$0.01" under a
cent, "$0.00"); `ConfirmPopover({open, title, children?, confirmLabel, onConfirm, onCancel})` (the caller owns
`open`; confirm calls only `onConfirm`, Cancel and Escape only `onCancel`).

**`app.tsx`** — `createQueryClient()` (production's retry rules), `AppProviders({client, children})`, `AppRoutes()`: `/` → `/new`, `/new` → `NewRunPage`,
`/runs/:runId` → `RunPage`, anything else → `/new`, all inside `AppShell`; while signed out, `SignInPage` only.

**Stable accessible names** (module plan §4b; the Vitest tests and the later Playwright module rely on them):
nav "Runs"; link "New run"; one link per run named by its question, holding a `StatusDot` (`role="img"`, the
state in words), `aria-current="page"` when open; "No runs yet"; a failed runs list `role="alert"`; the topbar
is the page's `banner` (run state dot, cost); `role="status"` "Reconnecting…" (or "Disconnected"); heading
"Sign in" with "the link the UI server printed"; a map is a region named by its `label` ("Team map"); a node
button is named "<label>[, <status words>][, <n> problem(s)]" with `data-status` and `aria-pressed`; a ghost
node is `role="note"` named "<from label> may spawn <label>"; a box is `[data-box=<kind>]` showing its value, its
accessible description "<kind>, <handle>"; a `ConfirmPopover` is an `alertdialog` named by its title with
buttons `confirmLabel` and "Cancel". Rows D and R add theirs (plan §4b).

## Dependencies

- **Contract C** (the UI server's HTTP API, master plan §5): every path in `api/client.ts` and `api/events.ts`;
  shapes from `src/types/api.ts`.
- **Contract D** (the theme, `ui/theme/theme.css`): variables in shadcn's naming (light, and `.dark`), plus
  `--status-<value>[-fg|-bg]` for `not_started | working | waiting | filed | failed | stopped`,
  `--box-<kind>[-bg]` for `evidence | choice | fixed | paper`, `--canvas[-dot]`, `--animate-status-pulse`, each
  mapped to a Tailwind colour by `@theme inline`. Until it lands, `src/theme-fallback.css` holds the same names
  (shadcn's neutral defaults, placeholder status colours, report.html's box colours); `src/index.css` imports it
  once. No other file defines a colour (shadcn's copied components keep their own `bg-black/50` overlay and
  `text-white` on destructive).
- **Packages** (`package.json`, locked by `package-lock.json`): react / react-dom 19.3.1, react-router 8.5.3,
  @tanstack/react-query 5.108.6, zustand 5.1.0, @xyflow/react 13.0.3, @dagrejs/dagre 3.1.4, streamdown 2.8.1,
  radix-ui 1.8.3, class-variance-authority 0.7.1, clsx 2.1.1, tailwind-merge 3.7.3, lucide-react 1.88.0; build:
  vite 8.4.1, @vitejs/plugin-react 6.3.1, tailwindcss and @tailwindcss/vite 4.3.5, tw-animate-css 1.4.0, shadcn
  4.24.1 (CLI, and its `tailwind.css` variants), typescript 7.0.2; tests: vitest 5.1.2, jsdom 31, msw 3.0.9,
  eventsource 5.1.7, Testing Library; types: json-schema-to-typescript 16.0.0. @rjsf/* are row D's.
- **Dependants:** rows D and R import only F's exports; `ui/server` serves `dist/`; `tests/test_ui_web.py`.

## Dictionary-level reference

| Symbol | File | Meaning |
|---|---|---|
| `RUNS_REFETCH_MS` | api/client.ts | runs list refetch period, 10 s (Q10) |
| `ApiError` | api/client.ts | a non-2xx answer: `status`, parsed `body` |
| `apiUrl` | api/client.ts | a path on the page's origin |
| `listRuns` … `check` | api/client.ts | one contract-C endpoint each |
| `reportUrl` | api/client.ts | a report version's page |
| `errorText` | api/client.ts | the message a person reads for an error |
| `Connection` | api/events.ts | `connecting \| live \| reconnecting \| closed` |
| `RunEvent` | api/events.ts | a named stream event with its `seq` |
| `StreamHandlers` | api/events.ts | `onEvent`, `onConnection` |
| `eventsUrl`, `connectRunEvents` | api/events.ts | the stream's URL; open it, get `close` |
| `queryKeys` | api/queries.ts | react-query keys |
| `useRuns` … `useDefaultTopology`, `useRun`, `useRunSummary` | api/queries.ts | react-query hooks; the open run's summary |
| `RunUpdate` | api/events.ts | a `run` event's data |
| `createQueryClient` | app.tsx | the app's query client |
| `useRunStream` | api/stream.ts | the open run's stream into the store |
| `useRunView`, `RunViewState`, `RunViewStore`, `emptyRunView`, `resetRunViewStore` | store/runView.ts | live run views |
| `useAuth` | store/auth.ts | signed-out flag |
| `AppShell` | layout/AppShell.tsx | sidebar, topbar, page; opens the stream |
| `SignInPage` | layout/SignInPage.tsx | shown after a 401 |
| `ErrorBoundary` | layout/ErrorBoundary.tsx | a page's drawing error, shown |
| `AgentMap`, `AgentMapProps`, `StatusNode`, `nodeName` | map/AgentMap.tsx | the map and its node |
| `layoutGraph`, `Placed`, `NODE_SIZE`, `GHOST_SIZE` | map/layout.ts | dagre layout |
| `MapNode`, `MapEdge` | map/types.ts | the map's input |
| `Segments`, `ValueBox`, `segmentsMarkdown` | common/Segments.tsx | markdown with server-drawn boxes |
| `StatusDot`, `statusWords` | common/StatusDot.tsx | a coloured dot named in words |
| `Cost`, `formatCost` | common/Cost.tsx | dollars |
| `ConfirmPopover`, `ConfirmPopoverProps` | common/ConfirmPopover.tsx | a blocking confirmation |
| `AppProviders`, `AppRoutes` | app.tsx | providers; routes |
| `cn` | lib/utils.ts | class names, Tailwind conflicts resolved |
| `sourceHash` | vite.config.ts | the bundle's source hash (Freshness) |

## Changelog

- 2026-12-07 — Row F (foundation) built: Tailwind v4 and shadcn/ui (14 components; `cn` from `lib/utils`, the
  CLI's `cn` package declined), the theme fallback (contract D's names), the source-hash build plugin, the
  contract-C client, the SSE stream with its connection states, react-query hooks, the run-view store, the
  shell (runs list, topbar, sign-in, error boundary), the React Flow map with dagre layout and status nodes,
  segments with server-drawn boxes, status dot, cost, confirmation popover; the bundle built into `dist/`.
- 2026-12-07 — Row F review (`logs/dev/reviews/ui_web_F.md`) fixed: a conversation entry re-sent under its seq
  replaces the one held; a `run` event (`{state, cost_usd}`) merges, the summary read through `useRunSummary`;
  boxes drawn by private-use tokens and a rehype step, so a box survives code spans, code blocks and `!`; any
  non-box segment is text; `errorText` reads `Problems`; an error boundary around the shell; `createQueryClient`;
  edge ids carry their kind; the source walk skips dangling symlinks and prunes `dist`/`node_modules`; a bundle
  CSP test.
