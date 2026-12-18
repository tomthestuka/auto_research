# ui/web — the agent map's browser app (step 6b)

## Purpose

The browser half of the agent map UI (CLAUDE.md §9.10 row 6b): a React + TypeScript single-page app, built
by Vite into `dist/`, which the UI server (`ui/server/`) serves. It draws what the server sends and sends what
the person types; it never reads a ledger, folds events or decides a permission itself. Every "may I" (the run
is resumable, attended, a question is open, a unit can be steered) is a server-sent flag (main's ruling Q5),
and every value box is a server-sent segment decided by production's parser and box code (Q4).

Two pages: the design view `/new` (row D, `src/design/`) and the run view `/runs/:runId` (row R, `src/run/`),
inside one shell (row F) with the runs list on the left; each page owns its header (no global top bar). The
layout, look and interactions follow the approved mockup (`ui/mockup/`, main's ruling; its fixtures and its
validator stay out).

## Architecture

```
ui/web/
  index.html            the page: one <div id="root">, the theme's classic script, one module script (no
                        inline script: the CSP)
  public/theme-init.js  draws light or dark before first paint (copied to dist/ as is)
  vite.config.ts        React + Tailwind v4 plugins; the source-hash plugin (dist/source-hash.txt)
  vitest.config.ts      jsdom, the test setup files, a 15 s per-test limit (not part of the bundle)
  components.json       shadcn/ui CLI settings (new-york style, Tailwind v4, `@/` aliases)
  scripts/gen-types.mjs src/types/api.ts from the server's OpenAPI file (`npm run types`)
  dist/                 the built bundle, committed (running the UI needs no Node)
  src/
    main.tsx            entry: BrowserRouter, the app's QueryClient, the theme CSS, light or dark on <html>
    app.tsx             AppProviders (react-query, tooltips, sonner's Toaster) and AppRoutes (sign-in when signed out)
    index.css           Tailwind, tw-animate-css, shadcn's variants, React Flow's base CSS, ui/theme/theme.css,
                        the fonts, React Flow's and markdown's few theme rules
    fonts.css           Inter and JetBrains Mono (Latin, Greek) from @fontsource-variable, bundled
    api/                client.ts (contract C calls), events.ts (the SSE stream), queries.ts (react-query
                        hooks and keys), stream.ts (one run's stream wired to the store)
    store/              zustand: runView.ts (the open runs' views), auth.ts (signed out), theme.ts (light/dark),
                        palette.ts (the command palette open, its text), steerDraft.ts (words waiting for a steer
                        box), sidebar.ts (the person's open/collapsed sidebar choice)
                        palette.ts (the command palette open), steerDraft.ts (words waiting for a steer box),
                        sidebar.ts (the sidebar open or closed, the person's choice)
    layout/             AppShell (sidebar + page), Attention (what waits for the human: title, sidebar),
                        SignInPage, ErrorBoundary
    map/                AgentMap (React Flow), StatusNode, layoutGraph (dagre), the map's types
    common/             Segments (markdown with boxes), ValueBox, StatusDot + StatusPill, Cost, ConfirmPopover,
                        FloatingPanel (a panel's frame), PanelSplit (map | panel | dock), CommandPalette (⌘K)
    components/ui/      shadcn/ui components, copied by its CLI (button, card, badge, input, textarea, label,
                        select, popover, alert-dialog, dropdown-menu, collapsible, scroll-area, separator,
                        tooltip, tabs, switch, checkbox, dialog, command (cmdk; `CommandDialog` gains `contentProps`
                        and `commandProps` and holds its sr-only title inside the content), sidebar (cut to what the
                        shell uses: no cookie, mobile sheet or shortcut)), and sonner.tsx (shadcn's Toaster on the
                        app's theme store, as the mockup)
                        tooltip, switch, checkbox), and sonner.tsx (shadcn's Toaster on the app's theme store, as the mockup)
    lib/utils.ts        cn (clsx + tailwind-merge), shadcn's helper
    types/api.ts        generated from the OpenAPI file; never edited by hand
    types/view.ts       names for parts of it (Segment, BoxKind, UnitStatus, RunState, UnitKind, DesignCheck,
                        DesignLaunch) and isBox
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
   │                                                ├─► store/runView.apply(runId, event)  ──► run view, map, sidebar
   │                                                └─► activity → invalidate queryKeys.session(run, instance)
   └── GET/POST /api/... ◄── api/client (fetch, same-origin cookie) ◄── api/queries hooks, page actions
                                   └─ any 401 → store/auth.signedOut → AppRoutes shows SignInPage
```

- **One stream at a time.** `AppShell` reads the run id from the URL (`useMatch('/runs/:runId')`) and calls
  `useRunStream`; leaving the run (or switching runs) closes it. Pages read the store and never open a stream.
- **Snapshot then live** (Q6). A new connection resets that run's view and the server sends its snapshot,
  then live updates. A dropped connection is retried by the browser's own EventSource, which sends
  `Last-Event-ID`, so the server resumes after the last seq; the open run's sidebar entry shows "Reconnecting…"
  meanwhile. A
  conversation entry is identified by its own `seq`: the server re-sends an entry under its seq when it changes
  (a question closes, a report opens for the human's reply), so the store replaces it, and a replay after a
  reconnect changes nothing. A `run` event carries only `state` and `cost_usd` (contract C); `useRunSummary`
  draws them over the fetched summary (`GET /api/runs/{id}`, and the runs list's newer copy).
- **A finished run's stream** (S2) sends its snapshot, then a terminal `end` event (`{state, cost_usd}`), then
  closes: the end state is applied and the EventSource closed for good (`ended`), so it never reconnects and
  shows no "Disconnected". A stream the server cannot serve ends with `error {reason}` (S2): the reason is kept
  (`streamError`) and shown on the run's sidebar entry (`role="alert"`), the stream closed for good (`failed`).
  `reopenRunStream(runId)` opens the open run's stream again from a fresh snapshot (row R calls it after a 202
  resume). A stream that `ended` keeps watching (ui_server S2b F1): once the runs list or the run's summary,
  fetched after the end, shows the run running again, one fresh stream opens with no Last-Event-ID; a "running"
  fetched before the end does not count (react-query's update counts at the end, by sequence, never the clock),
  so a stale list cannot reopen it in a loop. `reopenRunStream` always reopens (row R's contract: a resume
  reopens), replacing a stream already open: two streams are never open at once.
- **A stream the browser gave up on** (a non-200 answer) reports `closed`; the shell then asks
  `GET /api/runs/{id}` once, so a 401 (the UI server restarted with a new cookie key) shows the sign-in page,
  and anything else shows "Disconnected" on the run's sidebar entry.
- **Errors are shown, never blank** (F6): an API error shows its server message (`errorText`); a page that
  throws while drawing shows the error in the shell (`ErrorBoundary`, cleared on navigation), and one around the
  whole shell catches the shell's own. A 4xx answer is not retried by react-query (it would not change); a 5xx or
  a dropped connection is retried twice (`createQueryClient`, used by `main.tsx`).
- **Widths** (row E3 of ui_e2e; the sidebar module ui_attention row C): the sidebar is shadcn's 16rem (256px)
  open and a 3rem icon rail collapsed; with no choice made it is open from Tailwind's `xl` (1280px) and collapsed
  below. From `xl` the run's dock and the new-run side panel are the mockup's 440 and 400px; below it 360 and
  340px, so a 1024px window keeps a usable map. The agent's panel (`FloatingPanel` in `PanelSplit`, row P1) is a
  pane between the map and the dock from `xl` (42% of map and panel, 28–62% by its handle) and 360px in the dock's place
  below. Below `xl` a problem's pointer stacks above its message. The run map's overseer chip sits at its
  top left, the banner centred in the room beside it; the status legend at its bottom left, clear of the zoom
  controls.
- **The sidebar** (the mockup's, on shadcn's `Sidebar collapsible="icon"`, row C): a header with the app's name
  and the button "Collapse sidebar" / "Expand sidebar"; open or collapsed is the person's choice, kept in
  localStorage under `auto_research.sidebar` ("open" | "closed", `store/sidebar.ts`, read again when the shell
  mounts), else open from 1280px and collapsed below (matchMedia `(min-width: 1280px)`, followed live while nothing
  is chosen; main's ruling 5); shadcn's cookie is not used. Collapsed to its icon rail the DOM is the same: every
  link keeps its whole name (question, state word, cost, "needs you", "listening"…) with the words visually hidden
  (`sr-only`), a run drawn as its state dot with a needs-you mark, its question (and a stream error) in a tooltip
  on hover and focus; "New run" a plus with its tooltip; the day labels hide; the run list scrolls without a
  scrollbar; the theme switch stacks. Then: "New
  run", then the runs in the server's order (newest first) cut into
- **Widths** (row E3 of ui_e2e): from Tailwind's `xl` (1280px) the sidebar, the run's dock and the new-run
  dock are the mockup's 264, 440 and 400px; below it 232, 360 and 340px, so a 1024px window keeps a usable
  map. The panel (`FloatingPanel`: the run's session, the new-run page's seat) is a pane of `PanelSplit` (row P1): beside the map from `xl`, in the dock's place below. A problem's pointer sits above its message (the new-run dock is narrow); the design map's overseer card and legend stay on its top (the panel is no longer over them). The run map's overseer card and status legend share
  one column at its bottom left (a legend that wraps pushes the card up), clear of the zoom controls.
- **The sidebar** (the mockup's): "New run", then the runs in the server's order (newest first) cut into
  Today / Yesterday / Earlier (local days of `started`), each with its state dot, state word and cost; the open
  run's entry draws its state and cost from the stream (`useRunSummary`) and "listening" while live,
  "Reconnecting…" or "Disconnected" (`role="status"`), and a terminal error's reason; an open run the list does
  not hold yet (just launched) gets an entry of its own above the groups; a footer with the UI server's address and the light/dark switch
  (`store/theme`: the class `dark` on `<html>`, the choice kept in localStorage under `auto_research.theme`,
  else the system's setting, followed while nothing is chosen). `public/theme-init.js`, a same-origin classic
  script in `<head>` before the app's, applies the same key and rule before first paint, so a dark choice shows
  no light frame; keep the two in step.
- **Boxes are drawn only from segments.** `Segments` renders the text segments as markdown (streamdown) and
  each box segment as a `ValueBox`: the segments are joined into one markdown text in which each box is a token
  `U+E000 <nonce>:<index> U+E001` (private-use characters, which markdown gives no meaning, so a token survives in
  prose, emphasis, a code span, a code block or after `!`); a rehype step after streamdown's sanitiser turns each
  token into an `arbox` element, drawn as a `ValueBox` (after the mockup's, without its class letter, user ruling 2026-12-17: colour, background and border as report.html,
  a tooltip with the kind, its meaning, the handle and a paper value's locator, which are also its accessible
  description). The nonce is random per mount, so text a model wrote cannot pose
  as a box; raw HTML in a text passes the sanitiser, which drops `data-*` attributes
  (`Segments.forgery.test.tsx`). Code blocks are drawn as plain `<pre><code>` (streamdown's own block keeps only
  its text). A segment is a box when its `type` is `box` (or, its defaulted `type` left out, it has a handle);
  any other is plain text (`isBox`).
- **The map** (`AgentMap`) lays nodes out with dagre, top to bottom (each child below its parent, its edge leaving
  the parent's bottom and entering the child's top; the new-run map and the run's map alike, one layout), from the
  nodes and edges alone (no stored positions, ruling round 3 (d)); nodes are
  not draggable, the view fits the graph and refits when nodes come or go, the pane resizes (a window resize, a panel
  opening beside the map, its handle dragged) or a panel opens or closes; a dot grid and floating zoom controls as the mockup; the fit keeps a margin around the graph
  (`FIT_MARGIN`: top 72, bottom 40, sides 40 px, the mockup's 40 widened on top for the overlays there: the design's
  legend and overseer note, the run's overseer chip and banner; the run's one-line status legend at the bottom left
  fits in the 40).
  **Room beside a panel** (main's finding on the look shots, 2026-12-08, replacing row C's `fitPadding`; since row P1 the
  panel is a pane, so the map's own pane is the narrower one): `AgentMap`'s `beside` (both maps pass whether a panel is
  open **and the window is `xl` wide**: below `xl` the panel stands in the dock's place and the map's pane does not narrow;
  the section shows it as `data-beside`) and `panelView` set the view: the whole graph in the pane, at most zoom 1, when it reads there (`READABLE_ZOOM`
  0.8); else at 0.8 with the selected node in the pane and no empty band beside the graph, the rest a pan away. While a
  panel is open the sidebar folds to its rail (`useSidebarChoice.folded`, never kept; the person may open it again), so
  at 1440px a run tree two cards wide fits whole beside the panel (three side by side are 541px at 0.8, wider than the
  map's 472px room there: drawn at 0.8, the selected agent in view). Below `xl` the panel stands in the dock's place and the
  map keeps its width. The view is set again when the panel opens or closes, the pane resizes, nodes come or go, or (a panel open) the selection moves, so a zoom
  the person set is replaced then. A node is a `StatusNode`. **A run's unit** (a node with a status; module ui_attention row
  C) is a compact card, `RUN_NODE_SIZE` 196×60: its definition's icon, label and cost; the status stripe, the
  status's dot and word (or "stopped by X") with its time in state "· 4m" (`durationSince(since)`, moving with
  `useNow`, each second in its first minute, then every 30 s; none once stopped); a "needs you" badge in the waiting colour while its question or report waits for
  the human (`attention`, the root's; it replaces the old "you" chip); its definition and model (and "Talks with
  you" on an attended root) in a tooltip on hover and keyboard focus, not on the card; choosing the card closes
  its tooltip, so the first Escape reaches the inspector it opened. Hover lifts a card's shadow, except a card
  with the needs-you halo. **A design's seat** keeps
  its card, `NODE_SIZE` 220×92: icon, label, "root" badge, sublabel, summary line, a problem count badge on the
  card's corner. A co-lead's card is dashed; a selected card has a ring. Every addition is `aria-hidden`, so the
  name stays `nodeName`'s; with `role="button"`, its own click
  and Enter/Space handling and `aria-pressed` when selected (a link group, `MapNode.expanded` set, is a disclosure
  instead: `aria-expanded`, never selected); React Flow's own selection, dragging and node focus
  are off. A ghost node (what a seat may spawn, the target of a dashed edge) is `role="note"`, its label split
  on commas into chips under "may spawn".

**Why each package** (each checked for adoption and maintenance, master plan §6):
React 19 and react-dom; react-router (routes, `NavLink`'s `aria-current`); @tanstack/react-query (server data:
caching, refetch interval and focus, invalidation); zustand (the live run views, outside React's tree so the
stream writes without re-rendering the shell); @xyflow/react (the map) with @dagrejs/dagre (layout; the old
`dagre` is unmaintained and refused); streamdown (markdown with a sanitiser; static mode); shadcn/ui via its CLI
on radix-ui, class-variance-authority, clsx, tailwind-merge, lucide-react, tw-animate-css; sonner (notices);
@fontsource-variable/inter and /jetbrains-mono (the theme's fonts, bundled: the CSP loads nothing from another
origin); Tailwind v4 through @tailwindcss/vite. Tests: Vitest on jsdom, Testing Library, MSW 3 (the server mocked at the network edge),
`eventsource` (EventSource for jsdom). Types: json-schema-to-typescript (Q1).

**Effects return nothing or a cleanup.** An effect with an arrow body returns its expression's value, which React
calls at unmount; Chromium's `scrollIntoView` answers a Promise, so the scroll effects use a block body.

**Tests** (`src/test/`, the coordinator's; CLAUDE.md §3 tests first). Every app-level test renders production's
`AppProviders` + `AppRoutes` at a path (`renderAt`); the server is mocked only at the network edge by MSW 3
(`server.ts`, one handler per contract-C route, every request recorded from MSW's `request:start` event so a test's
own `server.use` override is recorded too) with contract-shaped data (`fixtures.ts`; the design payloads captured
from production's `run_access`, `design.fixture.json`); `stream.ts` hands each test every EventSource connection
the app opens (its Last-Event-ID, `send`, `drop`, `close`). `setup.ts` dismisses sonner's toasts after each test
(sonner hands every active toast to the next Toaster), resets the stores and the recorder; `polyfills.ts` gives
jsdom EventSource (the `eventsource` package), what React Flow measures, and Radix's pointer calls. A test written
before its code is `xtest` (Vitest's `test.fails`, strict; `XFAIL_OFF=1` runs it plain to read why it fails); the
marker comes off in a commit changing nothing else. pytest `tests/test_ui_web.py`: the bundle's source hash, the
theme import, the types' source, the packaging, and the Vitest run (`slow`).

**CSP the server sends** (ui_server's ruling 6): `default-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'`. The bundle holds no inline
script (`theme-init.js` is a same-origin file, allowed by `default-src 'self'`), no `eval` or `new Function`, no
WebAssembly, no external font or CDN; React Flow sets inline styles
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

**Types.** `npm run types` regenerates `src/types/api.ts` from `ui/server/openapi.json`, its one source (write it
first with `python -m ui.server --openapi`); its second line names the source and its SHA-256, which
`tests/test_ui_web.py` checks. Each component schema is one exported type under its own name: the generator keeps a
`$ref` alone (pydantic writes a field's description beside it, which the compiler would copy into `<Name>1`). The
design routes answer the runtime's own models (`Topology`, `SeatSpec`, `TopologyCaps`, `UnitDefinition` in
`Templates`, `Models`, `DesignSchemas`); the check and launch bodies take `request` and `topology` as mappings, so
the design view sends them typed as `DesignCheck` / `DesignLaunch` (`types/view.ts`: `ResearchRequest` and
`Topology` in their place).

**Accepted gaps against the mockup** (module ui_e2e row E3, main's ruling: contract-bound, kept): the design map
draws no "You" node above the root; the overseer chip shows its status only (no review counts; a run's unit shows
its time in state since module ui_attention, SV's `since`); the seat form's union pickers read "<Field> option 1" (the uiSchema only orders fields); stop and
draws no "You" node above the root; run and overseer cards show their status only (contract C carries no age or
review counts); stop and
resume confirmations are centred alertdialogs, not anchored popovers; the read-only composer keeps its disabled
controls (their names are the tests' contract). The browser tests (`tests/test_ui_e2e.py`) do not cover the runs
list refetched after a launch answered 500 (the run shows at the 10 s poll anyway); Vitest guards it.

**The launch ping** (the user's ruling, 2026-12-08, row LV6b-P): it proves the run's remote channel, so the page
shows a question from `preflight` read-only ("answer it on the run's channel"); `awaitsHuman` and `openQuery` never
pick it, so it carries no Reply and no chip leads to it (`Dock.LAUNCH_PING`). A run on `ui` alone has no
ping. Driven live from the browser by `tests/test_live_blue_ui.py` (row LV6b: launch on `ui` alone, the ping not applicable; steer, `/status`, Stop, Resume, Stop on real models). **Residual** (ruled): a run's page and its link name its question only from `run.start` on, so a launch
waiting on its channel's ping and a refused launch show the run id where the question goes.

**Commands** (in `ui/web/`, Node 22 from `.nvmrc`): `npm ci` (install scripts off, `.npmrc`), `npm run build`
(type check, then the bundle), `npx vitest run` (the suite), `npm run dev` (Vite's dev server),
`npx shadcn@4.24.1 add <component>` (then point its `cn` import at `@/lib/utils`: the CLI's own `cn` package
is not used; revert any package it adds).

## Interfaces / Contracts

**`api/client.ts`** — one call per contract-C endpoint; URLs absolute on `window.location.origin`; JSON in and
out; `credentials: 'same-origin'`.
- `RUNS_REFETCH_MS = 10_000`; `class ApiError {status, body}` (body parsed JSON, else the text);
  `apiUrl(path)`.
- `listRuns()` (`RunListItem[]`: a run's summary, `waiting` and `launching`, the questions and reports awaiting the human in a
  live run, row SV), `getRun(runId)` (`RunListItem`; `RunSummary` is gone from the server's contract), `getSession(runId, instance)` (`UnitSession`: turns of
  `UnitSessionTurn`, entries of `UnitSessionEntry`, each with `brief`, a task's brief as segments, and `title`,
  a toolkit tool's own name; row SV), `launchRun(DesignLaunch)` (201 `Launched`;
  409 ApiError with a `Duplicate` body; 422 with `Problems`), `resumeRun(runId)` (202 `Launched`; a refusal 404
  or 409 `{reason}`), `answer(runId, AnswerBody)`, `steer(runId, SteerBody)`, `announce(runId, AnnounceBody)` (the
  human's words to every live agent of the team), `status(runId, StatusBody)`,
  `stop(runId)` (each a `TalkReply`); design reads `designSchemas()` (`{Topology, SeatSpec, UnitDefinition}`),
  `seatSchema()` (`/api/design/seat-schema`), `templates()` (keyed by name), `models()` (`{role: [members]}`),
  `channels()` (`[{name, available, why}]`), `defaultTopology()`, `runTopology(runId)`
  (`/api/design/runs/{id}/topology`; 409 `{reason}` for a topology recorded in an older shape); `check(DesignCheck)`
  (`Problem[]`).
- Any non-2xx rejects with `ApiError`; any 401 also sets `useAuth.signedOut`.
- `reportUrl(runId, version)` → `<origin>/api/runs/<id>/reports/<version>/report.html`.
- `errorText(error)`: the body's `detail` (a string, or FastAPI's list of `{msg}` joined), `text` or `reason`;
  else "the server answered <status>" (with a short plain-text body appended); a plain `Error`'s message.

**`api/events.ts`** — `connectRunEvents(runId, {onEvent, onConnection}) → close()`; `eventsUrl(runId)`;
named events `run` (`RunUpdate`), `unit` (`UnitUpdate`, with `since`, when its status began), `conversation`
(`ConversationEntry`: kind `run` with `run` for the run's own lines, `command` and `to` on command notices; row
SV), `activity`
(`Activity`), and the terminal `end` (`RunUpdate`) and `error` (`StreamError {reason}`), each with `seq` = the
SSE id. `Connection`: `connecting` (at open), `live` (open), `reconnecting` (a dropped connection the browser
retries), `ended` (after `end`), `failed` (after `error`), both closed for good; `closed` (by `close()`, or
refused by the server).
An event whose data is not JSON is logged to the console and skipped.

**`api/queries.ts`** — `queryKeys` (`runs`, `run(id)`, `session(id, instance)`, `design(what)`,
`runTopology(id)`; all run keys sit under `['runs']`, so invalidate `queryKeys.runs` with `exact: true` to refetch
only the list); `useRuns()` (`RunListItem[]`; refetch every `RUNS_REFETCH_MS` and on focus), `useRun(runId?)`,
`useRunSummary(runId?) → RunListItem | null` (fetched, then listed, then the stream's update), `useSeatSchema()`,
`useModels()`, `useSession(runId, instance |
null)` (idle for null), `useDesignSchemas()`, `useTemplates()`, `useChannels()`, `useDefaultTopology()` (never
stale).

`useLinkActivity(runId, link | null)` (K3; `GET /api/runs/{id}/links/{link}/activity`, the id encoded whole; key
`queryKeys.linkActivity`; fetched whole once, then each `link` update that moves the link's `last_seq` fetches only
`?after=<the last_seq the data stands at>` and merges the entries by seq (a tool use gains its result in place); one
fetch at a time, none while the whole fetch is in flight, none for an update that leaves `last_seq` alone).

`useLinkBrief(runId, link | null)` (small_defects row 1; `GET /api/runs/{id}/links/{link}/brief`, the id encoded
whole; key `queryKeys.linkBrief(runId, link, call, index)`, the link's `call` and `brief_index` from the store, so a
change of either fetches it again and nothing else does; never stale).

**`run/LinkPanel.tsx`** — `LinkPanel({runId, link, running, onOpenUnit})`, the content of the panel slot for `?link=<id>`
(`RunPage` wraps it in a `FloatingPanel`, region `linkPanelLabel(link)` = "Link <n> <tool>"; an id the run does not
hold reads "No coding link X in this run yet."). Header: label, status pill, spend, `withHarness(coder, runtime)` and toolkit (the Coder fact names the harness the same way; with no coder, no harness). Tabs: **Brief**
(`useLinkBrief`: the server reads the item at `link.brief_index` of the `links` of the holder's `author_chain` call
`link.call` from that call's row on the ledger, so a compacted holder session does not hide it; its science context,
expected behaviour and observed issue; with no brief, "No author_chain call of <holder> names this link." and the
link line's facts; a failed read, "The brief could not be read: <reason>"), **Coder** (the activity: a `text` entry as markdown, a `tool`
entry collapsed under the tool's name with input and result inside), **CI** (each submission's gate and failing checks),
**Review** (each submission's verdict and issues, "Open <co-lead>" opening its own session; a submission without a
verdict reads "never judged: <unjudged>" in CI and Review when the fold's `LinkSubmission.unjudged` names why, else
"running" (CI) or "not judged yet" (Review)), **Commit** (the sha, else
why none). It has no steer box.

**`api/stream.ts`** — `useRunStream(runId | undefined) → Connection`: resets the run's view, connects, applies
every event to the store, invalidates `queryKeys.session(runId, instance)` (exactly) on `activity`; closes on
unmount or a run change. Called by `AppShell` only. `reopenRunStream(runId)`: open it again (the store's
`reopen`, an epoch per run).

**`store/runView.ts`** — `useRunView` {`runs: Record<runId, RunViewState>`, `apply(runId, event)`,
`setConnection(runId, c)`, `reset(runId)`}; `RunViewState` {`run` (the stream's `RunUpdate`; read the whole
summary through `useRunSummary`), `units` (by instance), `launch` (the stream's latest `LaunchUpdate`, null before one), `links` (`LinkUpdate` by id), `stop` (the latest `StopUpdate`; null
before one and after `cleared`), `conversation` (in seq order), `lastSeq`, `connection`, `streamError`}; `epochs`, `reopen(runId)`;
`neverStarted(launch, summary)` (the latest `launch` is not `started`; before any, the summary's `launching`: the Launch region shows), `isLaunching(launch, summary)` (never started, not refused and `state` `running`: the pill, the title and the sidebar read Launching), `runSeq` (the seq of the last `run`/`end` event); **`store/launched.ts`** — `useLaunched {questions, put(runId, question), drop(runId)}` (the question this browser launched, put by the new-run page on 201 and kept in the tab's `sessionStorage` under `auto_research.launched.<runId>`, so a reload keeps it; dropped once the run's summary carries `question`), `useLaunchedQuestion(runId)`, `resetLaunchedStore()` (tests; clears the storage too);
`emptyRunView()`, `resetRunViewStore()` (tests). `apply`: `run` and `end` merge, `error` keeps its reason, `unit` upserts by instance, `launch` and `stop` replace (`stop` with state `cleared` drops it), `link` upserts by id,
`conversation` upserts by entry `seq` in seq order, `activity` only moves `lastSeq` (the highest seq applied). **`store/auth.ts`** — `useAuth {signedOut, setSignedOut}`. **`store/theme.ts`** —
`useTheme {theme: light | dark, setTheme}`, `applyTheme()`, `THEME_KEY` (the key `public/theme-init.js` reads).

**`layout/`** — `AppShell({children?})` (the routed page through `<Outlet/>` when no children; the sidebar on
shadcn's `SidebarProvider` driven by `useSidebarChoice`, else the breakpoint), `dayOf(iso)`; **`store/sidebar.ts`** — `useSidebarChoice {open: boolean | null,
setOpen(open)}` (null: nothing chosen; `setOpen` keeps the choice), `readSidebarChoice()`, `SIDEBAR_KEY`
(`auto_research.sidebar`, "open" | "closed"), `WIDE` (`(min-width: 1280px)`, the one breakpoint), `sidebarOpen(choice)`; **`components/ui/sidebar.tsx`** — shadcn's `SidebarProvider` (`open`,
`onOpenChange`; no cookie), `Sidebar` (`collapsible` `icon` | `offcanvas`), `SidebarTrigger` (named by its caller),
`SidebarHeader`, `SidebarFooter`, `SidebarContent`, `SidebarGroup`, `SidebarGroupLabel`, `SidebarMenu`,
`SidebarMenuItem`, `SidebarMenuButton` (`tooltip` shown on the rail only), `useSidebar`;
`SignInPage`; `ErrorBoundary({children, resetKey?})` (a new `resetKey` clears the error without a remount).

**`map/`** — `AgentMap({nodes, edges, selected?, onSelect(id | null), label, live?, children?,
beside?})` (`live` false: a working node does not pulse, as for a run no longer running; `beside` a panel stands in the
pane next to the map, default false; `onSelect(null)`: the selected node clicked again, or the empty pane clicked while
one is selected: the page closes its panel, row N2); `panelView({pane, beside, margin, graph, focus?})` (the view beside a panel, above),
`READABLE_ZOOM`, `Box`; `MapNode {id, label, sublabel?, status?, costUsd?, stoppedBy?, ghost?, problems?,
definition?, root?, detail?, attention?, since?}` (`definition`, `root`, `detail` look only: the icon, the root
marker or the run root's tooltip line, a design's third line; `since` a run unit's time in state); `MapEdge {from,
to, kind: solid | dashed}`; `StatusNode`; `nodeName(node)`; `layoutGraph(nodes, edges, direction = 'TB') →
Placed[] {id, x, y (top-left), width, height}`; `Direction`; `NODE_SIZE` (a design's seat), `RUN_NODE_SIZE` (a
node with a status), `GHOST_SIZE`. The map holds its own TooltipProvider (the app's 250 ms delay), so it works
outside AppProviders. An edge naming an unknown node is not drawn (the node lays out as a root until its parent
arrives). A ghost is named after the one seat whose dashed edge reaches it, so give each (seat, definition) its
own ghost id; edge ids are `<from>-><to>:<kind>`. Siblings are placed in the order of `nodes`.

**`common/`** — `Segments({segments, className?})`, `segmentsMarkdown(segments, nonce)` (the markdown with box
tokens; one TooltipProvider per text); `ValueBox({box})` (under a TooltipProvider), `BOX_MEANING`, `boxSource(box)`; `StatusDot({value, live?,
className?})` (a run state takes its status's colour: running → working, finished → filed, died → failed (a
ring), absent → not started (a ring)), `StatusPill({value, live?, children?})`, `statusWords(value)`,
`statusVar(status, part)`, `RunStatePill({value, live?, className?})` (a run state in its status's tint, the words
capitalised by CSS only: the run header and the duplicate dialog); `Cost({usd, className?})`, `formatCost(usd)` ("$1.23", "<$0.01" under a
cent, "$0.00"); `ConfirmPopover({open, title, children?, confirmLabel, onConfirm, onCancel, destructive?})` (the caller owns
`open`; confirm calls only `onConfirm`, Cancel and Escape only `onCancel`; drawn as the mockup's small card, Cancel a
ghost button, the confirm destructive for a stop).

**`app.tsx`** — `createQueryClient()` (production's retry rules), `AppProviders({client, children})` (react-query,
tooltips, the Toaster at top-centre: a view raises a notice with `toast(...)` from sonner), `AppRoutes()`: `/` → `/new`, `/new` → `NewRunPage`,
`/runs/:runId` → `RunPage`, anything else → `/new`, all inside `AppShell`; while signed out, `SignInPage` only.

**Stable accessible names** (module plan §4b; the Vitest tests and the later Playwright module rely on them):
nav "Runs"; link "New run"; one link per run named by its question, holding a `StatusDot` (`role="img"`, the
state in words), `aria-current="page"` when open, its text "listening", "Reconnecting…" or "Disconnected", and
"needs you" ("needs you (n)" past one) while the run waits for the human; the page title "(n) auto_research" (n
the sum over runs), "auto_research" at 0; "No
runs yet"; a failed runs list `role="alert"`; no `banner` (each page owns its header); buttons "Light theme" and
"Dark theme" (`aria-pressed`); heading
"Sign in" with "the link the UI server printed"; a map is a region named by its `label` ("Team map"); a node
button is named "<label>[, <status words>][, <n> problem(s)][, needs you]" with `data-status` and `aria-pressed`; a ghost
node is `role="note"` named "<from label> may spawn <label>"; a box is `[data-box=<kind>]` showing its value, its
accessible description "<kind>, <handle>"; a `ConfirmPopover` is an `alertdialog` named by its title with
buttons `confirmLabel` and "Cancel". Rows D and R add theirs (plan §4b).

**`design/`** (row D, the new-run page, on the mockup's new-run page) — `NewRunPage()` (route `/new`) holds one
draft store per mount (`createDesignStore`, shared through `DesignContext`; a fresh page opens on the default team),
so nothing of a draft outlives the page.
- Header: title and team line ("Team: <name> · <n> seats · from <source>"); **Load** (menu: "Default team"; "From a
  file…" clicks the file input "Topology file"; "From a past run" opens the runs, by question, in the same menu with
  a "Back" item, a drill-down rather than a flyout: a flyout submenu closes on its way to the pointer without
  layout (jsdom); a run loads its recorded team, `runTopology`, and its question); **Save** (the topology as
  `<name>.json`, what Load reads back); **Check**; **Launch**. The header is a `div` (no banner landmark, F2). A
  file that is not JSON, holds no seats list, a seat that is not an object, or a `schema_version` other than 1 is
  refused in a `role="alert"` bar (Dismiss); a missing `schema_version` loads (the server's default, 1).
- The map: `AgentMap` top-down, region "Team map", a node per seat (id by position, so a renamed seat keeps its
  place; sublabel definition · model, the edit's else the template's), solid parent→child edges, one dashed "may
  spawn" box per seat whose spawn list is non-empty (`spawnOf`: when the seat's edits name `grant`, that grant's
  `spawn`, a null grant or one without `spawn` none; else its template's), the legend and the overseer card as
  overlays. A node's problem count is the problems whose pointer is `/topology/seats/<i>[/…]`.
- Two levels, two places (module ui_attention row D): the dock on the right is the run level, always (`Dock`):
  region "Request" (heading "Request", then `RequestPanel`), then region "Problems"; it is never tabbed with a
  seat. A seat, the unit level, opens in `common/FloatingPanel` in `PanelSplit`'s panel pane
  (`SeatInspector`; the page's `PanelSplit id="new-run"`: map | seat panel | request dock): region "Seat <name>" (beside region "Team map"), its header the definition's icon,
  the name, "· the root" or "· under <parent>" and the seat's problem count; "Close seat" and Escape close it
  (Escape in a text field holding words leaves the field first; a menu or select open inside takes it first).
- Problems (in the dock, under the request): "Checking…" (`role="status"`) while a check runs; region "Problems":
  "No problems found", or one button per problem (path and message) opening the seat its pointer names, or closing
  the open seat for a request problem.
- `RequestPanel`: Question, Context, Constraints (one per line), Human channel (`useChannels`; an
  unavailable channel disabled showing its `why`; default `ui`), Caps (Agents, Depth, Briefs per child into
  `topology.caps`, empty = null). `toRequest` types the request from the generated `ResearchRequest`: context null
  when blank, constraints the non-empty trimmed lines. `SeatPanel({index})`: the seat's problems, then `SeatForm`
  (keyed by `generation:index`, so a load starts it over and a rename keeps it), then Add child and Remove seat.
- `SeatForm({index})` (hand-built on shadcn Input, Textarea, Select, Switch, Checkbox, Label; each control's one
  plain help line is its `aria-describedby`): "Name" (textbox), "Definition" (combobox: the templates), "Parent"
  (combobox: the other seats; absent on the root, `parent` null), "Human edge" (switch, on the root only),
  "Model" (combobox: "Template's (<template model>)", which removes the edit, then `useModels()` members of the
  template's model role as `<role>/<member>`; an edit naming another is listed too), "Summary" (textbox, the
  template's as placeholder; emptied, the edit is removed), "Brief" (textarea; emptied, `''`, sent and saved as
  `null` by `sendable`), group "May spawn" (a checkbox per template definition, plus any the spawn list names
  without a template, ticked by the effective spawn list), "Author tools" (textbox, comma-separated; the typed text
  is kept while the list it reads is the grant's), "Agents" and "Depth" (number inputs: the grant's `max_agents`,
  `max_depth`; empty = null). An untouched control writes nothing (each writes only on its change); touching any
  grant control writes the whole `grant`, the effective one (`effectiveGrant`: the edit's when the edits name one,
  a null grant as `{}`, else the template's) with the change, as RJSF did. Edits go through the store's
  `editSeat`, so a rename carries its children and every edit clears the check.
- "More fields" (a Radix Collapsible trigger, `aria-expanded`, closed by default; its content unmounted while
  closed): RJSF (`@rjsf/shadcn`, main's ruling 4) over `otherEditsSchema`: the seat schema's `edits` without the
  keys the hand-built form covers (`COVERED_EDITS`: model, summary, grant), its `$defs` kept so references resolve;
  its value is the other edits, and a change writes them beside the covered ones (members holding `undefined`
  dropped). Every union's branches are named in plain words through the uiSchema (`unionLabels`: "None", "Text",
  "Number", "List", "Values", a constant's own value such as "all"; RJSF's own label is "<Field> option <n>"); the
  template's prompt, report and source show as placeholders and its `reach`, `caps` as descriptions (an edited
  object replaces the template's whole object); `.seat-form` styling (`index.css`), `seatValidator`, `noValidate`,
  no live validation, no error list, no submit button; `emptyObjectFields: 'skipDefaults'`, so no default is
  written into a seat. A seat whose edits hold such keys (a past run's `reach`) round-trips unchanged. **Add child**
  (a menu of the definitions the seat's effective spawn list names that have a template) adds `{name:
  <definition>_<n> (first free n from 1), definition, parent, human: false, brief: null, edits: {}}` and opens it;
  **Remove seat** (not on the root, `parent` null) hands its children to its parent.
- `store.ts`: `DesignState {request, channel, topology, source, generation, revision, selected (seat index | null),
  check: idle | checking | done{problems}, renaming, loadError}`; `editTopology(fn)`, `editSeat(index, seat)`,
  `load(topology, source, question?)`, `setRequest`, `setChannel`, `select`, `setCheck`, `setLoadError`. Every
  edit and load bumps `revision` and clears the check. `editSeat` carries a rename to the seat's children (main's
  ruling D3): the children are taken once, by position, when a rename starts (`childrenOf`: none when another seat
  holds the old name) and held across its keystrokes (`renaming`), so a name typed on the way that another seat
  holds takes none of that seat's; any other edit ends the hold.
- `team.ts` (pure): `toRequest`, `spawnOf`, `modelOf`, `problemSeat`, `teamMap`, `seatNodeId`, `freeName`,
  `addChild`, `removeSeat`, `childrenOf`, `replaceSeat`, `sendable` (an emptied brief as `null`, for Check, Launch and
  Save).
- Check posts `{request, topology, channel}`; an answer to an older draft (the revision moved) is not shown. Launch:
  an empty question toasts "Write a question first." and sends nothing; else it checks; an edit during that check
  aborts ("The team changed during the check. Select Launch again."); problems stop it; else it posts
  exactly the checked body: 201 navigates to `/runs/<id>` (the runs list refetched); 409 `Duplicate` opens
  `DuplicateDialog` (alertdialog: a line "Started <relative time>" from that run's listed `started` (none when absent;
  `common/relativeTime.ts` `relativeAgo(iso, now)`, `Intl.RelativeTimeFormat`, the app's one relative-time format), "Open it", "Launch as new run" posting the same body with `new_id: true`, "Resume
  it" only for `run_state` stopped, failed or died, then `resumeRun` and navigate, "Cancel"); 422 `Problems` listed
  as Check's (unless the draft changed meanwhile); any other refusal (a 500 `{reason}`: a backend past its launch wait
  may still start) toasts its reason and refetches the runs list at once (main's ruling F2; guarded by Vitest only: in the browser the run shows up at the
  10 s poll anyway, so no browser test can tell the refetch apart, main's ruling R1). Load, Check and Launch are disabled while a check or launch runs.
- `validator.ts`: `CfworkerValidator` implements RJSF's `ValidatorType` over @cfworker/json-schema (Ajv's code
  generation is refused by the CSP): one cfworker `Validator` per (root, schema), built from deep copies (cfworker
  marks the objects it reads), each `#…` reference resolved against the root registered under a fixed base URI,
  draft 2020-12, all errors; object members holding `undefined` read as absent (as Ajv); `isValid` answers false for
  no value or a schema it cannot read (warned); `validateFormData` maps errors to RJSF's property paths, with
  `transformErrors` and `customValidate`. `seatValidator` is the form's. `@rjsf/core`'s import of
  `@rjsf/validator-ajv8` (its test registry) is aliased to an empty stub (`src/lib/rjsf-no-ajv.ts`).
New-run names (plan §4b, as built): region "Team map" (seat buttons, "may spawn" notes), textboxes "Question",
"Context", "Constraints", combobox "Human channel", buttons "Load" (menuitems "Default team", "From a file…", "From a
past run", runs by question, "Back"), file input "Topology file", "Save", "Check", "Launch", region "Problems" ("No
problems found"), region "Request" (in the dock), region "Seat <name>" (floating, inside "Team map") with "Close
seat", textboxes "Name", "Summary", "Brief", "Author tools", comboboxes "Definition", "Parent", "Model", switch
"Human edge", group "May spawn" (a checkbox per definition), spinbuttons "Agents", "Depth", button "More fields",
"Add child" (menuitems by definition), "Remove seat",
alertdialog with "Open it", "Launch as new run", "Resume it", "Cancel".

**`run/`** (row R, the run view, on the mockup's run page; laid out by module ui_attention row A, "one level, one
place": the run level in fixed chrome, the unit level floating over the map) — `RunPage()` (route `/runs/:runId`)
renders `RunView` keyed by the run id, so typed words, the selection, an open confirmation or a request in flight
never carry over to another run. It reads the store (`useRunView`: units, conversation) and `useRunSummary`; it
opens no stream (the shell does). Three parts: the top bar, the map, the dock.
- Top bar (`<header>` in `<main>`): the question as `h1`, a state pill (`StatusDot` of the run state), run id,
  started, the channel in words, cost; "Report v<latest>" (`ReportMenu`, disabled with no reports): every version
  latest first, each `report.html` / `report.pdf` / `report.tex` a menuitem link (`reportFileUrl`,
  `target="_blank"`, `rel="noopener noreferrer"`); "Resume" only when the summary's `resumable` is true; "Stop"
  while `running` (the page's one "Stop"). Both behind a `ConfirmPopover` ("Resume" / "Stop run"); resume →
  `resumeRun` (202), `reopenRunStream`, the run and runs-list queries refetched; stop → `stop`; a resume's refusal a
  toast (`showError`). **Stop in progress** (S2): the button reads "Stopping…" and is disabled while the run runs and the POST is in
  flight or the stream's `stop` is `requested` or `stopping` (a run that ended is not stopping); a `role=status` named "Stop" reads "Stop sent.
  Waiting for the run to confirm.", then the route's own words (`TalkReply.text`, or the error's), and, after a
  failure (`ok: false`, 504 or any other), a "Retry stop" button; it is hidden while the stream's `stop` is `requested` or `stopping`
  (the card has the steps), and dropped when the stream's `stop` goes from a state to none (a resume, here or
  elsewhere) or the thread shows a `resumed` divider after the stop was sent. **Resume in progress**: "Resuming…" (disabled) from the confirmation until the thread holds a
  `run` divider with `run: resumed` whose seq is above the stream's last seq at the click (a divider from an earlier
  resume does not end it); a resume `resumeRun` refuses (a non-2xx) ends it with a toast, and so does a resume refused **after its 202**
  (`run.resume.refused`, or the process dying before `run.resume`): the wait ends when the stream reports the run not
  running with a `run`/`end` event after the seq at the click (`runSeq`), or the thread holds a notice marked `run: refused`
  (the server's fold of `run.resume.refused`; matched on the mark, never the words) after it; a toast then shows
  the run's words (the notice's), else "The run did not resume." (a process dying before `run.resume` leaves no
  notice, so the state ends it). **Launching** (L3): while
  `isLaunching`, the title is the question this browser launched (`useLaunchedQuestion`), else "Launching run <id>", the pill reads
  "Launching"; while the run has `neverStarted`, the map is replaced by `Launching`. A run that is no longer
  running and never started keeps `Launching` with "The run's process ended before it started." (`role=alert`; a
  refused launch shows its own error instead) and its title is the question or the run id. A run the first fetch
  did not know yet (a 404 ahead of its ledger) reads "Loading the run…" while its stream is open, and the stream's
  launch stands in for the missing summary (`useRunSummary`). The sidebar's open-run entry (and a listed run with
  `launching`) reads "Launching" instead of the state. "Commands" (its ⌘K hint, `aria-keyshortcuts`; the word visible
  from `xl`) opens the palette.
- The palette (`CommandPalette`, row P) with the page's groups: "Run" ("Ask status" while running: `status({question:
  ''})`, the reply a toast; "Stop run" while running and "Resume run" when `resumable`, each the top bar's own
  confirmation; "Open report v<n>" per version, latest first: `window.open(reportFileUrl(.., 'report.html'),
  '_blank', 'noopener,noreferrer')`), "Agents" (every unit, the overseer included, named "<instance> <definition> ·
  <status>": `?unit=<instance>`), "Steer" ("Steer <instance>…" for each unit whose `can_steer` while the run runs:
  `useSteerDraft.put(instance, '')` and `?unit=`, so the steer box takes focus); and, while the run runs,
  `onCommand`: a "/" text typed in the palette runs through `runCommand` as the box's does, its hints in the dock;
  a text that is no command ("/", "/tmp/x") reads "<text> is not a command." with the commands, never silently.
  Search keywords: Ask status `/status`, Stop run `/stop`, Steer `/steer`, a report `report.html`, an agent its
  definition.
- `RunMap({run, units, selected, onSelect(id | null), asker, beside})`: `AgentMap` ("Team map", top to bottom) over
  `treeOf(units, attended, asker)` (the top unit marked root when a person attends; the unit named `asker`, the
  sender of `openQuery` while the run runs, marked `attention`): units of kind `unit` and `colead` (a co-lead
  under its holder, its `parent`), sublabel `withHarness(definition · model, runtime)` (the model absent at a starting seat: `withHarness(definition, runtime)`) (the card's tooltip; a link node's: `withHarness(coder, runtime) · toolkit`, the harness only beside a coder), status, `since`, cost,
  "stopped by X"; the overseer (kind `overseer`) a small chip at the map's top left, region "Overseer" (its
  `StatusDot`, name, cost, one button opening its session, `aria-pressed` when open; what it does on hover); the
  status legend (list "Status legend") with only the states the tree holds, each "<State> <count>"; a banner for a
  run not running (`role="status"`, the summary's `error` appended; two lines shown, the whole text on hover),
  centred in the room beside the chip. `beside` (a panel stands in the next pane) goes to `AgentMap`'s fit.
- `Launching({runId, running})` (run/Launching.tsx; row L3), region "Launch", in place of the map while the run has not started: the
  `launch` event's checks as list items named by the check (result and note), "<passed> of <total> checks passed"
  once summed, a refused launch's error as `role=alert`; at `started` the stream hook refetches the run and the runs
  list and the map shows. `Stopping({runId, running})` (run/Stopping.tsx; row S2), region "Stopping", over the map from the
  stream's `stop`, at most `min(24rem, 60%)` high with its list scrolling inside: each step as a list item (its time,
  its words, "+<elapsed>" from the request), "Stopping · <elapsed>" while the run closes, "Stopped at <time>" once it
  ended (collapsed: the steps behind the "Show steps" disclosure), "The run ended at <time>" when the run ended
  while the stop still closed (no live timer), and likewise when the server's stop state is `ended` (the run ended
  another way: a failure or a finish the stop met; the `ended` step's text is the end's error); nothing before a
  stop or after `cleared`.
- Selection is the URL's `?unit=<instance>` (a node, the overseer chip) or `?link=<id>` (a coding link's node): the
  panel in a `FloatingPanel`, keyed on the selection (focus returns to the node that opened the current panel; the
  frame remounts across a resize over 1280px, a residual) in
  `PanelSplit id="run"` (map | panel | dock; region "Session <instance>", header its `StatusDot` and name; one at a
  time; an instance the run does not hold yet reads "No unit named X in this run yet."). The panel area renders what
  the selection chooses (`RunView`'s `panel`: a link's panel takes its own branch there). Closing (the control, Escape,
  the selected node or the overseer chip again, the empty map, Back) clears the selection. **History** (module ui_launch_nav row N3): opening
  from no selection pushes one entry marked `state.panel`, choosing another unit replaces it, closing goes back one
  entry (`navigate(-1)`) when the entry was pushed, else replaces the URL without `unit` (a panel opened by a link
  closes in place); the palette's Agents item and a typed `/steer` follow the same rule (`select(id | null)`). Below `xl` the open panel
  covers the dock: a palette command whose hint belongs to the dock, and words it hands over (a "/" text naming no
  command), close the panel first, so the dock shows them.
- A coding link (row K3 of ui_launch_nav; user report 4) is one node: `treeOf(units, attended, asker, links = [])` adds
  `link:<id>` (`linkNodeId`), labelled "link <n> · <tool>" (`linkLabel`), with an edge from its holder, its
  status (`LINK_COLOUR` maps coding / checking / reviewing to working, committed / closed to filed, stopped, failed;
  the card and the node's name say the link's own word, `MapNode.linkStatus`), its coder and toolkit as the tooltip
  and its spend; a co-lead whose `UnitUpdate.link` names a link held hangs from that node, never from its holder
  (its `parent` stays the holder, as production records it). The card is dashed with a pipeline icon
  (`DEFINITION_ICON.link`); the legend counts units only. `RunMap`'s `links` come from `runs[id].links`.
- A holder of two or more coding links (small_defects row 2; step 7's ten links under one holder drew every node too
  small to read) shows them as one group node: `treeOf(units, attended, asker, links, expanded = new Set())` adds
  `links:<holder>` (`linkGroupId`), labelled "<n> coding links", its second line and tooltip the links' states with
  counts in the order committed, closed, stopped, failed, coding, checking, reviewing ("9 committed, 1 closed", its
  `linkStatus`, so its name reads "<n> coding links, <states>"), its spend the sum of the links' `cost_usd`, its colour
  the most active link's (working, then failed, then stopped, then filed), dashed with the pipeline icon, an edge
  from its holder. Folded (the holder not in `expanded`), its links and the co-leads naming them are not drawn;
  expanded, each link hangs from the group and its co-lead from the link. `RunMap` keeps the expanded holders: a
  click (or Enter/Space) on the group toggles it and opens no panel; a selection that lands inside a folded group (a
  link through `?link=`, its co-lead through the inspector or palette; `groupHolding(selected, units, links)`)
  expands it once, and a click folds it again. The legend counts the run's units, those a folded group hides
  included. A holder of one link keeps its link node. Layout stays `layoutGraph`'s dagre, top to bottom.
- Selection is the URL's `?unit=<instance>` (a node, the overseer chip): the unit's session floats over the map in
  a `FloatingPanel` (region "Session <instance>", header its `StatusDot` and name, "Close session" and Escape clear
  the selection; one at a time; an instance the run does not hold yet reads "No unit named X in this run yet.").
- `SessionPanel({runId, unit, running})`, keyed by instance: the unit inspector inside the panel (row I; the
  Figma / tldraw inspector). `useSession` (the shell invalidates it on that unit's `activity`). Header: the name
  (h2), its `StatusPill` ("stopped by X" when so), "for <duration>" (`durationSince(unit.since, useNow(5_000))`; none
  for a stopped unit, whose `since` may be the last working row's when the run reads dead), the session's
  `cost_usd` (the unit's until it loads), the member and the model id (`model · model_id`, whichever exist; row M2); Details lists
  Definition, Model (`withHarness(provider · model_id, runtime)`; "not recorded" with ` · <harness>` after it when the model id is unrecorded; no row of its own for the runtime), Member (`model`), Parent, Instance, Turns. Tabs (shadcn `tabs`, controlled; Activity stays mounted
  behind the others, `hidden` while they show, so its opened calls and the reader's place survive a switch; Brief
  and Details mount when shown; one visible `tabpanel` at a time): "Activity" (default), "Brief", "Details". The body of each scrolls;
  header, tab list and steer box stay. **Activity**: each turn (a region "Turn <id>" under a thin divider with its
  id) and its entries in order, except `system` and the task texts: a task (a `user` entry with a `brief`, row SV)
  is one line, button "Brief received", opening the Brief tab on that task; another `user` entry "Received" with
  its text (its own scroll past a few lines); `assistant` through `Segments`; `tool_call` a collapsed row (Radix
  `Collapsible`, `aria-expanded`) named by its `title` (the toolkit tool's own name), else its `name`, opening on
  the full tool name (when the title differs), the arguments (JSON) and the `tool_result` of its `call_id` in the
  same turn ("failed" and the result headed "Error" when `is_error`; "no result yet" without one); a result with
  no call drawn on its own ("Result of <title or name>"). After the turns, when the human sent the unit steers
  (`unit.steers`, row H5: from the stream, so they survive switching panels and reloading), a region "What you
  sent" lists them in the order sent, each with "You sent <time ago>" (a steer) or "You told the team <time ago>"
  (`kind` `announcement`: the agent's copy of an announcement, module announce), its text as one element, and its state:
  "Queued: delivered at the agent's next step", "Delivered in turn <turn>" or "Not delivered: <reason>", with the
  time of that state (`relativeAgo`, the exact time on hover); it shows also with no turns yet. The steer box's
  own reply line is unchanged. The loading, error and "No turns yet" states live here;
  new entries scroll it to the end while the reader is there (within 24 px), never while they scrolled up; the
  place is kept while the tab is hidden and restored when it shows (a block-bodied layout effect setting the
  scroller's own `scrollTop`, so no ancestor such as the map's box moves). **Brief**: one task (the one a "Brief received" line opened, else the latest; a tab
  chosen by hand shows the latest), "Received in turn <id>", its `brief` through `Segments` (as its receiver read
  it, main's call C-3); button "Show raw" (`aria-pressed`) shows the received text as sent (its `segments`,
  preformatted); "No brief yet" without a task. **Details**: a list of Definition, Parent ("none"), Instance and
  Turns (each id with its task receipt), then the latest `system` entry as a collapsed "System prompt".
  **The unit's box** at the foot (module announce, the user's ruling 2026-12-17: "replies in each agent's window").
  `SessionPanel({runId, unit, running, question?, focus?})`: `question` is the unit's entry awaiting the human that
  the box answers (`questionOf(entries, instance, addressed)` in Dock.tsx: the entry a Reply addressed while it still
  awaits, else the unit's latest with a query id; the page passes none while the run is not running); `focus`
  changes when a Reply opened or addressed this panel, and the box takes the focus. With a `question`: textbox and
  button "Answer <instance>", placeholder "Answer <instance>'s question…" or "Reply to <instance>'s report…", the
  line under it "Enter answers <instance>'s question" or "Enter replies to <instance>'s report v<n>", a waiting
  border; Enter posts `answer({query_id, text})`. Words answer only the question they were begun for (`typedFor`:
  the question open when the box went from empty to typed; none for words begun with no question open or placed by
  a `/steer`): otherwise the words stay, nothing is sent, and the status line says "<instance> asked a new question
  while you typed. Read it, then press Enter again to answer it." ("asked a question" when the words were begun for
  none; "filed a [new] report … reply to it" for a report); the next Enter answers the one open now. Without one: textbox and
  button "Steer <instance>", enabled only when the run is running and the
  unit's `can_steer`, else disabled with the reason as placeholder; posts `steer({to, text})`. The server's reply
  text, ok or refused (a refusal's `errorText`), shown under the box (`role="status"`, refused in the destructive
  colour, the new-question line in the waiting colour), never a toast and never in the thread; cleared at the next send; the box emptied only when the server
  took it (`ok`) and still holds what was sent. It takes a draft `useSteerDraft` holds for its instance (at mount,
  and whenever one is put, added after the words it holds), focused; words not sent go back to the store when the
  box unmounts (the panel closed, another unit opened), so they come back with the unit.
- `Dock({run, entries, units, onStop, onSteer, onReply})`: `<aside>` holding region "Conversation", always there, never
  tabbed. The thread, in the store's seq order, each entry's wrapper carrying `data-entry`: question (sender, "waiting for you" when `open`), report (its
  version, an "Open" link to its `report.html`), reply (its `source`: "via Telegram", "via this page", "via the
  terminal"; the query it answers), notice, text through `Segments`; a `run` entry is a divider (`role="separator"`
  named "Run started|resumed|finished|stopped|failed at <time>"); every entry whose `command` is `steer` is left out
  (the steer and its reply belong to the unit). The human's announcement (a notice, sender `human`, `command`
  `announce`) is drawn as the human's words, a bubble like a reply, its header "to the team" and its source ("via
  Telegram", "via this page", "via the terminal"). Every entry awaiting the human (`awaitsHuman`: `open`, not the
  launch ping) is drawn where it stands with the waiting emphasis: border `status-waiting`, a `status-waiting-bg`
  tint, "waiting for you"; while the run runs, one with a `query_id` carries a button "Reply" named "Reply to
  <sender>": `onReply(entry)`, the page opening `?unit=<sender>` with that panel's box focused and addressed to the
  entry (module announce). The one message box stays at the dock's foot, never moved or remounted. While the run
  runs and `openQuery(entries)` holds an entry (`waiting`: the latest question or report with `open` true and a
  `query_id`, never the launch ping; the chip addresses this one only), that entry's element in the thread is watched by one
  `IntersectionObserver` (root: the thread's scroller; the last record of a call decides), made anew when
  `waiting.seq` changes, its view reset to "in view"; reported out of view, a chip directly above the box, button
  "<sender> asks · jump" or "<sender> filed a report · jump" (sender "the root" when none), scrolls the entry into
  view (`scrollIntoView`) and moves focus to the entry's Reply (not scrolling it); in view, no chip. The chip holds no link:
  a report's "Open" link stays on its entry.
- The message box tells the team (module announce, the user's ruling 2026-12-17: "make them all announce"):
  textbox "Message" and button "Send" (Enter sends, Shift+Enter a newline), placeholder "Tell the team… (/ for
  commands)", its line "Enter tells every agent of the team · / for commands · ⌘K". Plain text, a question open or
  not, is announced (`announce({text})`) to every live agent; it answers nothing (an answer is written in the asker's
  panel, through its Reply). "/" typed into the empty box opens
  the palette holding "/" (`usePalette.setOpen(true, '/')`), not inserted in the box: the command typed on lands in
  the palette, whose first item runs it (call C-1); erasing that "/" closes the palette and focus returns to the box.
  A command sent from the box, or the palette's "Run <text>", goes through one handler, `runCommand`
  (`run/command.ts`); the hint line is the page's (`Dock`'s `hint`/`onHint`), so both answer under the box. The
  palette's "Send <text>" (a "/" text naming no command) is announced as the box announces (`handed`). On Send: `/status [question]` asks (the reply a toast); `/stop` opens the page's stop
  confirmation; `/steer <agent> [text]` puts the text in `useSteerDraft` and opens `?unit=<agent>`, unsent, the box
  emptied; an agent the run does not hold → "No agent named <x> in this run. Press ⌘K to pick one."; another
  `/word` → "Unknown command /<word>." naming the commands; each hint inline under the box (`role="status"`,
  cleared by the next keystroke), nothing sent. One request at a time; the box is emptied only when the server took
  the request (`ok`) and still holds what was sent, so a refused or failed text stays. A run not running: the box
  disabled, its placeholder the read-only text.
- `awaitsHuman(entry)`, `waitingCount(entries)` (Dock.tsx): an entry waiting for the human (question or report,
  `open` true, not the launch ping) and their count, what `layout/Attention` reads from the open run's stream.
  `questionOf(entries, instance, addressed?)`: the entry `instance`'s panel box answers (above).
- `notify.ts`: `showReply(reply)` (an error toast when `ok` is false), `showError(error)` (`errorText`),
  `REPORT_FILES`, `reportFileUrl(runId, version, file)`, `clock(iso)`, `dateTime(iso)`.
- `common/FloatingPanel({label, title, closeLabel, backTo?, waiting?, onClose, children})`: the frame of the panel of the
  selected agent or seat: a region named `label` (a card filling its pane), a header with `title` and the control that
  closes it. From `xl` that control is named `closeLabel` and reads "Close" beside its ×; below `xl` (the panel stands in
  the dock's place) with `backTo` it reads "← <backTo>" and is named "Back to <backTo lower-cased>", with `waiting` (> 0)
  shown as a count and appended to the name (", <n> needs you") (row N1): the run page passes "Conversation" and the
  thread's `waitingCount`, the design page "Request". Escape (a window keydown, bubbling) closes it unless a Radix layer
  above already used the key (`defaultPrevented`); in a text field of the panel holding words, Escape leaves the field
  and a second closes. It remembers the element focused when it mounted (the node that opened it) and, unmounting with
  focus lost to the body, focuses it again if it is still in the document (row N4). While it is mounted the sidebar
  folds. `useWide()` is whether the window is `xl` (1280px) wide.
- `common/PanelSplit({id, map, panel, dock})` (row P1, main's ruling option 1; `components/ui/resizable.tsx` is shadcn's
  `resizable` over react-resizable-panels 4): the work area's one split. The `map` is always the group's first pane (one
  element: opening a panel never remounts it). With a `panel` (a `FloatingPanel`, or null) from `xl` a second pane holds
  it, drawn as a card, behind a handle (`role=separator`, "Resize agent panel", focusable, moved by the arrow keys; the
  panel 28–62% of the two, 42% by default, the map at least 30%); the layout is saved per browser (`useDefaultLayout`,
  localStorage key `auto_research.split.<id>`, user input only) and restored when the panel opens. Below `xl` the panel
  is a 360px `aside` in the dock's place and the dock (`dock`: a fixed-width `aside`, outside the group) is not drawn,
  kept mounted under `hidden` so what was typed in it stays (report 6: the dock showed through a panel laid over it).
- `run/command.ts` `runCommand(text, {units, status(question), stop(), steer(agent, words), hint(text)}) → boolean`
  (false: not a command, nothing done), `COMMAND_WORDS`.
- `common/CommandPalette({groups, onCommand?})`, `PaletteGroup {heading, items: PaletteItem[]}`, `PaletteItem {id (React's
  key and cmdk's value, so two equal labels stay two items), label, detail?, keywords?, icon?, disabled?,
  onSelect()}` (found by its id, label, detail and keywords): shadcn's `CommandDialog`
  (cmdk), non-modal (`modal={false}`: no overlay, the page stays in the accessibility tree, so the box a "/" came
  from is still read; outside a click or focus closes it), named "Commands", the cmdk input its combobox. Open while
  `usePalette.open`; ⌘K / Ctrl+K (a window keydown) toggles it, except while an alertdialog (a confirmation)
  holds the page; Escape closes it; it opens with the caret after its
  text (Radix would select it); on close focus returns where it was unless the chosen item put it somewhere (an
  inspector's steer box, a confirmation). After the page's groups (empty ones not drawn) it adds "View" ("Light
  theme", "Dark theme", "Collapse sidebar" or "Expand sidebar" from `useSidebarChoice`) and "Go" ("New run" →
  `/new`). With `onCommand` and a text starting with "/": a first group "Command" holding "Run <text>", which the
  filter scores above every match (so it is shown, counted, first and selected); choosing it closes the palette and
  calls `onCommand(text)`. A palette opened with "/" whose text becomes empty closes. One per page (RunPage,
  NewRunPage).
- `store/sidebar.ts` `useSidebarChoice {open: boolean | null, setOpen(open)}` (localStorage `SIDEBAR_KEY`
  "auto_research.sidebar", "open" | "closed"; null: no choice yet), `sidebarOpen(choice)` (the choice, else
  `matchMedia(WIDE)`, 1280px): the palette's item reads it, row C's sidebar draws from it.
- `store/palette.ts` `usePalette {open, text, setOpen(open, text = ''), setText}` (the text emptied on every
  open/close but the one given); `store/steerDraft.ts` `useSteerDraft {drafts, put(instance,
  text), take(instance) → text ('' when none)}`.
- `layout/Attention.tsx`: `useWaiting(openRun) → {of(run), total}` (the open run's count from its stream once it
  told anything, 0 unless it runs; every other run's the list's `waiting`; an open run the list does not hold yet
  counts too); `Attention({openRun})`, rendered by `AppShell`, keeps `document.title` "(n) auto_research", else
  "auto_research"; the sidebar's run entries show "needs you" from `useWaiting`.
Run-view names (plan §4b, as built): region "Team map", region "Overseer", region "Session <instance>" (the
floating panel) with heading <instance>, tabs "Activity", "Brief", "Details", tool-call buttons
(`aria-expanded`), "Brief received", "Show raw" (`aria-pressed`), "System prompt" (`aria-expanded`), "Steer
<instance>" (textbox and button) with its reply `role="status"`, and "Close session"; region "Conversation" with button "<sender> asks · jump" or "<sender> filed a report · jump" (while the open entry is out of view), textbox "Message", button "Send", separators
"Run <state> at <time>", an inline hint `role="status"`; top bar buttons "Report v<n>" (menuitems
"report.html|pdf|tex"), "Resume", "Stop", "Commands"; dialog "Commands" (combobox, options "Run <text>", "Ask
status", "Stop run", "Resume run", "Open report v<n>", "<instance> …", "Steer <instance>…", "Light theme", "Dark
theme", "Collapse sidebar" / "Expand sidebar", "New run"; on the new-run page "<seat> <definition>", "Check",
"Launch"); alertdialogs "Stop this run?" ("Stop run", "Cancel") and
"Resume this run?" ("Resume", "Cancel"). No "Conversation" tab, no "Status" or "Stop" chip on the box.

## Dependencies

- **Contract C** (the UI server's HTTP API, master plan §5): every path in `api/client.ts` and `api/events.ts`;
  shapes from `src/types/api.ts`.
- **Contract D** (the theme, `ui/theme/theme.css`, imported once by `src/index.css`): variables in shadcn's
  naming (light, and `.dark`), plus `--status-<value>[-fg|-bg]` for `not_started | working | waiting | filed |
  failed | stopped`, `--box-<kind>[-bg]` for `evidence | choice | fixed | paper`, `--canvas[-dot]`,
  `--animate-status-pulse`, the fonts, each mapped to a Tailwind colour by its `@theme inline`. No file here
  defines a colour (shadcn's copied components keep their own `bg-black/50` overlay and `text-white` on
  destructive).
- **Packages** (`package.json`, locked by `package-lock.json`): react / react-dom 19.3.1, react-router 8.5.3,
  @tanstack/react-query 5.108.6, zustand 5.1.0, @xyflow/react 13.0.3, @dagrejs/dagre 3.1.4, streamdown 2.8.1,
  radix-ui 1.8.3, cmdk 1.1.1 (shadcn's command), class-variance-authority 0.7.1, clsx 2.1.1, tailwind-merge 3.7.3, lucide-react 1.88.0, sonner
  2.0.8, @fontsource-variable/inter and /jetbrains-mono 5.3.1; build:
  vite 8.4.1, @vitejs/plugin-react 6.3.1, tailwindcss and @tailwindcss/vite 4.3.5, tw-animate-css 1.4.0, shadcn
  4.24.1 (CLI, and its `tailwind.css` variants), typescript 7.0.2; tests: vitest 5.1.2, jsdom 31, msw 3.0.9,
  eventsource 5.1.7, Testing Library; types: json-schema-to-typescript 16.0.0. @rjsf/core, @rjsf/shadcn, @rjsf/utils 6.11.1 and @cfworker/json-schema 4.1.8 (row D: the seat form and its validator).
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
| `Connection` | api/events.ts | `connecting \| live \| reconnecting \| ended \| failed \| closed` |
| `RunEvent` | api/events.ts | a named stream event with its `seq` |
| `StreamHandlers` | api/events.ts | `onEvent`, `onConnection` |
| `eventsUrl`, `connectRunEvents` | api/events.ts | the stream's URL; open it, get `close` |
| `queryKeys` | api/queries.ts | react-query keys |
| `useRuns` … `useDefaultTopology`, `useRun`, `useRunSummary`, `useSeatSchema`, `useModels` | api/queries.ts | react-query hooks; the open run's summary |
| `createQueryClient` | app.tsx | the app's query client |
| `useRunStream`, `reopenRunStream` | api/stream.ts | the open run's stream into the store; open it again |
| `Segment`, `BoxKind`, `UnitStatus`, `RunState`, `UnitKind`, `DesignCheck`, `DesignLaunch`, `isBox` | types/view.ts | names for parts of the contract types |
| `useTheme`, `applyTheme`, `Theme` | store/theme.ts | light or dark |
| `useRunView`, `RunViewState`, `RunViewStore`, `emptyRunView`, `resetRunViewStore`, `isLaunching` | store/runView.ts | live run views; whether the run is still launching |
| `useLaunched`, `resetLaunchedStore` | store/launched.ts | the question this browser launched, by run id |
| `Launching` | run/Launching.tsx | the launch's checks in place of the map |
| `Stopping` | run/Stopping.tsx | the stream's stop steps over the map |
| `useAuth` | store/auth.ts | signed-out flag |
| `AppShell` | layout/AppShell.tsx | sidebar and page; opens the stream |
| `SignInPage` | layout/SignInPage.tsx | shown after a 401 |
| `ErrorBoundary` | layout/ErrorBoundary.tsx | a page's drawing error, shown |
| `AgentMap`, `AgentMapProps`, `StatusNode`, `nodeName`, `panelView`, `READABLE_ZOOM`, `Box` | map/AgentMap.tsx | the map, its node, the view beside a panel |
| `layoutGraph`, `Placed`, `Direction`, `NODE_SIZE`, `RUN_NODE_SIZE`, `GHOST_SIZE` | map/layout.ts | dagre layout |
| `MapNode`, `MapEdge` | map/types.ts | the map's input |
| `Segments`, `segmentsMarkdown` | common/Segments.tsx | markdown with server-drawn boxes |
| `ValueBox`, `BOX_MEANING`, `boxSource` | common/ValueBox.tsx | one value box |
| `StatusDot`, `StatusPill`, `statusWords`, `statusVar` | common/StatusDot.tsx | a status as a dot or a pill |
| `dayOf`, `Day` | layout/AppShell.tsx | a run's sidebar group |
| `useSidebarChoice`, `SidebarChoice`, `readSidebarChoice`, `SIDEBAR_KEY` | store/sidebar.ts | the sidebar open or closed, as the person chose |
| `SidebarProvider`, `Sidebar`, `SidebarTrigger`, `SidebarMenuButton`, `useSidebar`, … | components/ui/sidebar.tsx | shadcn's sidebar, cut to the shell's use |
| `Toaster` | components/ui/sonner.tsx | notices |
| `Cost`, `formatCost` | common/Cost.tsx | dollars |
| `ConfirmPopover`, `ConfirmPopoverProps` | common/ConfirmPopover.tsx | a blocking confirmation |
| `AppProviders`, `AppRoutes` | app.tsx | providers; routes |
| `cn` | lib/utils.ts | class names, Tailwind conflicts resolved |
| `sourceHash` | vite.config.ts | the bundle's source hash (Freshness) |
| `NewRunPage` | design/NewRunPage.tsx | the new-run page, one draft per mount |
| `RequestPanel`, `SeatPanel`, `DuplicateDialog` | design/*.tsx | the request, the open seat (problems, form, Add child, Remove seat), the 409 dialog |
| `SeatForm`, `effectiveGrant`, `otherEditsSchema`, `COVERED_EDITS` | design/SeatForm.tsx | the hand-built seat form and "More fields"; the grant a seat runs with; the schema of the other edits; the edits the form covers |
| `Switch`, `Checkbox` | components/ui/{switch,checkbox}.tsx | shadcn's, the seat form's human edge and spawn list |
| `createDesignStore`, `DesignContext`, `useDesign`, `useDesignStore`, `DesignState`, `CheckState` | design/store.ts | the page's draft |
| `toRequest`, `RequestDraft`, `sendable`, `spawnOf`, `modelOf`, `problemSeat`, `teamMap`, `seatNodeId`, `freeName`, `addChild`, `removeSeat`, `childrenOf`, `replaceSeat` | design/team.ts | reads and edits of a topology |
| `CfworkerValidator`, `seatValidator` | design/validator.ts | RJSF's validator over @cfworker/json-schema |
| `RunPage`, `RunView` | run/RunPage.tsx | the run view, remounted per run |
| `RunMap`, `treeOf` | run/RunMap.tsx | the instance tree, overseer card, legend, banner |
| `SessionPanel` | run/SessionPanel.tsx | the unit inspector: header, Activity / Brief / Details, the unit's box (answers its open question, else steers) and its reply |
| `withHarness` | common/harness.ts | `text · harness`, the harness dropped when null or empty: the one join of a model or coder string and its harness |
| `LinkPanel`, `linkPanelLabel` | run/LinkPanel.tsx | a coding link's panel: Brief, Coder, CI, Review, Commit |
| `Tabs`, `TabsList`, `TabsTrigger`, `TabsContent`, `tabsListVariants` | components/ui/tabs.tsx | shadcn tabs (Radix) |
| `RunMap`, `treeOf`, `linkGroupId`, `groupHolding` | run/RunMap.tsx | the instance tree, link groups, overseer chip, legend, banner |
| `Dock`, `DockProps`, `openQuery`, `questionOf`, `awaitsHuman`, `waitingCount`, `LAUNCH_PING` | run/Dock.tsx | the run's dock: thread (the open entry marked waiting, its Reply), the jump chip, the message box (told to the team) and commands |
| `FloatingPanel`, `FloatingPanelProps`, `useWide` | common/FloatingPanel.tsx | a panel's frame: header, back or close control, Escape, focus back; `xl` or wider |
| `PanelSplit`, `PanelSplitProps` | common/PanelSplit.tsx | the map, the open panel and the dock: a resizable split from `xl`, the panel in the dock's place below |
| `usePalette`, `PaletteState` | store/palette.ts | whether the command palette is open, and its text |
| `useSidebarChoice`, `SidebarChoice`, `sidebarOpen`, `SIDEBAR_KEY`, `WIDE` | store/sidebar.ts | the person's sidebar choice, else the width's |
| `CommandPalette`, `CommandPaletteProps`, `PaletteGroup`, `PaletteItem` | common/CommandPalette.tsx | the ⌘K palette |
| `runCommand`, `CommandActions`, `COMMAND_WORDS` | run/command.ts | the run's typed commands, one handler for the box and the palette |
| `Command…`, `Dialog…` | components/ui/command.tsx, dialog.tsx | shadcn's command (cmdk) and dialog |
| `useSteerDraft`, `SteerDraftState` | store/steerDraft.ts | words waiting for a unit's steer box |
| `Attention`, `useWaiting`, `Waits`, `APP_TITLE` | layout/Attention.tsx | the title's count and each run's "needs you" |
| `showReply`, `showError`, `REPORT_FILES`, `reportFileUrl`, `clock`, `dateTime` | run/notify.ts | notices, report links, local times |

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
- 2026-12-07 — Row F2: the contract synced (types from the server's OpenAPI file: `RunSummary.id`, `plain` and
  `box` segments with `locator`, `UnitUpdate`, `RunUpdate`, `Activity`; `seatSchema`, `models`, the design
  run-topology path); ui/theme/theme.css imported (the fallback deleted) with the bundled fonts; the mockup's
  shell (no top bar; sidebar grouped by day with the open run's live state, "listening" and "Reconnecting…", the
  server address and the light/dark switch), its ValueBox (tooltip, a paper box's locator) and its map look;
  sonner's Toaster; `layoutGraph`/`AgentMap` direction (TB | LR); a finished run's terminal `end` event closes
  the stream for good (`ended`).
- 2026-12-07 — Row F2 review (`logs/dev/reviews/ui_web_F2.md`) and addendum: a terminal `error {reason}` closes
  the stream for good and shows its reason on the run; `reopenRunStream`; the open run's entry before the list
  holds it; "Reconnecting…"/"Disconnected" as `role="status"`; the system theme followed until one is chosen; one
  tooltip provider per text; `AgentMap`'s `live`.
- 2026-12-07 — Row R (the run view) built on the mockup's run page: header with Report menu, Resume and Stop
  behind confirmations; the instance tree left to right with the overseer card and legend; the session panel
  with tool calls opening on their results and "Steer <unit>"; the conversation with one message box answering
  the latest open entry and the /status, /steer, /stop commands. Review (`logs/dev/reviews/ui_web_R.md`) fixed:
  the page remounted per run (typed words were sent to another run), the session keyed by unit, the resume toast
  says "Resume started", the answer's target named beside Send.
- 2026-12-07 — Rows F3 and F4: a stream that ended keeps watching and opens one fresh stream when a list fetched
  after the end shows the run running (ui_server S2b F1); the theme drawn before first paint by
  `public/theme-init.js` (main's ruling F2-b).
- 2026-12-07 — Rows F3/F4 review (`logs/dev/reviews/ui_web_F3.md`): the watch orders by update counts, not the
  clock; `THEME_KEY` shared with the head script (a
  test); the system-theme listener falls back to `addListener` (Safari before 14).
- 2026-12-07 — Row D (the new-run page) built on the mockup's layout: Load (default, file, a past run's team and
  question, drill-down), Save, Check, Launch with the duplicate dialog; the team map with one "may spawn" box per
  seat; the request panel typed from `ResearchRequest`; the seat form RJSF over the server's seat schema, unwritten
  defaults, a uiSchema only; Add child, Remove seat, a rename carrying its children (main's ruling D3); RJSF's
  validator over @cfworker/json-schema. Review (`logs/dev/reviews/ui_web_D.md`) fixed: Launch posts exactly what was
  checked and stops when the draft changed during the check; stale answers dropped and tested; a cleared text stays
  text; object edits described against their template; undefined members absent in validation; seat files checked.
- 2026-12-07 — Row D: an emptied brief is sent and saved as `null` (main's ruling: the brief's schema says null for
  none and a blank one is refused); the form keeps `''`, so its text box stays (`team.sendable`).
- 2026-12-07 — Module close (coordinator): rows F, F2, F3, F4, D, R merged on `module-ui_web`; the tests'
  harness documented (Architecture, "Tests"); Vitest 127 passed, tsc and the build clean, pytest `test_ui_web` 5.
- 2026-12-07 — Row E1 of ui_e2e: the types generated from `ui/server/openapi.json` alone (`openapi.fixture.json`
  deleted), one type per component (a `$ref` kept alone); `Reply` -> `TalkReply`; the design routes' answers the
  runtime's models; `DesignCheck` / `DesignLaunch`; a guard that each component is one generated type; Vitest 127
  passed, tsc clean, the bundle rebuilt.
- 2026-12-07 — Row E2 of ui_e2e (the browser end to end): leaving a run page no longer fails to draw the next
  page (the session's and conversation's scroll effects returned Chromium's `scrollIntoView` Promise as their
  cleanup: "destroy_ is not a function"); a launch answered 500 refetches the runs list at once (main's
  ruling F2); a Vitest test each; the bundle rebuilt.
- 2026-12-07 — Module ui_e2e ruling R1: the browser test of F2's refetch removed (it could not fail: the run appears at the 10 s poll); the Vitest test is its guard.
- 2026-12-07 — Row E3 of ui_e2e (the look pass, shots in `logs/dev/ui-look/`): the real UI brought to the mockup's
  polish, styling only (names, roles, data attributes, routes and calls unchanged): the seat form on the app's type
  scale (`.seat-form`); map cards with the definition's icon, the root marker and a design seat's summary, the problem
  badge on the corner, the fit's margin in pixels (it was 0); `RunStatePill` in the run header and the duplicate
  dialog, the run id cut to its head; the legend capitalised and stacked with the overseer card; the problems'
  pointer whole; the conversation's empty state centred and its read-only composer a quiet strip; a long brief and a
  long banner bounded; the confirmation a compact card with a destructive stop; the sign-in page with the app's mark;
  narrower panes below 1280px.
- 2026-12-07 — Row E3 review (`logs/dev/reviews/ui_e2e_E3.md`) fixed: the red badges keep `primary-foreground`
  (white on red in light, dark on red in dark: 4.5:1 or better in both); the confirmation's width
  (`data-[size=default]:sm:max-w-sm`); a seat's summary line at full muted contrast; the fit's margin per side,
  clear of the overlays; a pointer wraps after a slash; a received brief wraps long paths; the session pill
  capitalised; the seat panel's line with its definition's icon; `treeOf`'s root flag tested (`run/treeOf.test.ts`).
- 2026-12-07 — Row E3b of ui_e2e: notices at top-centre (the mockup's bottom-left covered the overseer card and legend);
  the duplicate dialog reads "Started 5 minutes ago" (`common/relativeTime.ts`, `now` a parameter; no line without a
  `started`); the report page's provenance "Produced by" cell wraps (see `src/auto_research/report/DOCS.md`).
- 2026-12-07 — Module ui_e2e row E4: the accepted gaps against the mockup listed under Architecture.
- 2026-12-08 — Row LV6b-P (module ui_e2e): the launch ping shown read-only (`LAUNCH_PING`, `openQuery` skips it); the residual that a run's page shows its run id where the question goes until `run.start`.
- 2026-12-08 — Row LV6b (module ui_e2e): the live blue cell `tests/test_live_blue_ui.py` named beside the launch-ping rules.
- 2026-12-08 — Row SV of module ui_attention: the server's new types (`RunListItem`, `UnitSession`,
  `UnitSessionTurn`, `UnitSessionEntry`; `UnitUpdate.since`; `ConversationEntry.run`, `.command`, `.to`) and the
  imports moved to them (`SessionView`, `SessionEntry`, `SessionTurn` are no longer in `types/api.ts`);
  `scripts/gen-types.mjs` keeps a field named `title`.
- 2026-12-08 — Module ui_attention row A ("two levels, two places"): the run page is a top bar (with "Commands",
  ⌘K), the map and the dock; the dock is the thread, region "Conversation", never tabbed (`run/ConversationPanel.tsx`
  → `run/Dock.tsx`); an open question or report pins region "Needs you" holding the one message box; `run`
  entries as dividers, steer lines out of the thread, the Status/Stop chips gone; "/" opens the palette store, a
  typed `/steer` opens the agent's inspector with its words (`store/steerDraft.ts`), hints inline; the session
  floats over the map in `common/FloatingPanel` (Escape closes it); "needs you" on the asking node, each run's
  sidebar entry and the title's count (`layout/Attention.tsx`); `tests/test_live_blue_ui.py::_conversation` no
  longer clicks the tab.
- 2026-12-08 — Row A review (`logs/dev/reviews/ui_attention_A.md`) fixed: words typed for one question never answer
  its replacement (a hint first); Escape in the steer box holding words leaves the box first, and words not sent
  come back with the unit; a `/steer` into an open inspector adds its words; the "/" the palette took disarmed by a
  key that types nothing or a paste; `/steer` names checked with `Object.hasOwn`; tests F1–F8 added after the code;
  `src/test/setup.ts` resets `useSteerDraft` between tests.
- 2026-12-08 — Row I (module ui_attention): `SessionPanel` rebuilt into the unit inspector: header with the time in
  state (none when stopped), tabs Activity (humanized: system prompt and task texts out, tool calls collapsed under
  their short title, "Brief received" opening Brief), Brief (rendered, "Show raw"), Details (definition, parent,
  instance, turns, system prompt collapsed); the steer reply under its box (`role="status"`), no toast; shadcn
  `tabs` added (the CLI's `cn` package declined, as row F did: `cn` comes from `lib/utils`).
- 2026-12-08 — Row I review (`logs/dev/reviews/ui_attention_I.md`) fixed: Activity kept mounted behind the other
  tabs (opened calls and the reading place survive a switch, F3); new entries no longer pull a reader who scrolled
  up (F4); the clock every 5 s (F8); tests for a stopped unit's missing time (F1) and a call staying open (F3).
- 2026-12-08 — Module ui_attention row P: the ⌘K command palette (`common/CommandPalette.tsx` on shadcn's
  `command` (cmdk 1.1.1) and `dialog`, non-modal so the page stays readable): the run page's "Run", "Agents" and
  "Steer" groups, the new-run page's "Seats" and "Team" (Check, Launch), and everywhere "View" (theme, sidebar) and
  "Go" (New run); "/" in the empty box opens it holding "/", its "Run <text>" item runs the box's own handler
  (`run/command.ts` `runCommand`, factored out of `Dock`; the hint line lifted to the page), erasing the "/" goes
  back to the box (call C-1; the box's "/"-rearm logic removed); `store/sidebar.ts`; `usePalette` holds its text;
  `src/test/setup.ts` resets the palette's text and the sidebar choice; tests P7–P9 added after the code.
- 2026-12-08 — Row P review (`logs/dev/reviews/ui_attention_P.md`) fixed: a palette "Run <text>" that is no command
  says so under the box (F1); ⌘K waits while a confirmation is open (F3); cmdk's value is the item's id, so equal
  labels stay two items (F4); tests P10–P13 and P3's exact `noopener,noreferrer` added after the code (F6); DOCS
  names the items' keywords (F7).
- 2026-12-08 — Row C of module ui_attention: a run's unit a compact card (time in state, definition and model in a
  tooltip, "needs you" in place of the "you" chip; `RUN_NODE_SIZE`); the legend lists only held states; the overseer
  a chip at the map's top left, the banner beside it; the fit leaves room for an open floating panel down to a
  readable zoom (`rightInset`, `fitPadding`, call C-2); the sidebar on shadcn's `Sidebar` collapsing to an icon rail,
  the choice in localStorage (`store/sidebar.ts`), collapsed below 1280px with none (main's ruling 5); `AgentMap.test`
  F5 edited (no definition or model on a run card); tests C1–C5 and `fitPadding.test.ts`.
- 2026-12-08 — Row C review (`logs/dev/reviews/ui_attention_C.md`) fixed: a node chosen by keyboard closes its
  tooltip (the first Escape closes the inspector); the time in state ticks each second in its first minute; hover
  keeps the needs-you halo; the rail's list scrolls without a scrollbar and its day labels hide; tests in
  `map/CanvasReview.test.tsx` added after the code (keyboard Escape, the overseer chip, the rail's state and names,
  the breakpoint followed, a stored choice winning).
- 2026-12-08 — Module ui_attention row D: the design view's two levels: the dock holds region "Request" then
  "Problems", never tabbed with a seat; a seat opens in the floating inspector over the map ("Close seat",
  Escape); the seat form hand-built (`design/SeatForm.tsx`, shadcn `switch` and `checkbox` added) with one help line
  per control, "More fields" keeping RJSF for the other edits only (main's ruling 4), its union branches named, which
  closes the accepted gap "<Field> option 1".
- 2026-12-08 — Row D review (`logs/dev/reviews/ui_attention_D.md`): a test that a seat holding a whole `reach`
  edit keeps it with "More fields" open and that a field written there joins the edits (finding 5, added after
  the code); out-of-range caps are left to the server's check (the browser judges nothing), a definition change
  keeps the seat's edits (the check refuses a stale pairing), `human` absent reads false (the schema's default).
- 2026-12-08 — Module ui_attention close (coordinator): rows SV, A, I, P, C, D merged; `store/sidebar.ts` joins rows C
  and P (`WIDE` the one breakpoint); `common/relativeTime.ts` `durationSince`/`useNow`; `PANEL_INSET` in
  `common/FloatingPanel` (both maps leave room for the open panel); Escape typed in a field outside the panel holding
  words is the field's; steer drafts keyed by run and unit (`draftKey`); a steer naming no unit the run holds stays in
  the thread; the empty state when the thread holds only dividers (module review `logs/dev/reviews/ui_attention.md`);
  look shots by `scripts/ui_look.py` in `logs/dev/ui-look/ui_attention-{before,after}-*/`.
- 2026-12-08 — Main's finding on the look shots: with the inspector open the map's nodes sat under it at zoom 0.7.
  `panelView` replaces `fitPadding`: the graph fits the room left of the panel when it reads there (zoom ≥ 0.8), else
  0.8 with the selected node in that room; the sidebar folds while a panel is open (`folded`, never kept); below `xl`
  the panel covers the dock and the map keeps its width (`usePanelInset`). Tests first: `fitPadding.test.ts` rewritten
  for `panelView`, two Canvas tests (fold, open again), and the e2e watched test's check that every node lies clear of
  the inspector, inside the map, at zoom ≥ 0.8, at 1440 and 1024 (mutation-checked: no fold fails at 1440, no
  below-`xl` placement fails at 1024).
- 2026-12-08 — Main's ruling on "/" answers: only `/status`, `/stop`, `/steer` are commands (`run/command.ts`
  `COMMAND_NAMES`, `commandOf`); any other text starting with "/" is the answer, sent unchanged; the palette's item
  reads "Send <text>" for it and hands it to the dock (`Dock`'s `handed`).
- 2026-12-16 — Module ui_launch_nav, rows N1–N5 and P1 (web): the way back from an agent's panel. N1 `FloatingPanel`
  `backTo`/`waiting` ("Back to conversation, N needs you" below `xl`, "Close" from it); N2 `AgentMap.onSelect(id | null)`
  (the selected node again, the empty pane); N3 history (one pushed entry, replace on switching, back one on closing);
  N4 focus returns to the opener; N5 a notice's text may shrink in the dock (`min-w-0`). P1 (main's ruling option 1):
  `PanelSplit` and shadcn's `resizable` (react-resizable-panels 4.27: its `useDefaultLayout` keeps the width, not the
  v3 `autoSaveId`); the panel is a pane (a card) between the map and the dock from `xl` and takes the dock's place
  below, the dock not drawn (report 6); React Flow's `Panel` for the inspector, `PANEL_INSET` and `usePanelInset` are
  gone; `AgentMap.rightInset` became `beside`, `panelView`'s `inset` too (its tests moved to the narrower pane). Pinned
  tests at the default narrow width that click "Close session" or "Close seat" or look for the dock beside an open
  panel now run at 1440 (`viewport`). Test scaffold: `test/polyfills.ts` gives a ResizeObserver entry its boxes,
  user-event's pointer events their window (d3-zoom's mousedown on the pane) and a resize handle a rect out of every
  pointer's reach (jsdom has no layout, so every pointer would start a drag).
- 2026-12-16 — Rows M2, L3, S2 of ui_launch_nav: the stream handles `launch`, `link` and `stop` (store: `launch`, `links`,
  `stop`; `isLaunching`; `store/launched.ts`); `Launching` in place of the map while a run launches (title, pill
  and sidebar entry read Launching; the run and runs list refetched at `started`); `Stopping` over the map; Stop reads
  "Stopping…" with the route's outcome and "Retry stop"; Resume reads "Resuming…" until the thread's resumed divider;
  `SessionPanel` names the model id, provider, member and runtime. Types regenerated: `RunSummary` is `RunListItem`
  (the server dropped the name). Tests: `run/LaunchNav.test.tsx` (the rows), `run/StopResume.test.tsx` (a stop held by
  the stream, an earlier divider; mutation-checked).
- 2026-12-16 — Row K3 of ui_launch_nav: a coding link is one node on the run map (`treeOf` links, `link:<id>`, the co-lead
  hanging from it) with its panel `run/LinkPanel.tsx` (`?link=<id>`, in the same panel slot and history as a unit's session: Brief from the holder's `author_chain`, Coder from
  `useLinkActivity`, CI, Review, Commit; no steer box); `runs[id].links` and the `link` event (W2 owns the full row).
- 2026-12-16 — Review fixes of ui_launch_nav (web): a run that ended before it started stops "Launching" and says so
  (`neverStarted` / `isLaunching`); a resume refused after its 202 ends "Resuming…" (`runSeq`, the run's refusal
  notice); the stop button and the Stopping card hold only while the run runs, the card scrolls inside a bounded height and
  collapses once stopped, the stream's stop hides the route's failure text, and the local stop reply is dropped at a
  resume; below `xl` the dock-bound palette commands close the panel and the map's pane does not narrow
  (`data-beside`); the panel frame is keyed on its selection, the overseer chip closes its panel; the launched
  question lives in `sessionStorage`; a 404 ahead of a launching run's ledger shows loading, then the launch;
  the setup clears the saved split layouts; narrow-width tests added.
- 2026-12-17 — Review fixes of ui_launch_nav, after the server's: the Brief tab picks the item of the call that filed
  the link (`link.call`, `link.brief_index`), not the first brief naming its tool; `useLinkActivity` fetches the whole
  once, then `?after=` when `link.last_seq` moves, merging by seq; the stop state `refused` is gone (the server's
  `ended`: the card reads "The run ended"). Types regenerated.
- 2026-12-16 — Row C1 of ui_launch_nav: the user-facing text reads plainly and says "agent" where it said "unit" (the
  dock's empty state and Telegram line, the steer hint, the stop and resume confirmations, "Stop sent. Waiting for the
  run to confirm.", empty coder and CI panels, the overseer tooltip, seat help lines and caps, the launch toasts,
  "Select a seat to edit it"); a refused resume ends "Resuming…" on the notice's `refused` mark, not on its words.
  Types regenerated.
- 2026-12-16 — Row H3 of ui_harness: the harness shows beside the string it belongs to through one formatter, `common/harness.ts`
  `withHarness`: the Model row of Details (the Runtime row is gone), a unit node's and a link node's map hover, the link
  panel's header and Coder fact. A run that recorded no harness shows the string alone. Types regenerated by row H2.
- 2026-12-16 — Row H4 of ui_harness: the run's map lays out top to bottom like the new-run map (the user asked why
  the two views differ). One layout: `AgentMap`'s `direction` prop, `layoutGraph`'s left-to-right branch and its
  test, the left and right handles and the left-to-right fit margins removed. A wide tree beside an open panel is
  drawn at the readable zoom with the selected agent in view and the rest a pan away (main's ruling).
- 2026-12-16 — Review ui_harness FX: a starting seat's map hover keeps its harness when its spawn records no model
  (`withHarness(definition · model, runtime)`); a link's header, Coder fact and map hover show the harness only beside
  a coder; stale `test.fails` comments removed; Vitest cases for both.
- 2026-12-16 — Row H5 of ui_harness (the user's report: a steer looked dropped once they switched panels, so they
  sent it twice): the Activity lists the steers the human sent the agent from `unit.steers` (the ledger), each with
  its text, when it was sent and its state (queued, delivered in a turn, not delivered and why); new steers count
  toward the scroll to the end.
- 2026-12-16 — Row J2 of ui_harness: the panel's kept width at 1440 failed its browser test, the product was right. The
  saved share (`{"map":38,"panel":62}`) is restored on the first frame after a reload; the panel's pixel width then
  grows 537 → 570 px as the sidebar's 200 ms fold widens the split. The test now waits for the folded sidebar and no
  running CSS transition (`SETTLED`) before it measures.
- 2026-12-17 — Module ui_dock: the "Needs you" card is gone (the user's ruling). An open question or report stays
  in the thread where it was asked, marked waiting (border `status-waiting`, `status-waiting-bg` tint, "waiting
  for you"); the one message box stays at the dock's foot, never moved, naming whom it answers; scrolled out of
  view (an `IntersectionObserver` on the open entry), a chip above the box, "<sender> asks · jump" or "<sender>
  filed a report · jump", scrolls it back and returns focus to the box. Every entry awaiting the human
  (`awaitsHuman`) carries the waiting emphasis; the box and the chip address only the latest one with a query id
  (`openQuery`). `NeedsYou`, `PinnedMark` and the box's move and focus effect removed.
- 2026-12-17 — Report-marks R2: `ValueBox` no longer draws the E/C/F/P class letter (`BOX_LETTER` removed); the box keeps its colour, background and border style, and the tooltip and hidden description name the kind in a word; `dist/` rebuilt.
- 2026-12-17 — Module announce (the user's ruling 2026-12-17: "make them all announce. replies in each agent's
  window, and if not replying to anything, make it all-announce and let them figure out"; supersedes ui_dock F1):
  the dock box always tells the team (`announce`, placeholder "Tell the team…"), the palette's handed text too, no
  "Nothing is waiting" path; each entry awaiting the human carries "Reply to <sender>", opening that agent's panel
  with its box focused and addressed to the entry (`questionOf`); the panel's box answers its agent's open question
  ("Answer <instance>", `typedFor` moved here from the dock), else steers; the chip focuses the entry's Reply; an
  announcement stands in the thread as the human's words "to the team"; the agent's list "What you sent" reads its
  copy as "You told the team". Tests pinning the retired dock answer rewritten (Dock, RunPage, LaunchNav,
  CommandPalette); added: a Reply on an earlier question answers it, an announcement line in the agent's list.
- 2026-12-17 — Module announce review F3: the panel's box answers only with words begun for that question; words
  begun with no question open, or placed by a `/steer`, are kept with "<instance> asked a question while you typed"
  and answer on the next Enter. Tests: steer words then a question; a `/steer` into an agent with a question open.
- 2026-12-17 — Module small_defects row 1: the link panel's Brief tab reads `GET /api/runs/{id}/links/{link}/brief`
  (`useLinkBrief`, `getLinkBrief`; `briefOf` and the holder-session read removed), so a compacted holder still shows
  the brief; CI and Review read "never judged: <reason>" for a submission the fold marks `unjudged`. The test
  server answers the brief route with no brief by default. Types regenerated; `dist/` rebuilt.
- 2026-12-17 — Module small_defects row 2: a holder of two or more coding links shows one group node on the run map
  (`links:<holder>`, "<n> coding links", its links' states with counts, their summed spend, the most active colour),
  folded by default; a click toggles it, a selection inside expands it; `MapNode.expanded` (`aria-expanded`); the
  legend counts units from the stream. `dist/` rebuilt.
- 2026-12-17 — Module test_health row U1: the web suite owns its per-test limit, `testTimeout: 15000` in
  `vitest.config.ts` (Vitest's default was 5 s). Measured: slowest test 2.6 s on an idle machine, 4.3 s with 6 cores
  busy, 5.05 s (timed out) beside the full Python suite at `-n 4`; the time is CPU share (each test renders the whole
  app in jsdom), not a defect.
