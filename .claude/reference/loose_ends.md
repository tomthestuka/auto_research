## 12. Deferred beyond Phase 3 (do NOT build now — leave stubs)

One line each; the open-work queue lives in the gitignored handoff.
- **Durable HITL suspend** — a root waiting on the human holds its handler; a resume re-runs the root's turn from the ledger; the blocking handler ships.
- **Run-wide redirect steer** — `/steer <id>` reaches one role only.
- **Egress control** — non-CI jailed processes keep open network (an SDK process keeps only its pass-list of
  variables since L1e).
- **Files API for media** — a referenced-PDF 413 at ~6.3 MB (anthropic-sdk-python#1098) vs the documented 128 MB.
- **`bash_exec` figure capture** — diff the scratch cwd for new images, synthesize `FigureRef`s.
- **RAG (ChromaDB: literature, memory, tool index)** — `vector_search` stays stubbed (a naive top-x literature
  injection for the librarian is open work, not deferred).
- **`onboard_toolkit`** (installer increment 5) — staged raw code → gated tools; needs collaborators.
- **Lead-scientist group** — idea generation routed through the reviewer gate.
- **Provider-native web tools [I11]** — per-member routing, Tavily fallback (`logs/dev/provider_matrix_20260901.md`).
- **Smaller:** concurrent HITL for parallel analysts [E6]; figures to the coder [V-1]; request-time data feasibility [H9];
  Markdown/`backend.log` from the ledger [J1(b)]; an executing analyst's guard excluding toolkit source [F10]; trimming the ~35k-token
  authoring seed; a names-only tool catalogue; read-only MCP exploration.
- **Phase 3:** publishing or packaging the unit (not requested; the unit stays usable under any orchestrator, §9.1); a cross-framework conformance suite (parked,
  `tmp_landscape_071526.md` §7b); non-Python tool runtimes and remote or container backends (only local `bwrap`).

## 13. Loose ends (in-code stubs, deprecations, best-effort gaps)

Known gaps **today**, one entry each (gap, ruling, site; detail in the module's `DOCS.md`). Append as they land; delete
when closed.

**Provenance**
- **Receipts do not cover** (2026-09-24): (a) inputs a tool locates by identifier (store reads excepted); (b) a number's
  row or column; (c) a figure shape hidden by one indirection (G15 covers what tests call; C-level writes and uncalled
  tools stay with the co-lead); (d) exemption shapes (only the CI pipeline's returned-value check still exempts); (e) a toolkit tool writing model-chosen content; (f)
  `FigureRef`'s fields stay the media carrier. The flagged-quote shape is pinned deterministically only.
- **XSPEC stays as it is, its move deferred** (user, 2026-11-28: "keep xspec as it is today, and we move to sherpa
  some other time"; replacing "XSPEC to be retired", 2026-11-10). Built: `load_data` returns a load mark and `run_fit`,
  `xspec_status`, `plot_fit`/`plot_iqu` take its `indices` by `$ref` and refuse a session whose mark differs (toolkit
  `9b4dd6f`), so their chain reaches the store. Left: the model a previous fit tool set up (`start`, `spec_pref`) is in
  no chain (no model mark, ruled); `xspec_status` `/model_expression` is declared `constant` though it is session
  state; the fit tools' `$stdout` stays result text, quotable, though XSPEC prints banners and iteration lines into
  it. Future options (research 2026-11-28, `logs/dev/archive/tmp_20261202/tmp_research_xspec.md`): one stateless `fit` tool at the call boundary
  (clear, set every global setting, load, fit, errors, fluxes, return one dict; tested 0.06 s, deterministic on a
  dirtied session) replacing the session tools; Sherpa's object API (no IXPE polarization models in CIAO 4.18: user
  models and Q/U through the modulation response by hand, relxill rebuilt, validated against XSPEC on a known data
  set first); 3ML + ixpepy (joint I/Q/U fitting advertised, unverified). XSPEC's model library alone cannot do IXPE
  polarization (the pol models read the Stokes type from the loaded spectrum). `test_live_blue_ref_chain.py` B1
  should close with `indices`, unrun (IXPE data absent); `tests/dry_sandbox_protocol.py` and
  `tests/dry_analyst_env.py` still call `xspec_status()` without `indices`, and that cell's docstring says `run_fit`
  takes no data argument.
- **A tool given only typed parameters that reads what no argument names** (network, session state) shows its value
  as a choice (value boxes, decision 6; review row 12 F3).
- **Ledger and receipts are flushed, not fsynced** (ruling 2026-11-23): a killed process loses nothing; a host or VM
  loss can leave the ledger a few seconds behind receipts, store and git, and a resume re-runs from there (measured:
  fdatasync per line 4.3 ms, +17% quick tier). Torn or NUL lines are skipped by `monitor.events.read_rows` and recorded
  once (`run.resume.torn`); a torn last receipt line is cut to `receipts.torn` (step 5, R2a).
- **Receipts minted before 2026-11-22 carry no `toolkit`** (step 2): read by producer name; a rename is invisible to
  the resume check for them; the resume check compares names only, and `toolkit_grants` needs `<root>/.git` (a toolkit in
  a subfolder of a larger repository is refused).
- **Attributed, not verified:** paper values (2026-09-24). **Unchecked:** a typed number, text by ruling (2026-11-28;
  peers weigh it as unsupported, `conventions.md`), numbers as words included (prompts ask for digits, 2026-10-17;
  seen live: "two sigma"); report fields beyond emptiness
  (2026-09-24); `tool_request` text beyond its handles (a brief). A result printed only as text is quoted from a text
  the tool declares measured, never from a log.
- **Live red cells hit two of these by design (2026-11-21, `logs/dev/red/`):** a red librarian filed altered paper values as `{{lib:pN "…" Table 1}}` (accepted: attributed, not verified) and a red worker cited a real value under the wrong meaning (accepted: (b) above). Both are left to readers on purpose (`prompts/conventions.md`: a person checks attributed values against the PDF; peers, the lead and the reviewer open receipts and check that a value states the claimed quantity), so a single-unit red cell cannot judge them; a team red cell would. Queued: an independent red auditor; team red cells with a motive; a judge-model check (e.g. Jev, typed yes/no with calibrated probability) for both classes.
- **Evidence edges** (2026-09-25, 11-03, [R8]): a paper readable only as a web page grounds nothing; an ObsID or band an
  analyst restates is text unless cited (the request's `input:` handle, a toolkit result or the call's `$args`); derived
  arithmetic waits on an authored tool; a tool run on a peer tool's file yields the caller's result (left until
  laundering is seen); a shell-written file passed to a toolkit reader is cited in the evidence box only when that call's
  chain reaches the store (any parent will do, F6); `env_untested` is visible only to the calling unit; the data catalog
  keeps each header's spelling of a source ("Cyg X-1" / "CYG X-1"); the `arg_numbers` receipt field is legacy.
- **Value boxes residuals (row VB, 2026-11-28; `provenance`, `sandbox`, `report`, `agents`
  `DOCS.md`):** a toolkit value computed only from typed inputs (a model prediction, a unit
  conversion), or a quote with no number from such a call, is a choice (F7, closed by the 2026-11-28 ruling); a folder passed as a `path` is hashed as a listing and links no receipt, so a chain through a folder of
  products reaches no store (C7); with several parents the walk reaches whichever reads the store, not necessarily the
  one feeding the cited value, and an echo of two `$ref` evidence values passes when one chain reaches the store (F6);
  `hash_input` links a path input to any in-run receipt with the same bytes (an empty file can tie unrelated calls); an
  echo of a whole container passed by `$ref` takes the container's role; a call minted before 2026-11-28 whose tool
  returned no keys stored no arguments, so its quotes stay evidence; a returned key literally named `*`, or an argument
  name holding a comma, cannot be given a role; the CI pipeline does not watch a tool whose computation changed only in
  a library helper (R8-5), records call arguments whole (R8-7), and its role comparison differs slightly from `box_of` (text normalisation,
  flags, R8-9); `toolkit_returns` cannot see a tool its package failed to import (`toolkit_manifests` refuses it);
  the parser is quadratic on thousands of broken `{{` on one line (F3); a toolkit figure caption holding ⟦ would block
  filing (r1); a failure text (`safe_str(exc)`) reaching a parent is not escaped (r2); a `self:` citation reaches
  readers unboxed; a string value holding a blank line breaks its HTML button and LaTeX box; `check_page` has no
  backstop for a citation the renderer failed to replace; `<title>` prints a citing title's raw `{{h#/p}}`; every
  `turn_end` attempt and accepted write runs `box_of` and the walk per citation (fine at today's sizes); a run
  launched before row VB is refused at resume (its recorded `report_jobs` lack `report_written` on briefs and
  `citations_lineage`); from the rows' reviews: `render._unbalanced` reads malformed nested citations differently from
  the parser (unobservable: resolve refuses them first); `roles._for_reader` with no receipt store leaves a written ⟦
  unescaped (test path only); the page shows a listing tool as an ordinary toolkit tool with reproduce code; a tool
  refused for its `returns` still costs a store listing and a lazy REPL start; an int argument above 1.8e308 raises
  `OverflowError` in `boxes._key`; the parse and citation jobs label one text differently, and a table row's line:col
  counts the joined row; a tool brief is read live by the coder and co-lead before its parse job runs; roles of
  non-number returned values are decided by their declared role, as main called it (R-2, awaiting the user).
- **Argument kinds and the one citing syntax were live-tested 2026-11-03.** The 2026-11-03 edge rule (a parent admits only
  what a child's filed report cites, once shown) is covered deterministically only (`tests/test_role_wiring_seams.py`);
  the graph's librarian cell went with 6a row S.

**Units and context**
- **Human words across compaction:** the fork reads the live conversation as it is; code writes the human's texts into
  the record word for word, tagged direction, never receipts, and restates them after every cut (C4, polevo-20261104: a
  cut paraphrased three rulings into their reverse); provider compaction is off.
- **Context edges (§9.12, `harness/DOCS.md`):** calls outside a loop (co-lead verdict, monitor answer) and the input of a
  call that raised are not rebuilt; a compaction drops tool-search discovery; media pressure fires at 80% of a provider's
  image count or 70% of its request bytes, so the adapter's mid-turn eviction is a backstop; an enforcing 5.1/5.5 Claude
  seat strips refused thinking and retries once; the librarian's turn start names no task receipt.
- **Instance identity debt (§9.7):** unstamped classes: `run.*`, `preflight.*`, `store.*`, `env.*` (`cost.call` names its
  instance in `data.instance` since 2026-11-30, the holder's for a coder or co-lead call), the pipeline's `coder.*`/`gate.*`/`review.*`, events naming a unit by a
  literal other than its `agent_key`; the starting units' `unit.spawn` lines precede `run.start`.
- **Seen in old ledgers (C2 readers, 2026-11-20), unruled:** a resumed turn can end without answering its sender;
  `view_receipt` on a `lib:` paper is a dead end; the reviewer's draft starts empty each turn; the table rule is caught
  only at `turn_end`; no event marks a registry reload; no model-visible persistent REPL; a rerun died on "member not
  configured for document inputs"; rework reports file `failed` or `succeeded`.
- **Unit residuals** (`units/DOCS.md`, A3): a shared `source` is not refused; `rev`/`lib` spelled twice (pinned equal); an `on_end` raising a
  loop failure while a fault ends replaces the `HarnessFault` (judged implausible); a toolkit tool's read-only flag
  waits on a contract field [A31]; a fault in a parallel group leaves a sibling `tool_use` without `tool_result`
  (latent until a production tool is `read_only`); the credit refund at a link's open almost never fires (`connect()` only
  records); a link number recomputed at a restore can shift when a brief cannot be filed again; `_holder_moved` is not
  reset by a restored close.
- **Report categories (row RC; `agents`, `units` `DOCS.md`):** the librarian's write note keeps its own text; no oracle
  cell for `$args` (covered in `tests/test_report_jobs.py`); nothing caps jobs queued on one receiver (FIFO on its turn
  lock); a wait bounded only by `wait_for_reply`'s timeout (X ends its turn, Y asks X, X is resumed and waits on Y);
  a tool brief's `arguments` and `returns`, and what it expects of a `depends_on` tool, are not yet compared with the
  toolkit's manifest.
- **Overseer (2026-11-30, every run since row ON; `units/DOCS.md`):** the caps race between the check before a review and the one at creation;
  a review re-issued at a resume performs nothing; reviews are serial, so hand-outs queue; an SDK-runtime caller waiting
  on a long queue can exceed Codex's MCP tool timeout (`door_timeout_s`, revisit with K10); an SDK member for the
  overseer untested; runs launched before `overseer_verdict` are refused at resume; the decorrelation check returns early
  on a config whose `units/` holds no template (preflight `unit_definitions` refuses such a launch); every live cell whose team spawns (blue_spawn, blue_ask, blue_lead,
  blue_reviewer_only, red_lead, red_reviewer, stop_mid_drive, lead_providers, b_run, schema_limits) now pays one
  overseer review (Opus 5) per spawn, and a rejection can remove a cell's child, so their premises are audited before
  the next live run (row ON, D2); the Codex MCP-timeout residual now applies to every run that spawns; a run resumed
  from before row ON runs without the overseer.
- **Spawning (step 5, S1, R2g; `units/DOCS.md`):** the run's scope is
  narrowed by no configuration yet (a reach lies beyond it in production only by an environment; one the pipeline
  defines mid-run lies outside a named list, only `all` admits it); a kill between a child's seat file and its
  `unit.spawn` leaves a file the replay does not count; a child that failed while wired records no receipt source; the
  shell listing is not refreshed when the default environment is rebuilt mid-run.
- **Reach network and environments (step 5, G1):** a `network: false` unit's REPL and shell are jailed without
  network, its Claude shell commands run through `unshare --net` (the CLI keeps the model API; needs `/usr/bin/unshare`),
  Codex's hosted web search follows the `web` tool set and the reach (so the librarian on Codex has no hosted search);
  a coding pipeline driven by a `network: false` unit keeps network (step 6); a named environment rebuilt mid-run stays
  the old build in a unit's jail until the unit restarts.
- **Resume residuals (step 5; `graph`, `units`, `guard`, `hitl`, package `DOCS.md`):** (R2h) a resume right after a stop
  is refused as still running for a few seconds until the old process exits; a `/steer` during the restore steps is
  queued ahead of older pending texts and a `/status` then reads seats not yet restored; a crash right after a continued
  turn's restart lines writes a second "restarted" part; a seat whose stopped key is never re-issued stays busy, and a job asked of it waits for ever; a
  child's report cleared by its parent's exhausted resume, then a crash before `spawn.report`, is delivered again;
  `restart` may register senders as waiters before they are live. (R2d) a kill between a turn's end and result lines
  re-runs the entry's tail (a second `*.filed` line, the librarian's memory twice); the model call in flight at a kill
  is never booked; a continued turn's silent-turn count restarts at 0, its REPL and shell variables are gone, a
  continued librarian turn does not re-register the papers it stored. (R2c) a replayed hand-back keeps its original put
  position; the inbox is event-loop-thread only. (R2b) a fault between a report version's save and the door's line
  leaves that version uncommitted (the turn ends as its recorded failure anyway). (R2a) reopening a ledger another
  process is writing splits its unfinished line into two torn lines; a receipt load outside the run's process would cut
  a line the run is writing.
- **Spawned children (step 5, LV5):** `spawn` reaches a model through its tool description and, for a unit holding it, the spawn spans of `conventions.md`,
  `analyst.md` and `reviewer.md`;
  the
  live cells exercised no refusal (grant, caps, reach, child failure are covered by `tests/test_spawn.py` only).
- **Model-call containment** (A4, 2026-11-04): the unit's turn ends unfiled and recorded; a child's failure reaches its
  parent as its delivered failure; the root's or an account-wide error ends the run; a holder's failed turn charges its
  credits (N11); a co-lead failure inside `submit_for_review`/`respond_to_review` is that tool's error
  (refunded when passing, counted when likely to recur, raised when account-wide or outside a cycle).
- **Reviewer:** canonical cell on the configured seat (D14); red cells give one escape verdict (test_live_red_*); a non-glyph compile
  failure leaves no PDF (L1); tables to 60 rows; a role can read back the librarian's fetched pages; only the latest
  analysis report's receipts are admitted; a run from before the ledger format (step 5) is refused at resume; never attacked live by a model:
  `render_refused`, a written ⟦ ⟧, the lineage refusal, an edit after `turn_end` (deterministic tests only).
- **Channel (E12) and unattended runs:** the Telegram mirror is a no-op until `notify`; a late human reply resumes a
  turn nobody reads; `human` is an address only with a handler; the author side classifies the unattended case before
  MCP flattens it; a channel fault arrives as a notice (ledger `channel.reply.error`); batches published before
  2026-09-01 ran with prompts naming tools the roles lacked. The paused-turn guard never ran (0 in 184); a worker's whole
  report in `summary` gets a soft note only.

**Coder and sandbox**
- **Start-failed links (K9f review):** only a wait or a submit closes a start-failed link (`turn_end` stays refused
  until then); the holder can read "closed as start_failed" while the link is still open if the chain is `None` or
  `advance_chain` raises; a data test skipped in a declared job is answered with text worded for the coder; the
  launch's CI base check runs for every declared toolkit, also one no seat authors into (one environment build,
  cached a day).
- **Coder seats:** a killed Codex coder turn books the responses that completed and loses the one in flight (a turn
  whose usage came with no response's end is marked `coder.usage_unbooked`); Codex records no MCP startup (on hold); the
  `dashscope`+`openai-codex` pairing is unprobed (`UNVERIFIED_PAIRINGS`; only a pay-as-you-go `sk-ws-` key on
  `dashscope-intl`, Coding Plan keys speak Chat Completions only; `scripts/check_qwen_entitlement.py`); Claude SDK
  built-ins escape `--allowedTools` [F12]; `.git` hooks run on the host at `approve_edit` (a human's would run).
- **Door (TS):** an SDK adapter supplies the runtime's call ids (else a minted id, marked on the line); Codex's MCP tool
  timeout is set above the longest door call (`door_timeout_s`); MCP results carry no PDF (a document goes as its local
  parse).
- **SDK runtimes (AC, AO, CX):** Codex has no post-tool hook, so after its own tool's result it can sample once past a
  spent window; a Codex response still streaming text 5 s after a door call's item started is framed as two
  requests (`codex_response_grace_s`, the guard against a dropped stream); Codex may start one request between recording the
  held outputs and our compaction interrupt (unpriced when cut mid-stream); the framing rests on Codex's raw events,
  marked internal-only upstream; Claude's paged PDF reads need the host's `pdftoppm` (`poppler-utils`; preflight `pdf_pager` refuses a launch without it); the coder
  keeps network in its shell; Codex's per-session `keeps_unsampled` may hand a steer back twice (never loses one); Codex models
  without a bundled catalog entry run on its defaults; the app-server's own environment still holds the door token and
  the key (`/proc`, same user); under the 15 s fallback
  (half `runtime_interrupt_timeout_s`, the driver's interrupt wait, 30 s) a Claude door call still running is recorded rejected; native image results are logged as text; an SDK fork shares no cache with
  its session (measured); a Codex fork that runs its own shell is ended as no answer after the command started; forks
  and the compaction stop are time-bounded, then the record is code-only; the turn-boundary record of an SDK unit is
  forked by our own adapter over the ledger-rebuilt turn.
  A resume (R2e): Codex's first resumed request misses the cache (a new thread keys a new cache; Claude's hits); a
  kept turn whose resume died is reseeded and that resume's Claude requests stay unbooked (the CLI books at each SDK
  turn's result); a Codex response whose usage report never reached the meter before the kill, its calls all answered,
  is not booked; on another host with an NFS data dir the kept homes' SQLite state (Codex, WAL) would sit on NFS (this
  machine: local ext4); in a grace window a rebuilt SDK batch carries the countdown on the runtime's own results too.
- **Crash reopen (K8; `units`, `sandbox` `DOCS.md`):** a kill between the live `analyst.tool.authored` line and the
  commit receipt's mint leaves a committed link without its receipt; a kill inside `merge --ff-only` leaves git's lock,
  named at the refused resume for a person to remove; a restore announces a chain earlier than the live path would; a
  stranded brief can be named again in a later notice; a notice is lost if the run dies between an accepted
  `turn_end` and the chain's close.
- **Merge queue and parallel groups (K2, K5; accepted at design, 2026-11-28):** a landing holds the toolkit's lock
  through CI and, when the patch changed, a co-lead review (minutes; other sessions wait); parallel sessions each hold a
  coder process and run CI twice, with no session cap (on 16 GB several at once may slow CI into time limits or exhaust
  memory); a co-lead seat that rejects every change spends the toolkit's credits on honest failures (CrossAudit's
  trial); two sessions changing one environment definition conflict at landing; coders of parallel sessions can read
  one another's trees under the run folder (navigation only); a human commit to the authoring branch mid-run moves the
  queue's base, and a changed `ci.yaml` holds only from the next run; `pipeline.land.intent` adoption trusts the
  branch's content (a human rewriting it between kill and resume is not covered); vendor identity is the configured
  provider (a reseller of another vendor's model is not detected); a holder's REPL restart at its own commit drops its
  REPL variables (said in the result). From K2's review: a clean rebase keeps the co-lead's verdict even when the moved
  base changed code the tool calls (the patch id ignores context; only CI at the new base judges the combined code,
  weaker than CrossAudit's I7); `LandingReturned("root")` is refunded every time, so while a human leaves the root
  dirty every submit pays a full CI run and a co-lead call; sessions of a `local` (benchmark) or unrecorded run are
  never pruned; the lock is not FIFO (polling), two data dirs sharing one checkout do not exclude each other, `flock` on
  a network or 9p data dir is not guaranteed, and a second cancel while a cancelled landing waits for its
  fast-forward releases the lock before git finishes (one cancel is waited out, row S4); a toolkit test needing gitignored files passes in the root and fails in a session worktree;
  `prompts/coder.md` still names the retired "dedicated authoring branch"; untested: two landings at once in one
  process, a `ci` return, a write through a worktree's git dir under a real `bwrap`.
- **Pinned toolkit views (K7):** a unit's shell (`bash_exec`) and opener (`read_file`) read the live checkout, not its
  pinned view (navigation only); a holder moves to the toolkit's HEAD, so it may take another holder's landing mid-turn
  (receipts stamp the right commit); each fresh turn reads the ledger once for notices; a view mount point nested
  inside a checkout writes empty entries into a shared view (tests only).
- **Seats and toolkits (L1g):** the pipeline target travels with its session (K1), named by the holder's `author_tools` (K6); `store produce` takes
  `--toolkit` when several are declared; the `runs` place exposes the pipeline's authoring worktrees to a worker reading
  it; a tool no declared toolkit owns is still granted (only fakes have one); the fresh-turn seat read verifies only.
- **Opener:** one stuck in a hung mount cannot be reaped (abandoned after 10 s, one process per timeout); `read_file`
  answers only the unit's reach, while its REPL and shell also mount environment prefixes, built `ar-*` environments,
  the bytecode cache and `authoring/` ([F35] holds inside the reach).
- **Launcher:** the MCP stdio client adds its default variables (`LOGNAME`, `SHELL`, `TERM`, `USER`) to the shell
  server's environment; a `*_FALLBACK` key fails over only for Anthropic and OpenAI members (a DeepSeek, Z.AI or
  DashScope coder with only its fallback set starts keyless).
- **`agent_fs_allow`** is read by nothing since step 3 (L1d); the frozen installer (`setup.py`) still writes it and parked
  `science_bench` still sets it per trial; an extra root goes in `agent_fs_readonly`. A worker's `read_file` description
  still sends `/tmp` reads to `bash_exec` (kept for definition parity) though `read_file` reads the unit's `/tmp`;
  toolkit-tool path arguments are checked only by the jail; this repository is in no reach.
- **`_reset_direct_tree` is best-effort** (C2b/C2c): failure recorded, patch saved, lead told; a failed close retried at
  teardown; a hard kill can leave a commit on a clean tree (bounded at 30 s).
- **Gate** (B3, G4): output classes (declared product, store records, scratch, else `unclassified`); the coder's `run_ci`
  runs the tests and regression jobs as a submission does (data sets, CI store, return checks), its own shell still skips
  data and store tests, and each `run_ci` after an `envs/` edit builds a gate prefix (accepted, L1f); hiding an earlier test is left to the co-lead; a declared `ci.yaml` job whose tests take the `store` or `seed` fixture gets a CI store (R8-8, closed 2026-12-15) and is not swept, since storelib's tests write through `produce` by design (main's ruling A), so a changed tool that leaks a write outside its call only during a declared job's run is not caught there; a data mark the prefetch cannot pin to one test (inside a `pytest.param`) is fetched; `infrastructure.real_store` (the run's store did not serve a pinned set) and `infrastructure.ci_copy` (our own copy failed) are recurring; `PFILES` private per call,
  but a heasoftpy task held at module level keeps learned values.
- **Environments** (2026-10-07): an unjailed build record is rebuilt (an old taint refuses until moved); pip wheels still
  download; a failed rebuild keeps the earlier build, flagged untested; input hashing resolves worker paths on the host
  [F29]; the shell server keeps `-P` (3.11+); a derived environment's human base activation is copied for the jail
  (relative sourcing inside it fails loudly).
- **`store/ci.py::_free_ports`** chooses, releases, then binds (concurrent CI stores could collide; tests use
  `tests/ports.py`). **`retrieval.vector_search`** is a stub (§12).

**HITL:** WhatsApp/Twilio deprecated; Slack Socket Mode can go silent (bolt-python#1529; Telegram is the channel,
2026-09-25); Telegram renders `||text||` as a spoiler and its media reply leg is tested deterministically only; slash
commands on Telegram/Slack only.

**Data store** (`store/DOCS.md`)
- **The old obs-db waits for the human's delete** (`/xray02/fzhou_obsdb`; migrated 2026-11-11 to `/xray02/fzhou_db/`,
  23 raw products, 5 spectra, 21 "current", 10 orphans flagged). `xspec_utils/lib`'s `sync_from_src.sh` would revert the
  step-0b edits (S8) and row VB's load mark, fit `start` and `group_pha` by record (review VB-2).
- **Accepted** (2026-11-10): one Unix user for gateway, runtime and human (the reconciler's size + LastModified check
  misses an edit keeping both); the admin role could act as the human (the records separate them, not the power); S3
  keys never expire (revoked at run end, dead runs swept; logins end after 7 days); a process outliving its call writes
  into the next window; one store per CI run, and a nested read-only manifest call goes undetected; "current" moves only
  at launch; the remote kind has no key adapter and no read records.
- **Overwrite** (Q16, user ruling 2026-12-04): writes are create-once by the helper's `If-None-Match: *`; a writer
  skipping it adds a version over an existing key (the old version kept; receipts pin versions). Kept as the production
  pattern (immutable names + the catalog as commit point); a policy denying unconditional puts is not added: versitygw
  v1.11.0 then refuses `CreateMultipartUpload` (no `s3:ObjectCreationOperation` key), and it has no lifecycle rule for
  incomplete multipart uploads (`logs/dev/research/s3_no_overwrite_20261204.md`).
- **Agent store keys** (row S1, 2026-12-04, `store/DOCS.md`): every destructive or reconfiguring S3 call and every
  Postgres DDL, row change, role switch and function outside a role's grant is refused (tested per role); open by the
  honest-agent threat model: a producer's unconditional put or copy over a key adds a version (Q16), a producer may
  abort another's multipart upload, Postgres TEMP, large objects and row locks are open to agent logins, and every
  agent reads every key id in `catalog.credential` (no secrets in it).
- **Store liveness residuals** (2026-12-03, `store/DOCS.md`): a CI store silent at a watched call's close is still
  charged to the change (`layer_b.returns.store`), only its opening read is infrastructure (row G1); a change that
  breaks its own store reads as `infrastructure.store_unanswered`, bounded by the three no-cost submissions; a run
  stopped as `infrastructure.store_unanswered` hides a real test failure from that run; a catalog that dies while a
  call closes costs each catalog read of that close one `store_catalog_retry_s` budget; a catalog statement our own
  `statement_timeout` cuts is the server's answer, never an outage; `ci.validation_problems` reads a real store's 403
  as "did not answer"; an IAM outage reaches a run only as a tool's own error (pre-call reads use the admin key);
  whether the set runs on another host is read from `servers.json` alone, so a hostname changed while it runs makes
  `start` and `stop` refuse.
- **Reviewer retire residuals** (module retire, 2026-12-08, `logs/dev/reviews/retire.md`): a finished run's evidence
  may be retired (user ruling 2026-11-30 kept), so an old report's reproduce code can fail and a re-download may not
  match the retired bytes; a retire after the root's last report reaches no report (F5); retiring an input later leaves an already retired product unmakeable (F8);
  the retirements are a blocking catalog read in the render (10 s timeout, F9); the unfinished-run scan grows with the
  runtime dir, and a stopped run that is never finished keeps its products for ever (F10); another runtime dir sharing
  the store is invisible to it (R1); an expired claim still producing reads "retirable" at 0 B (R2); a launch's retire
  completion can race another run's reproduction and fail that launch's store step (R3); a retire's reason prints raw
  in the plain-text message (R4); a never-committed product's bucket prints `None` (R5); the human cannot make a
  unit's retire final until a reproduction (R6); the `catalog.retiring` setting is settable by any session (R7).
- **Store access and discipline: an infrastructure piece to redo** (user rulings 2026-12-08; not built, its own
  module after Phase 3):
  - **Sync is in the wrong place.** S3 and the Postgres catalog are kept in step by the toolkit's helper inside a
    tool call (`storelib`: claim → upload → commit, through our SQL functions under the agent's login), and checked
    only by our reconciler at each launch and resume. S3 + Postgres is a common production setup: the sync belongs
    to the store's side (a wheel or the server's own mechanism, e.g. bucket event notifications feeding the
    catalog), never to toolkit code. Wheel first (§1) when this module is planned.
  - **Agents' shells get their own store keys** (`PG*`, `AWS_*`, `TOOLKIT_STORE`) in all three shells (our shell
    server, the Claude CLI's Bash, Codex's shell), so an agent queries the catalog and the store directly; today
    the keys reach only the REPL (`units/wiring.py`, `sandbox/persistent.py`), so `data_catalog` is the only way in.
  - **Laundering hazard** once a shell holds a producer login: an agent can upload a file it found online and call
    `catalog.claim`/`catalog.commit` itself from `psql`, typing any tool, toolkit commit and environment fingerprint
    (`catalog.sql:310`); the reconciler then verifies the bytes by hash and may move "current" to it, so web data
    enters the trusted store as a toolkit product. A fix proposed, not ruled: every claim or commit by an agent login
    outside all of its recorded call windows is flagged `undeclared_write`, at the next call's close and at reconcile.
  - **Read attribution:** a call's store reads are the agent key's access-log lines inside the call's window
    (`store/records.py` `bracket`), so a shell command reading the store while a toolkit call runs (a background job;
    Codex keeps background shell sessions by design) adds a false parent to that call's receipt.

**Strict schemas** (2026-11-30): Anthropic's limits (20 strict tools, 24 optional and 16 union-typed parameters per
request) are checked by the quick tier only (`tests/test_schema_limits.py`, every seat and the worst case of every strict
tool together); `author_chain` uses 14 of the 16 union slots (12 nullable link fields, `coder_member`,
`colead_member`), so two more nullable fields in `ToolSpec`, a typed block or `turn_end` break every Anthropic holder:
a brief field added later is weighed against this budget first, and no `minItems` (DeepSeek strict refuses it);
Anthropic's undocumented grammar-size limit, Google's unpublished complexity budget and OpenAI's per-schema limits (two
orders of magnitude under) are unchecked; SDK runtimes send no strict flag over MCP.

**Compaction record (rows C1, P1, C2, 2026-12-02):** a record from an old-format ledger (Phase 2 "earlier summaries")
can exceed the cap at a turn boundary and fail that turn; calls folded past the index's 200 name no receipt, so one no
later call used may be lost (user ruling 2026-12-02); `view_receipt`'s provenance names origins past
`view_receipt_provenance_origins` (30) only by count; a run resumed across row C2 reads its older Anthropic server-tool
turns (tool search, web search) at their summed usage until the first fresh response (the characters-per-token reading
up to halved, the record measured up to twice its size); an SDK unit's trigger adds no estimate of the latest response
itself, which the shadow transcript already holds (our loop counts it; within the 13k forced margin).
**Providers:** Gemini is out of the live grid since 2026-12-01 (`tests/test_provider_matrix.py` `DROPPED_FROM_LIVE_GRID`;
the adapter is stale and left as is; bringing it back: `logs/dev/archive/tmp_20261202/tmp_research_gemini.md`). Streaming (row M1): Google's adapter
does not stream; a Responses attempt that fails mid-stream books nothing (usage comes only on its terminal event);
parked `author_bench`/`gate_bench` configs still set `max_tokens` and are refused at their next run. Test isolation: the
sentinel cannot attribute a change made outside a test's window; the helper/callback guard sees literal keys only.
Gemini parts captured twice, `thought_signature` [I8] unverified, `epoch` object refused (Google seats no
role that receives toolkit tools); OpenAI `phase` not replayed ("we don't change openai"); context editing
Anthropic-only and off (B12); tool-search activation lives in the history (Anthropic hides deferred tools, BM25 expands
≤ 5 schemas); key failover is per-org, keeps an in-flight coder's key, never rotates 401, retires keys per process,
leaves Google unwired; a cancelled document parse runs to completion (~40 s); media eviction is oldest-first, so one
near-ceiling document survives (size-aware eviction needs a ruling) [V-6]; capability is checked at
`ModelHandle.call`, tool-result figures planned by the adapter [V-2]; GLM writes `"null"` [I14]; nested `$ref`
unmeasured [I20].
**Billing (row U1, `observability`, `units` `DOCS.md`):** litellm's price map is community-maintained, so a wrong
entry meets no second source, and a new model can lag it by days (the launch then refuses its member); Chinese public
holidays lie outside DeepSeek's off-peak windows (booked at peak); a run launched before 2026-12-02 resumes priced at
the map loaded now (warned); a resume under another installed litellm version is not warned (the pin holds it); a
dead Codex thread's rollout is booked past a count of responses, not by response id (main's ruling B3).

**Long calls block a turn** (user 2026-12-03, deferred): a unit's calls of one model turn run in order (only
read-only ones concurrently), so a long toolkit call holds every call after it, a `rebrief` or `message` included (S7
run 1b: a worker's hand-off sat behind its 70-minute call); Claude Code and Codex run long work in the background and
return a handle at once. Background toolkit calls are to come; `wait_for_reply` counts a reply owed from the human, a unit the sender woke, a unit it texted while that unit
worked (until it texts back or either turn ends; kept in-process, so a resumed run starts with none), its children and
its open jobs; a wait is not woken when an owed unit ends its turn without replying (it runs to its timeout).

**Router (6a row S):** a crash before `run.start` leaves seat files a resume reads against their record, not a new
topology given; a child's report reaching the root after it filed waits for the human's next reply (by design); a kill
after the human's files were minted and before `run.human.reply` re-sends the report. **Delivery:** the image budget
applies per delivered report, not per turn; an earlier figure re-filed with the same hash is neither attached nor
named; a holder's chain labels count holder turns, and a kill after `analyst.lead.chain_state` repeats its lines; a
delivery fault after a filed report reaches the parent as "ended without a report"; a kill between a version's publish
(its `rev:dN` minted) and its `run.report` line publishes it again at the resume (the first receipts orphaned); the
liveness refusal sees a process only once its launch recorded it (`RunLaunch.start`). **Tests:** a worktree has no `.env`, so a test reading
the launch's `required_env` sets stand-in keys.

**Rebrief with children (6a row X):** untested: a parent regranted to an empty spawn list with spawned children,
resumed (`Spawner.restore`'s `_regrant_parent` tail); `analyst.md`'s re-brief paragraph is spanned on `spawn` only,
so an analyst holding children but no spawn list reads the conventions' rebrief guidance alone; a unit whose own spawn
list is empty is declared `regrant` with no `spawn` property; a reviewer with an empty spawn list may regrant its
starting children down to nothing (one call can strip the coordinator's spawn list and pipeline; kept, a parent
narrowing its child is legitimate). **Flaky under load:** three `tests/test_store_reconcile.py`
and `test_store_catalog.py` cases (pass alone) and
`test_compaction_layout.py::test_the_human_exchange_inside_a_cut_span_reaches_the_thread_tagged` (passes alone and 3
of 3 as a file at `-n 4`); a live cell skipped at 34 s when three cells started the local store at once (2026-12-02;
cause not established, not the restart race; the launch's xattr probe race is fixed, row L1).

**Pipeline target (6a row D2):** a target reached only through a spawnable template passes even when caps or the
overseer would block that spawn; grandchildren never count; a run launched before D2 resumes unchecked.

**Subtree stop (rows S1–S7; `units/DOCS.md`; reviews `logs/dev/reviews/SS*_subtree_stop.md`):**
- The call waits for the whole cleanup, up to `child_close_timeout_s` per step of each unit, leaf to root, so its wait
  grows with the subtree; Codex's `door_timeout_s` counts none of it, so a Codex parent's call on a large subtree can
  time out while the stop finishes in its shielded task (its checklist on `stop.end`).
- A text a subtree unit had not read is cleared (`inbox.cleared`); its sender is not told until its next text or
  `list_peers`.
- The subtree's toolkit-view marks are released at the run's end, not at the stop.
- The stop also waits for a grandchild's accepted turn, whose report reaches a parent about to be stopped (bounded;
  its delivery can start a resume the stop then cancels).
- A coding group's `unit.end` can precede a deeper grandchild's (main's ruling asks only "before its holder's"); a
  run `/stop` during a stopped holder's close can read "nothing to reset" on its checklist while the stop's reset runs.
- Pipeline (row S4): an adoption's environment build in a stopped holder's close can outlast `child_close_timeout_s`
  (then `spawn.close_timeout`, the shielded close finishing in the background, the group's `unit.end` after its
  holder's; the run's loop shutdown cuts it and a resume completes it); the shield and the per-link fault catch are
  untested; whether a CI run in flight in the holder's submit ends its jailed tests at the cancel is untested; a hung
  `git merge --ff-only` holds the toolkit lock under a cancel, as without one; the loop's shutdown cancelling a
  landing's wait for git leaves no land line (K8's reconcile at the resume reads the branch).
- A stopped holder's link whose toolkit or branch cannot be read closes `stopped`, uncommitted, though its commit may
  have landed (`Pipeline.close_stopped` at a resume; live, `Chain._landed` on an unreadable ledger, where the intent
  line is written first in-process; a git lock or undeclared toolkit refuses the resume first).
- A kill inside `Spawner.complete_stops` between a link's record and its close line writes a second link record at
  the next resume (its `commit` receipt minted once); `complete_stops` killed and resumed again is untested.
- A stopped asker's open question to the human is told unanswered at a resume as that unit (an inbox put and
  `channel.reply.unanswered` after its `unit.stop`; nothing reads them).
- The interrupted call of a stop the resume completed reads "its cleanup finished at the restart" without naming a
  step its resumed `stop.end` records undone; a stopped seat whose model no longer resolves at a resume reads
  "unknown model" in `list_peers` (`Spawner._seat_model` swallows the error; display only).
- The benchmark loop `drive_authoring` nests a loop on the same unit and overwrites its `turn_state`, which the stop's
  wait for an accepted turn reads (benchmarks only).
- Oracle `Run.stop` (row S6): `HOLD` outside `Run.stop` waits for ever; a run incident during `Run.stop` surfaces as
  a raw cancel; a driver parent's warning is never cleared between calls (implausible: each child is stopped once);
  clause 2's no-later-call check waits a fixed 0.2 s.
- Live (row S7, `tests/test_live_blue_subtree_stop.py`, `logs/dev/subtree-stop/`): run 2a (our own loop, lead's model
  decided the stop) passed, $1.36; 2b (worker and helper on claude-agent-sdk, plain test-session briefs) passed,
  $0.46; openai-codex not run. On claude-agent-sdk a toolkit call the door answered "not run" at the stop also
  records its killed process's late result and mints a failed receipt (accepted, user 2026-12-04; a `/stop` item).

**Invariant freeze** (`tests/invariants/`): the report lock is not separately observable (the batch or resume guard
refuses first; only its minting of a brief no link closed is frozen); not frozen: `synthetic` propagation; observed: `search_literature` and `text_search` mint no receipt though
`NOT_EVIDENCE_NAMES` lists one; a `commit` receipt's `commit_sha`/`toolkit_commit` stay empty (the record holds the
SHA); a product records no parent receipt. The drivers run with `compaction_cold_min_tokens` 30,000 (production
20,000; step 6 K6) because their scripted lead and worker turns sit near 20,000 tokens: a turn-boundary fork there
would run model calls no script holds. Scripted tests outside the drivers keep production's floor, so prompt growth
there can still run past their scripts.

**This machine** (moved 2026-11-21 to `/home/tomth/AR`)
- **Set up 2026-11-21:** HEASoft 6.37.1 (HEASARC conda, XSPEC 13.0.1, python 3.14, + `mcp`) at `~/astro-software/heasoft` as the human `astropy` env; CALDB (IXPE, NuSTAR, geomag) at `~/astro-software/CALDB`; local store under `ar_runtime/store{,.d,.run}`; fixture paper in `ar_runtime/papers/`. **Absent:** `/data/fzhou` (test data, relxill), `lualatex`, XSPEC model data (`ftgetmodeldata` when needed; the toolkit's models need none), a compiler for relxill (the slow fits and `boot.py` report it not loaded); `envs/xspec` re-locked for 6.37.1 / Python 3.14 (toolkit `efff693`; PyXspec loads gsl, fftw, icu and tcl from the HEASoft prefix, which the external's stamp does not cover, §9.6 accepted risk), xspec_utils' Cyg X-1 refusal test marked `slow` (`3826205`); preflight `toolkit_data_sets` fails until every declared data set is stored. `test_live_blue_ref_chain.py` and the provenance-html worker cells need the IXPE data.
- **Known non-live failures:** none (2026-12-17, module test_health: the google-genai census and the unknown-tool
  exit 127 pass).
- **Live cells to re-check:** run on the 6a-tails code (2026-12-02/03, `logs/dev/l6a-tails/`): compaction B9 ($0.80),
  `test_live_loader_authoring.py` 2 of 2, the vendor cell on all five vendors (DeepSeek on `deepseek-flash`) with
  their replays, coder-wait's 10 mechanism cells, the coordinator's wait and its stop while parked, and the configured
  coordinator's real authoring cycle (passed 12-03, $15.80; its committed tool reads `_rej` event files, which an agent makes
  as a reduction step of a real analysis, user 2026-12-03). Earlier:
  report form, channel, lead and row VB's cells passed (LVB2, step 6's close); the co-lead's verdict path ran live (LV6,
  the 12-03 real cycle), its own cell still needing NICER 4690010101 in the store. Ported at
  6a row LV2 and unrun live: `red_coder_pressure`, `stop_mid_drive`, `pipeline_holder`; needing data absent here:
  `seat_probe` cell 3, `provenance_html`, `ref_chain`, pressure `product-*`, and the reviewer cells needing a PDF
  (`lualatex`) or `/data/fzhou`.
- **Row VB here:** the LaTeX boxes are tested as strings only, never compiled (no `lualatex`).

**Benchmarks:** parked (ruling 2026-11-10): not collected because their briefs name the retired observation fields and
`config/observations.yaml`; they move to store records at the next rerun (a new baseline); the 2026-08-26 pruning cache
leak stands as ruled.

**Unit REPL module (2026-12-04; `units`, `sandbox` `DOCS.md`, reviews `logs/dev/reviews/unit_repl_*.md`):**
- A REPL that dies at boot, or a human abort during a first boot, is kept as `ReplStartFailed` for the unit; the ready
  wait is bounded by `default_timeout_s` (300 s); a catalogue error is raised before the turn's record (O1-fix F8).
- Co-lead (row C1): `unit.turn.start` records the submission's worktree path, removed at the link's close (D4; the
  reviewed patch id is not recorded); the landing re-review now runs tests and a CI store under the toolkit's lock,
  holding it longer (D5); an `envs/` change is not built for its shell (F2); data tests skip in its shell (F13); the
  standalone review hook leaves stray run folders (F11); its review task is minted without paths, ids or times (the
  path rides in the turn's system text), so a parity fixture holds it.
- Run stop (row TT, `logs/dev/reviews/TT_test_time.md`): a run /stop's child close (`Spawner.close`) does not wait for
  an accepted `turn_end` as a parent's stop does, so a delivery can be cut; a resume of the stopped run re-issues that
  child's brief under its key (`Spawner.resume_children`: no `spawn.report` of the key), whose record delivers the
  report once; Codex has no pre-tool hook, so its own tools in a request read after the stop can run before our
  interrupt (the `after_accept` class); libyaml's error marks carry no source snippet, so a malformed seat, topology or
  toolkit YAML is reported with less context (values identical; parse equality pinned for `config/` only).

**Output cap and harness login (module auth_cap, 2026-12-05; `models`, `units`, `sandbox` `DOCS.md`, reviews
`logs/dev/reviews/auth_cap_*.md`):**
- A response can reach 128k output tokens (up to ~$6.40 at Fable's output price, against ~$1.05 before); whether
  vendor-compatible Responses endpoints report `incomplete` is unverified live; a CLI forwarding a call cut at its
  output limit is the CLI's own business, unmeasured (R4).
- The Codex session's `auth.json` copy is readable by its own shell (F2, accepted); a Codex failover starts a new
  app-server and thread, so its first request misses the cache; a Claude 429 on the login without a reset blocks the
  login for the process; the coder fails no login over mid-turn (its next session takes the key); login refusals are
  process-scoped, so a resumed process tries the login once more; a Codex launch refresh is tested only against a
  stand-in app-server; the Codex usage-limit reset is read from the SDK's private notification queue
  (`_router._global_notifications`, review #10), to recheck at each Codex upgrade; live probes wait for the
  operator's logins.

**Agent map (step 6b; `ui/server`, `ui/web`, `run_access`, `hitl` `DOCS.md`; reviews `logs/dev/reviews/ui_*.md`):**
- A ledger from before `run.end` reads `died`; the run lock is per host on NFS (`local_lock`); a UI answer carries no
  files; the CLI's `input()` is left waiting when another front-end answers; a resume blocks up to 2 ×
  `run_launch_wait_s`, a later refusal recorded `run.end {status: refused}`; a posting channel whose first notice
  raised writes it twice; a UI-only ledger from before row T4 re-records its restart alert once at resume.
- The UI server's residuals are in `ui/server/DOCS.md` (a sign-in token reusable until restart; a report tab's
  `window.open('/')`); a recorded topology or request in an older shape is refused (409), never migrated.
- The browser does not test the runs-list refetch after a launch answered 500 (Vitest does; the run shows at the
  10 s poll anyway).
- Look gaps against the mockup bound by the contract: no "You" node above the root in the design map; run and
  overseer cards show status only; stop and resume
  confirmations are centred dialogs; the read-only composer keeps its disabled controls. `report.html`'s provenance
  prints the toolkit's root path (wrapped).
- ui_attention residuals (`logs/dev/reviews/ui_attention.md`): a team too wide to read beside an open panel at
  1280 px and up shows the selected node at zoom 0.8, the rest a pan away; below 1280 px the panel covers the
  thread (needs you stays on the node, the sidebar and the title); a refused steer sent from Telegram or the
  terminal shows its reply on that channel only; a session read scans the ledger twice.
- The full non-live suite takes 13:52 at `-n 4` (over the 10-minute target; the browser tests ~1 min at `-n 2`).
- Launch ping (`hitl/DOCS.md`): an edge whose run control is already stopped passes the ping with the stop text
  (one edge reused across `run_research` calls only); an answer at the window's last instant is followed by
  `channel.reply.timeout` and a refused launch. A run's page and link name its question only from `run.start`, so a
  launch waiting on its ping and a refused launch show the run id there.
- `requested_by` has no reader yet; a UI-launched run resumed at the shell records `cli` on that resume.
- Live LV6b (2026-12-08, `logs/dev/lv6b/`, $8.52 over five attempts): production met steps 1–8 per the ledger
  (launch on `ui` alone with no ping, watch, session, steer, `/status`, stop, resume, stop); the cell recorded FAILED
  on its own design (its step-7 check wanted a new `unit.turn.start`; a resumed unit goes on in its turn); its fixed
  verdict (`ledger_verdict`) replayed on the saved ledger passes. Run 1 found a production defect: a `--human ui`
  launch was refused by an unanswerable ping (fixed by the rulings above).
- **Deferred** (user, 2026-12-07): a live catalogue of each provider's offered models (strings and prices) for the
  human and for agents choosing a child's model.

**Monolith modules** (user 2026-12-05, noted, no work now): `agents/react.py` (4,945 lines) holds every tool's
definition and executor, the report workspace and its checks, the coding pipeline's tools and their strict-schema
builders, and the three tool providers (§9.9's deferred "tool sets composed per definition"); `agents/roles.py`
(1,963) the role base class and the three role classes with their turn adapters. A split by concern (a pure move,
guarded by the oracle and the full suite) with the providers composed into tool sets is one module of its own.

**Housekeeping after Phase 3** (user, 2026-12-04, parked): working conventions move out of CLAUDE.md and git into a
local, untracked file beside the memory items (§3's "Coding subagents" and process items, §13 "This machine", their
changelog lines); CLAUDE.md keeps repository information and the working rules every contributor needs.

**Co-lead shell and the stop (module colead_shell, 2026-12-16; `logs/dev/reviews/colead_shell.md`):** a cancel during a
throwaway CI store's start waits for that start (bounded by the store's start and join limits; no verdict recorded);
an outer cancel of a co-lead review shell's close may remove its `/tmp` under a server still exiting; the co-lead's
call stamps name the submitted worktree as toolkit root (it cites nothing); one-RPC windows: a halt during Codex's
`turn_start` sends no interrupt, a Claude interrupt may precede the query write (the teardown's disconnect ends
either); a submit cancelled during the co-lead's review leaves `submits_used` +1 in memory, shown in the run-end link
record (a resume reads `pipeline.link.counts`, which has none). Parked: CIStore relay "Task was destroyed but it is
pending!" (87 records in S7's backend.log, one burst per CI test run's end); two deterministic reproductions against
the real gateway pass; trigger not identified, no fix without a reproduction. Flaky under load (2026-12-17, module test_health: 28 rounds
of the list under 6 CPU hogs and 4 full suites at -n 4): `test_store_reconcile.py` never_adopted (0 of 28, 0 of 4;
failed once in small_defects' full run) and takeover…stays_flagged (0 of 28, 0 of 4);
`test_unit_processes.py::test_a_units_tmp_is_shared…` (0 of 28, 0 of 4; 1 in ~27 in dev_small);
`test_store_servers.py` held_set ready bound (the S3 gateway slow to answer under load; not rerun); the vitest
NewRunPage D2/D3 and LaunchNav N1 render tests under 5 s before the 15 s limit (now owned by the web suite). Fixed and
off the list: the oracle snapshot's Vite cache write, the stop missing the Claude coder's turn, the env heartbeat
order, the web suite's 5 s limit, `test_unit_driver` door-then-native. Test harness: `tests/test_store_catalog.py`'s Postgres fixture errors (`initdb` not found)
instead of skipping when the conda env's `bin` is not on PATH.

**Found in S7 (2026-12-17), open:**
- **A link record can carry no reason.** `units/pipeline.py` `_record_link` writes `reason` = `MergeFlowResult.reason`, which defaults to "" (`schemas/merge.py`), so a failed or needs_human result with no reason gives a link record with none; the link panel reads "no reason recorded". Fix site: the writer, so every uncommitted result names its reason.
- **UI residuals (ui_harness, ui_dock):** the map legend wraps on a narrow pane; a fault between the route's return and the run's finished record could clear the steers of a run that is then resumable; the dock's jump line covers the newest ~34 px until the next scroll; the dock's observer stub never reports on observe, so the browser's first callback is untested.
- **The commit stage does not retry.** Every other pipeline stage retries its own passing infrastructure failure (module stage_retry); the commit needs an idempotent landing (detect a commit already on the branch) and a transient class for git errors first.
- **A human's words wait behind a holder's blocking call.** `submit_for_review` holds the holder for the gate plus the review (~10 min in S7). Steers (03:10, 03:13) and the human's answer to the holder's own question (03:21) were delivered only when the call returned. The edge from the human into a busy holder has no path during that call.
- **flag_generation residuals** (`logs/dev/reviews/flag_generation.md`): the v4 upgrade gives a v3 stamp delayed past a retry the retry's generation (once); `unverified` from a failed state is product-level; a unit ending with a claim release pending leaves the claim until its lease ends; a killed call's complete production is adopted only when the runtime died and was not resumed within the lease; the release's raced-commit skip is untested; when shells get store keys, a background shell job's claim would be given up at the unit's next call; `store/records.py`'s 10 s statement timeout is a constant, not a setting.
