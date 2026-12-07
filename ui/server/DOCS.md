# `ui/server` — the agent map's UI server

## Purpose

The HTTP server behind the agent map (CLAUDE.md §9.10 row 6b): it serves the built web bundle and contract C's
API (`tmp_plan_master_6b.md` §5) to one browser on this machine. It **listens** to a run's ledger and **talks**
to a run only through the run's UI socket; it sits outside the runtime, which imports none of it, and it
imports only `auto_research.schemas` and `auto_research.run_access` from the runtime (contract B).

## Architecture

```
 browser ──HTTP/SSE──► uvicorn 127.0.0.1:<port>
                         │ Csp                 every response: the app's policy, a report file its own
                         │ TrustedHostMiddleware   Host ∉ {127.0.0.1, localhost} → 400 (DNS rebinding)
                         │ OriginCheck         a write (not GET/HEAD/OPTIONS) without our Origin → 403
                         │ SessionMiddleware   the itsdangerous-signed cookie, key fresh per start
                         │ SignedIn            no signed session → 401 (but /auth)
                         ▼
                       routes: /auth · the later rows' routers (stream, talk, runs and design)
                         │ no route matched
                         ▼
                       _Bundle: /api/... → 404 JSON; a write → 404; a read → the file under dist,
                                else dist/index.html (the web's own routes); no index.html → 503
```

- **Layout** (module plan `tmp_plan_module_ui_server.md`): `__init__.py` re-exports `create_app`;
  `__main__.py` the entry; `app.py` the app; `security.py` the walls; `models.py` contract C's shapes (the
  coordinator's); `fold.py` ledger rows → view updates (S1); `stream.py` the SSE stream (S2); `talk.py` the
  run's socket (S3); `routes.py` runs, sessions, reports, design, launch, resume (S4); `openapi.json` the
  app's committed OpenAPI, the web's TypeScript source.
- **Sign-in:** `python -m ui.server` mints a token per start and prints `http://127.0.0.1:<port>/auth?token=…`;
  `GET /auth` compares in constant time and, on a match, sets the signed session and redirects (303) to `/`, so
  the token leaves the address bar at once. The cookie holds signed state, never the token; its key is fresh at
  each start (ruling 11), so a restart signs every browser out. The cookie is named per port (`ar_ui_<port>`):
  cookies are not scoped by port, so two servers on one host keep their own.
- **Walls, wheel first (CLAUDE.md §1):** Host and cookie are Starlette's (`TrustedHostMiddleware`,
  `SessionMiddleware`), the bundle lookup is `StaticFiles.get_response` (which keeps a path inside `dist`); the
  Origin check and the CSP header are ours (rulings 5, 6). `SameSite=Strict` and `HttpOnly` keep the cookie
  from cross-site requests and scripts; the Origin check refuses a write another page sends; the Host check
  refuses a page reaching us under its own name. No websocket is served (the handshake is refused, 403).
  The cookie carries no age (`max_age=None`, a browser-session cookie): itsdangerous reads a signature's age
  from the clock, which steps back on this machine, and the fresh key already bounds it to one start. An empty
  token signs nobody in. uvicorn runs with `proxy_headers=False` (no client names its own address).
- **Bundle behind the routes:** the bundle is the router's `default` (what runs when no route matched), so a
  later row's router is included anywhere in `create_app` and a method mismatch on a real route stays a 405.
- **OpenAPI:** the routes `/docs`, `/redoc` and `/openapi.json` are off; `app.openapi()` still builds the
  document, which documents every 422 as `Problems` and holds `StreamEvent` in its components (an SSE body no
  response model states). `python -m ui.server --openapi` writes it (sorted keys, indent 2);
  `tests/test_ui_server_boundary.py` fails while the committed copy differs.

## Interfaces / Contracts

- `create_app(*, token: str, port: int, dist: Path) -> FastAPI` (`ui.server.create_app`).
- `GET /auth?token=<token>` → 303 `/` with the session cookie; any other token → 401 `{"reason"}`.
- Every other path without the signed session → 401 `{"reason"}`; a Host outside the allow-list → 400; a write
  whose `Origin` is not `http://127.0.0.1:<port>` or `http://localhost:<port>` → 403 `{"reason"}`.
- Every response carries `Content-Security-Policy`: `security.APP_CSP`, or `security.REPORT_CSP` for
  `/api/runs/<id>/reports/...` (`security.csp_for(path)`), refusals and an unhandled fault's 500 included.
- A request refused for what it holds → 422 `Problems`: each `path` a JSON pointer into the body (`""` for a
  body that is not JSON), `/query/<name>` or `/path/<name>` for a parameter.
- Unknown `/api/...` path or a write no route takes → 404 `{"reason"}`; a read elsewhere → the bundle's file or
  `index.html` (`Cache-Control: no-cache`; a missing `/assets/...` file is a 404); no `dist/index.html` → 503 `{"reason": "the web bundle is not built (build ui/web)"}`.
- `python -m ui.server [--port N]` (default 8765): prints `sign in: http://127.0.0.1:<port>/auth?token=<token>`,
  serves on 127.0.0.1 only; no host flag. `python -m ui.server --openapi` writes `ui/server/openapi.json`.

**The run view** (`fold.py`, row S1): the UI's only ledger logic: a run's `monitor.jsonl` rows (dicts as
`monitor.events.read_rows` yields them) in, contract C updates (`StreamEvent`) out; a live run read in batches
and a replay of the whole ledger fold to the same view. It imports nothing from the runtime; the event names
and keys it reads are module constants.
- `RunView(*, segments: Callable[[str], list[Segment]], alive: bool = True)`: `segments` is production's
  text-to-segments (`run_access.segments`), called once per written text; a runtime notice is plain text.
- `.apply(rows) -> list[StreamEvent]`: one batch; the updates in sequence order, each stamped with the row it
  changed on, then one `activity {instance, seq}` per unit that wrote in the batch (its last row). A row at
  or below `.seq` is skipped (a ledger recreated under one run id needs a new view).
- `.set_alive(alive)`: process liveness; with no end line, not alive reads `died`; stamped at `.seq`.
- `.snapshot()`: the run, every unit (parents first, siblings in opening order), every conversation entry in
  ledger order. The stream sends it first, and the run again after each `set_alive`.
- `.seq`: the last row applied (0 before any).
- Units: opened by `unit.spawn` (or a `spawn.failed` naming a `definition` for one never opened); kind
  `overseer` (a top node), `colead` (under its holder) or `unit`. Status `not_started` -> `unit.turn.start`
  `working` -> `unit.turn.end` `filed` | `failed`; `waiting` inside a `wait_for_reply` call, and for the root
  from `run.human.sent` to the human's reply, done, timeout or unattended line. A parent's `unit.stop`:
  `stopped`, `stopped_by` that parent, final. `unit.end` "the run was stopped" over a status not filed,
  failed or stopped: `stopped`; "the run failed" over working or waiting: `failed`; a resume's `unit.spawn`
  restores the status these replaced (a continuing turn writes no turn line). Spend: `cost.call`
  `total_cost_usd` by `data.instance`. `can_steer`: the run runs, kind `unit`, not stopped.
- Run: `running` -> `run.finish` `finished`, `run.error` `failed`, `run.interrupted` `stopped`; `run.resume`
  -> `running`; spend the last row's `cost_usd_total`.
- Conversation: `channel.message` to `human` -> `question`, closed (re-sent) by `channel.reply*` or an
  `inbox.put` of `answer/<id>`; `channel.reply` -> `reply` (sender `human`, its `source`); the reply's
  timeout, error and unanswered lines -> `notice`; `run.report` -> `report` (closed, no text); `run.human.sent`
  gives that version's report its message and query id, open (a new entry when no `run.report` came first);
  `run.human.reply`, `run.human.done` -> `reply`, report closed; `run.human.timeout`, `.unattended` ->
  `notice`, report closed; `hitl.command` -> `notice` (sender `human`); `hitl.command.reply` -> `notice`
  (sender `run`).

## Dependencies

- Imports: `fastapi` (core), `starlette`, `uvicorn`, `itsdangerous` (through `SessionMiddleware`), `pydantic`;
  `ui.server.models`. From the runtime: only `auto_research.schemas` and `auto_research.run_access` (later rows),
  pinned by `tests/test_ui_server_boundary.py`, which also fails on any runtime import of `ui`.
- Dependants: the web bundle (`ui/web`, its TypeScript generated from `openapi.json`); tests
  `tests/test_ui_server_*.py`.

## Dictionary-level reference

- `app.create_app` — the app: walls, `/auth`, the rows' routers, the bundle, the 422 handler, the OpenAPI hook.
- `app.NOT_BUILT` — the 503 reason when the bundle is missing.
- `app._Bundle` — the router's default: 404 for `/api` and writes, the bundle's file or `index.html`, else 503.
- `app._problems` — the `RequestValidationError` handler (422 `Problems`); `app._pointer` — RFC 6901 pointer.
- `app._openapi` — the OpenAPI document with `StreamEvent` and `Problems` in its components, 422s as `Problems`.
- `security.HOSTS`, `READS`, `SIGN_IN`, `SIGNED_IN` — allowed hosts, read methods, the sign-in path, the
  session key.
- `security.APP_CSP`, `REPORT_CSP`, `csp_for(path)` — the policies (rulings 6, 5) and the choice by path.
- `security.origins(port)`, `token_matches(given, token)`, `cookie_name(port)`.
- `security.Csp`, `OriginCheck`, `SignedIn` — our ASGI walls; `security.walls(*, port)` — the middleware list,
  outermost first.
- `fold.RunView`; constants `HUMAN`, `ANSWER_PREFIX`, `QUESTION_CLOSERS`, `RUN_ENDS`, `REPORT_NOTICES`,
  `RUN_STOPPED`, `RUN_FAILED`, `WAIT_TOOL`, `SOURCES`, `KINDS`.
- `__main__.DEFAULT_PORT` (8765), `DIST` (`ui/web/dist`), `OPENAPI`, `openapi_document()`, `main(argv)`.

## Changelog

- 2026-12-07 — Row S0: the app, the walls (CSP, Host, Origin, signed cookie, sign-in), the bundle behind the
  routes, 422 as `Problems`, the entry and the committed OpenAPI.
- 2026-12-07 — Row S0 review (`logs/dev/reviews/ui_server_S0.md`): the cookie carries no age, an empty token
  signs nobody in, a missing asset is a 404, `index.html` is `no-cache`, uvicorn ignores proxy headers.
- 2026-12-07 — Row S1: `fold.RunView`, the run view folded from ledger rows; review F1 fixed (a resumed
  unit returns to its status before the run's stop or failure; `logs/dev/reviews/ui_server_S1.md`).
