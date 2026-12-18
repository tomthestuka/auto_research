# `auto_research/` — orchestration package

## Purpose
Top-level Python package for the orchestration half of the system: the research loop, the unit
(harness, guard, definitions), the roles' code, schemas, providers, provenance, the data stores,
storage and the literature sources. The runtime **cannot** modify this code; new domain tools land
in the sibling toolkit through the gated coding pipeline (CLAUDE.md §2, §8).

## Architecture
A src-layout package. Submodules (CLAUDE.md §8 is the tour; §9 the Phase 3 build order):

| Submodule | Step | Role |
|---|---|---|
| `config_paths.py` | — | Where the four config files are, resolved when asked for. `config_dir()` answers with the repository's own `config/` unless `AUTO_RESEARCH_CONFIG_DIR` names another, so a process can be run against a different configuration and every reader agrees. Before it, eleven modules each computed the location relative to their own source file. |
| `env.py` | — | Launch-time `.env` loading and required-env check (`check_required_env()`, whose model-key requirements are **derived from `config/models.yaml`**: one group per provider a role is configured with, or the exact variable a member names with `key_env`); small `orchestration.yaml` accessors (`runtime_data_dir`, `papers_dir`, `sandbox_call_timeout_default`, `provider_retry_policy`, `model_call_timeouts` (the streamed model call's silence limit and attempt backstop, `model_*_timeout_s`), `runtime_context_usage_timeout_s` (how long the driver waits for an SDK runtime's own context figure), `runtime_timeouts` (the runtime's own waits, `RuntimeTimeouts`, config/DOCS.md "Runtime waits"), `compaction_config` (the `compaction_*` keys, read per call), `private_variables` — `{variable: separator}` from `env_externals.<name>.private`, refused unless a variable name and a non-empty separator, a name outside `_RESERVED_PRIVATE`, and declared once, also up to case). |
| `setup.py` | — | The install-script Python stage (`python -m auto_research.setup`, run by `install.sh`): discovers defaults, prompts (interactive `questionary`) or reads `--answers` (headless), then writes the gitignored `config/orchestration.yaml` from its `*.example` template (deriving `agent_fs_allow` from the answered paths) and runs the preflight smoke test. |
| `preflight.py` | — | Launch-time **checklist** (`Preflight` / async `run_preflight()`): runs every launch precondition (all no-LLM but the last, `member_media`, one tiny image and PDF per chat member, Z1e), and carries a warning tier (`PreflightWarning`) for a precondition that is satisfiable but never proven live — the launch continues and the caution is recorded (`.env` shape, API-key fallback usability, runtime DB schema health, author↔reviewer decorrelation, toolkit git identity/branch, the data stores, human environments, the default environment's private variables and `probe` stack smoke-test, human-channel ping) before any model client is built. |
| `hitl` | 5 | The human channel and the quick channel between seats (`SeatRouter`): the injectable `HumanHandler`, the Telegram/CLI/Slack connectors (WhatsApp deprecated), the resolver, slash commands and the launch-time channel ping. |
| `schemas` | 1 | Pydantic v2 message protocol between agents. |
| `models` | 2 | Provider abstraction + role→model registry from `config/models.yaml`. |
| `observability` | 3 | LangSmith tracing + per-call cost logging hooked into the provider layer. |
| `storage` | 4 | SQLite layer (papers, memory, query_log; embedding column reserved for Phase 2). |
| `store` | P3 0b | The data stores (S3 objects + a Postgres catalog): the `stores:` block, a local store's servers (versitygw + IAM, Postgres) started by the runtime, the `store_*` preflight items, per-agent keys (`keys`), the catalog (`catalog`, `query`), receipts from the store's records (`records`), the reconciler (`reconcile`), the CI pipeline's throwaway store (`ci`) and the human's CLI (`python -m auto_research.store`). Its own `store/DOCS.md`. |
| `sources` | 5 | `QuerySource` interface + `arxiv`, `nasa_ads`, `web` (Tavily) modules. |
| `retrieval` | 6 | `RetrievalBackend` (text search now, vector search stubbed). |
| `harness` | P3 1 | The guard-free agent loop every unit runs on: tool registry and dispatch, budgets and the grace window, fault containment, context management and compaction (`harness/DOCS.md`). |
| `guard` | P3 1 | The MTA rules as hooks and tool sets beside the harness: the one exit and the report tools, the quick channel, the tool-boundary guard (input validator, receipts) (`guard/DOCS.md`). |
| `units` | P3 1 | The unit and its definitions (`config/units/<name>.yaml`): the loader, the name registries, `Unit` the three unit roles subclass, the spawn registry (`units/DOCS.md`). |
| `agents` | 7-8 | The three unit roles (reviewer, librarian, analyst) as thin `Unit` subclasses, the bare loop host of the co-lead and the status monitor, the in-process tool providers, the report editor, the session history and the roles' side of compaction. |
| `provenance` | P2 | Receipts, the run's receipt store, the evidence predicate, citation grounding, the input validator's argument kinds. |
| `report` | P2 | The report renderers (LaTeX, HTML) and the publish step. |
| `toolkit_contract.py` | P3 0a | The one seam through which the orchestration reads a toolkit (`toolkits:`). |
| `run_control.py` | P2 | Run-wide control: per-seat inboxes, `/stop`, resumed seats, coding sessions, store keys. |
| `run_lock.py` | P3 6b | The run's one liveness fact: a kernel lock its process holds, read without taking it. |
| `run_access.py` | P3 6b | The one runtime module the UI server imports: a run's state, records and actions. |
| `graph` | 10 | The run path: the topology of starting seats, each seat's wiring, the router (the root's turns and the human edge), instance identity, teardown, resume and detached runs. |
| `sandbox` | 11 + Phase 2 | Persistent jailed REPLs and the shell server, the toolkit registry, environments, the jail, and the coding pipeline (author harness, CI pipeline, co-lead review, commit). |
| `monitor` | 12 | Async-safe run monitor with 1-10 chatter, JSONL logs, and team-block Markdown reports. |
| `cli` | 12 | `python -m auto_research "..."` entry point. |

Async-first throughout ([CLAUDE.md §10](../../.claude/rules/testing.md#10-tech-stack--conventions)).

## Interfaces / Contracts
- Package exports its version as `auto_research.__version__`.
- Package exports monitored library entry points: `run_research()` returns a
  `ResearchRun` with final state and monitor; `run_request()` remains the
  verdict-only compatibility entry. They (with `run_research_nohup`, `RunDied`) are imported from
  `auto_research.graph` on first access (module `__getattr__`, PEP 562; step 5 W1), so importing a
  unit, the guard or the harness loads no pipeline.
- Package exports `RunMonitor` for notebook and test instrumentation.
- Each submodule documents its own interface in its `DOCS.md`. Cross-module
  contracts go through `auto_research.schemas`.
- `auto_research.config_paths.load_orchestration_config(path=None) -> dict` — the configured
  `orchestration.yaml` read per call (a missing file raises, naming how to make it); moved from
  `graph.runtime` (step 5 W1) so units and the sandbox read it without importing the pipeline. A
  test standing a configuration in patches it here (`graph.runtime`, `units.wiring`, `sandbox.jail`
  and `sandbox.registry` read it through this module's attribute).
- `auto_research.config_paths.load_yaml(source) -> Any` and `YAML_LOADER` (`yaml.CSafeLoader`) — the one
  way the runtime parses a YAML text or stream (row TT, main's ruling 2026-12-04): what `yaml.safe_load`
  gives, parsed by libyaml's C parser (~13x faster; configuration is re-read at each call by design, so
  the parse sat on hot paths: ~350 s of the oracle's 1,081 s of test time). A PyYAML without libyaml
  fails at import (`environment.yml`'s conda-forge `pyyaml` links it; pinned by
  `tests/test_config_paths.py`). A loader of our own derives from `YAML_LOADER` (the capability table's
  duplicate-key loader). The installer (`setup.py`, frozen) keeps its own `yaml.safe_load`.
- `auto_research.config_paths.config_dir()` / `orchestration_yaml()` / `models_yaml()` /
  `code_gate_yaml()` / `model_capabilities_yaml()` — the configuration
  directory and the four files in it, resolved **per call** (the capability table, Z1d, describes
  models and is copied unchanged into any other config dir). Unset, they are the repository's own `config/`, which is every
  ordinary run. `AUTO_RESEARCH_CONFIG_DIR` overrides them, and being an environment variable is
  the point: the sandbox REPL, the author harness and the gate's test runner are subprocesses that
  inherit it, and two of the three are not Python, so nothing process-local could reach them.
  Setting it before the process starts is also what makes the four `lru_cache`d readers harmless —
  and those now key on the resolved path rather than on nothing, so a test that moves the directory
  is not served a stale answer. The installer is deliberately not routed through here: it writes
  the live configuration *from* the tracked `.example` templates, which live in the repository
  whatever a run is configured with. Secrets likewise stay at the repository root — an API key is a
  property of the machine, not of the experiment.
- `auto_research.env.check_required_env()` loads the repo-root `.env` (`env.load_env_file`, the one load,
  which `run_research` also makes before it builds the human handler, [F31]) with
  `override=False` and validates required keys before SDK clients are constructed. The source keys
  (ADS, Tavily) are fixed; the **model keys are derived from `config/models.yaml`** — a provider a
  role names implies its SDK's variable (`provider_key_aliases`, which derives the standard name
  from `models.keys.env_var_names` so the launch check, the key pool and the author harnesses
  cannot disagree), and a member naming `key_env`
  requires exactly that variable, which is how the coder harnesses' vendor keys become a launch
  requirement. A run therefore requires the vendors it actually calls and no others, and the
  failure names the member that wanted each missing key. An unreadable config falls back to the
  historical three rather than relaxing to nothing.
- `auto_research.preflight.run_preflight(*, human_handler=None, monitor=None)` (async) is the
  launch-time entry that runs the whole deterministic checklist (registered via
  `build_default_preflight(human_handler)`): `check_config_keys` (no retired `orchestration.yaml`
  key, each named with what to do instead, `RETIRED_KEYS`: `test_data` and `gate_readonly_roots` point
  to the toolkit's `ci.yaml` `data_sets`; `agent_fs_allow` is read by nothing since step 3 L1d,
  and a root over this repository is refused by `reach_excludes_repo`),
  `units.run.check_restart_intensity` (`restart_intensity` reads: whole numbers, `1 <= failures <= window`),
  `check_required_env`,
  `models.keys.check_api_key_fallbacks` (an optional `<PROVIDER>_API_KEY_FALLBACK` is usable —
  not blank, not identical to the primary, not set without one; runs right after
  `check_required_env`, which is what loads `.env`),
  `models.logins.check_harness_logins` (`harness_logins`, row AUTH: a member on its own vendor's
  official harness has a readable login or a key; a stale Codex login refreshed once),
  `models.capabilities.check_member_capabilities` (every configured member's model has an entry in
  `config/model_capabilities.yaml`, Z1d),
  `observability.prices.check_model_prices` (after it: the price map litellm loaded, its version,
  source and revision and every configured model's entries, bound to the run's cost meter and recorded
  on `run.start`; a member litellm cannot price is refused, naming it and litellm's version; a resume
  prices each call at the recorded entries (nothing is registered into litellm's map); a map litellm fell back to, or a resume whose launch recorded none,
  is a warning),
  `models.media_probe.check_member_media` (registered last: every distinct configured chat
  member answers one tiny image and one tiny PDF through the real call; paid, its cost on the
  ledger, not sent once an earlier check failed; Z1e),
  `storage.check_database_health` (the runtime SQLite DB exists with its full schema,
  created if absent — so a fresh run's first `text_search` can't hit `no such table: papers`),
  `sandbox.review.check_author_reviewer_decorrelation`,
  `sandbox.jail.check_os_jail_available` (this host runs the bwrap jail; every runtime process runs
  inside it, so a host that cannot is refused with the reason, D25) and
  `sandbox.jail.check_os_jail_harness` (the author harness's CLI is reachable inside it),
  `units.runtimes.claude_agent_sdk.check_pdf_pager` (`pdf_pager`: a unit reading papers on
  claude-agent-sdk finds the host's `pdftoppm`, from `poppler-utils`, inside its agent jail),
  `toolkit_contract.check_toolkit_contract` (the `toolkits:` block validates, each root is a
  directory holding the template package and a `README.md` at its root and in every package, the
  domain briefing the roles read — every runtime path hint derives from the contract — and no two
  declared toolkits hold one top-level package or one `envs/<name>`),
  `toolkit_contract.check_toolkits_git_identity` (`toolkit_git_identity`: every declared toolkit
  checkout has a git commit identity, `merge_flow.check_toolkit_git_identity` per toolkit, so a
  runtime tool commit can't fail mid-flow whichever toolkit a grant targets),
  `store.health` (`store_config`, `store_servers`, `store_admin`, `store_buckets`, `store_catalog`,
  registered after `toolkit_manifests`: the `stores:` block, a local store's servers started and
  answering, the admin key, every bucket versioned, the catalog's schema; `store/DOCS.md`), then
  `store.reconcile.check_store_integrity` (`store_integrity`: no recorded object of a committed or
  verified product missing or changed on disk; checks only), `store.ci.check_ci_leftovers`
  (`store_ci_leftovers`: a notice, never a failure, naming the CI pipeline's leftover throwaway folders,
  their size and `python -m auto_research.store ci-sweep`),
  `sandbox.registry.check_toolkit_manifests` (every package of every declared toolkit's `package_glob`
  exposes a `TOOL_MANIFEST` and keys each tool `<name>.<package>.<tool>`, and no two tools reach a
  model under one function name; a failing one would reach the analysts as missing tools and nothing
  else), `toolkit_contract.check_toolkits_clean` (`toolkit_branch_clean`: every declared toolkit on
  its authoring branch with a clean tree, `merge_flow.check_toolkit_branch_clean` per toolkit),
  `toolkit_contract.check_toolkit_ci` (`toolkit_ci`, after it, step 6 K3: each toolkit's `ci.yaml`
  reads, and holds no job whose test path lies inside a package or `envs/`, no name equal to one of
  `schemas.merge.GATE_JOBS`, no `marks` pytest cannot compile, no environment the toolkit does not define, no test path the checkout
  lacks; every test folder outside the packages, a `tests/` at the root or in a top-level folder, is
  named by a job), `toolkit_contract.check_toolkit_data_sets` (`toolkit_data_sets`, after it, module
  data_sets: every `data("<name>")` mark declared in its toolkit's `ci.yaml` `data_sets`, every declared
  set pinned to a current product of the run's store),
  `units.definitions.check_unit_definitions` (`unit_definitions`: every `units/<name>.yaml` loads and
  each role class has a definition, so a bad one fails at launch rather than at a seat's first turn),
  `graph.runtime.check_topology_file` (`topology`: the configuration's `topology.yaml`, when present,
  passes the launch's seat checks), `toolkit_contract.check_toolkit_grants` (`toolkit_grants`, after it: every declared toolkit is a
  git checkout whose HEAD commit reads, with a package holding a non-empty `TOOL_MANIFEST`, and every
  executing definition names at least one toolkit; the failure names the units naming the toolkit, the
  toolkit and what is wrong; branch and clean tree are `toolkit_branch_clean`'s),
  `env.check_human_envs` (each `human_envs` prefix has a Python; every toolkit definition's `base`
  is declared), `check_private_variables` (each declared private variable is set, with its
  separator, by each declared toolkit's default environment's activation, read back by
  `runner.analysis_activation_env`),
  `sandbox.runner.check_analysis_probe` (runs each declared toolkit's default environment's `env.yaml`
  `probe` as a unit's REPL on it starts, inside the jail; no probe, nothing runs),
  `sandbox.gate.check_toolkit_ci_base` (`toolkit_ci_base`, after `analysis_probe`; step 6 K3
  follow-up, ruling C1: each job of each toolkit's `ci.yaml` runs once on the launch commit through
  the CI pipeline's jailed runner, in its environment; a job failing there, selecting no test, or
  whose environment does not build, or whose every selected test skipped (ruling C1), refuses the
  launch, naming the toolkit, the job and its failing tests, so no coder is charged for a broken base; slow: it builds the job's environment, cached by
  definition), `units.wiring.check_shell_servers` (`shell_server`: each declared toolkit's shell server started once in
  its default environment inside the jail, listed and closed; the listing is what every unit's shell
  declares, since units start their processes at their first turn), and — when a channel is
  resolved — `hitl.make_human_channel_check` (pings the channel, green only on a reply). `run_research()`
  resolves the handler then awaits this before any LLM; aggregates every failure into one
  `PreflightError`.
- `auto_research.env.env_names_set(names) -> set[str]` — which of `names` a launch would find set: non-empty
  in this process's environment or in the `.env` `check_required_env` loads (python-dotenv's
  `dotenv_values`, the same file); names only, nothing set in `os.environ` (row B2, main's ruling).
  `RuntimeTimeouts.ui_check_s` reads `ui_check_timeout_s` (60).
- `auto_research.toolkit_contract` — the toolkit contract: every fact the orchestration relies on
  about a toolkit, read from the `toolkits:` block of `orchestration.yaml` (one or more toolkits, side
  by side: each unit runs the ones its definition names, an executing unit at least one, the first its default). Code reads the toolkit root, package glob, template package, authoring
  branch, fast-test selection and the declared name through it only. The declared name decides
  evidence (`is_toolkit_receipt`, used by `provenance.store.is_evidence`, Phase 3 step 2): a receipt
  records the toolkit whose tool minted it (`owner`, `Receipt.toolkit`), and it is a toolkit result
  when that toolkit is declared in this run's contract and the receipt stamps a toolkit commit (a
  receipt minted before the field is read by its producer's first segment). The check is run-wide; a
  resume whose stored receipts recorded a toolkit the contract no longer declares is refused
  (`check_resumed_toolkits`, called by `run_research` before the preflight). A name that is no identifier,
  or equals or prefixes a harness producer (`provenance.store.HARNESS_PRODUCERS`), is refused when
  the contract is built, so no configuration widens evidence to what a role only read (§2b).
- `auto_research.run_lock` (row L, user ruling 2026-12-07 (a)) — the run's one liveness fact: its process holds an
  exclusive Linux open-file-description lock (`fcntl.F_OFD_SETLK`) on `<ledger_dir>/run.lock` for its whole life,
  released by the kernel when the process ends however it ends. `hold(run_id)` (a context manager, re-entrant in one
  process through a process-wide table, released at the outermost exit; `RunStillRunning(run_id)` when another
  process holds it); `held(run_id)` / `held_at(path)` ask without taking (`F_OFD_GETLK`), so a reader never makes a
  starting run find its lock taken, and create nothing; `gone(run_id)` (its lock file here, nobody holding it: a run
  with no lock here, of another runtime dir or from before the lock, is not known ended); `lock_path(run_id)`,
  `lock_beside(run_dir)` (a run's lock from its workspace path, as `workspace.record_beside` derives a record), `LOCK`.
  The descriptor is close-on-exec, so no process the run starts keeps the lock. Wheels checked: `filelock`,
  `portalocker` (`flock`, no probe that takes nothing). Residual (ruled): on an NFS data dir mounted
  `local_lock=flock|all` the lock is per host.
- `auto_research.run_access` — the one runtime module the UI server imports (step 6b, contract B). It
  gathers production's functions and re-implements none; every return is a `schemas.run_view` model or
  JSON data. Paths and ids: `ledger_path(run_id)` (`workspace.resolve_record`), `socket_path(run_id)`
  (`ledger_dir/ui.sock`), `run_id_for(request, topology)` (`graph.detached.resolve_run_id`, `auto`),
  `new_run_id()` (uuid4 hex, 32 characters; the one function `run_research` mints an id with). State:
  `is_running(run_id)` (`run_lock.held`: the run's process holds its lock, row L);
  `run_summary(run_id) -> RunSummary`: `running` while its process lives, else the last `run.end`
  (`monitor.events.RUN_END`) decides, a `refused` one skipped (`finished`, `stopped`, `failed`); a ledger
  whose last row is no `run.end` reads `died` (a ledger from before `run.end` too: a residual), one holding
  only refused ends `failed` with that error, or `died` when it holds a `run.start` (a started run whose
  later attempts were refused); no ledger `absent`; question and attendance from `run.start`, the channel
  its name (`none` unattended; the recorded handler class mapped by the channel table, a handler's own
  `channel_name` first; `ui` is row H's `hitl.edge.HumanEdge`), cost the last row's `cost_usd_total`,
  `resumable` = not running, not finished, a `run.start`, a channel a detached resume reopens and
  `graph.router.resume_refusal` None and a recorded request today's `ResearchRequest` reads, `reports` the `run.report` versions; `runs()` every run with a ledger,
  newest started first. Content: `rows_from(run_id, offset, needles=()) -> (rows, next_offset)` (`read_rows` bounded at
  `ledger_end`: a follower reads only complete new lines; with `needles`, only the lines holding one are parsed and
  returned, the offset still moving past every complete line); `open_questions(run_id)` (seat questions,
  `channel.message` to the human, open per `hitl.router.open_queries`; report questions, `run.human.sent`,
  open until `route_replay` holds a reply or an end for the version; a coding agent's, `coder.ask_human` with
  its `query_id` (row L, main's F3 tail), asked by `coder`, open until a `hitl.router.QUERY_CLOSED` line or
  `coder.ask_human.unattended` names the id); `session(run_id, instance) ->
  SessionView` (`agents.history.turns_for`; a model's text as segments, its citations boxed; a text the
  unit received, a user message or a tool result, plain but where it holds a delivered text the runtime drew
  boxes in, shown by the segments its `inbox.put` recorded (found by the text they print,
  `bindings.print_segments`; main's rulings 1 and 4, row T2: a ⟦ ⟧ a model typed into a tool's output or the
  compaction record reads as the plain text it is); the system prompt as written; `cost_usd` the instance's spend by `monitor.metrics.run_metrics`); `run_topology`, `reports`; `receipts(run_id)` the run's whole store read-only (view
  is global). Design: `schemas()`, `seat_schema()` (`definition` an enum of the templates, `edits` every
  definition field but `name`, `edits.model` an enum of the unit-facing roles, `units.spawn.choosable_members`, as `<role>` and
  `<role>/<member>`), `templates()`
  (the configuration's definitions less `RUN_ONLY_DEFINITIONS`), `models()`, `default_topology()`,
  `channels()` (every name of the one channel table, `hitl.resolve.CHANNELS`, available when
  `hitl.resolve.channel_problem` finds nothing, its words in `why`: `cli` never, a connector while every variable
  its entry names is set where the launch finds it, `env.env_names_set`, names only); `_channel_of` maps
  `run.start`'s recorded class name through the table (`channel_named`), `None` for one a detached run cannot use. Check and actions:
  `check(request, topology, channel) -> [Problem]` (`python -m auto_research --check <file>`, row C: exit 0
  with `[]`, exit 1 with at least one problem; any other answer, a crash's exit 1 with no list included, raises, as does no answer within
  `ui_check_timeout_s`, `env.runtime_timeouts().ui_check_s`);
  `launch(request, topology, *, channel="ui", run_id=None, new_id=False) -> run_id` (`LaunchRefused {path,
  message}`, a `ValueError`, the one refusal of a launch problem naming a path (the UI's 422): `/run_id` for an
  id `graph.detached.check_run_id` refuses (path-safe `[A-Za-z0-9_-]+`; `auto` the request's own through
  `resolve_run_id`, a topology that does not read raising its own error), `/channel`
  for a channel a detached run cannot be attended on (`hitl.resolve.channel_problem`: `auto`, an unknown name,
  `cli`, one whose variables are unset); `LaunchDuplicate
  {state running|finished, run_id, run_state}` (`run_state` the run's own state when it is not running) for an id whose ledger has a `run.start` or whose process holds its
  lock (held before the launch's checks, which take minutes); else `graph.detached`'s launcher, which returns once the
  backend holds its lock, a topology given as data written by `detached.topology_file`; the backend told
  `--requested-by ui`, so `run.start` records `requested_by: ui`); `resume(run_id)`
  (`ResumeRefusedError {reason}`: a run still holding its lock, as for a launch; never started, `resume_refusal`'s reason;
  a recorded request today's `ResearchRequest` does not read, "recorded in an older shape", main's ruling F9;
  re-launched under `--resume` on the channel `run.start` recorded, mapped back by the connector table, told
  `--requested-by ui` (its `run.start` and `run.resume` record `requested_by: ui`); it returns
  once the backend decided past the ledger's end at the call: its `run.start` (taken up), or its `run.end`,
  `refused` raising with the error the backend wrote (review L-2), or its exit with neither, raising with the
  `ResumeRefused` line its `backend.log` printed (also when the launcher's `RunDied` names a backend that
  exited before its lock), else naming the log; bounded by `run_launch_wait_s`, past which it returns).
  `LaunchFailed {reason}` (a `RuntimeError`, `str` its reason; row E1 of ui_e2e): raised by `launch` and `resume`
  when the backend does not start, for every way the start fails: the launcher's `RunDied` (its own words: died
  before its lock, or no lock within `run_launch_wait_s`, when it may still be starting; a resume whose log names a refused resume stays
  `ResumeRefusedError`), an `OSError`, the start helper's `CalledProcessError` (its exit and stderr) or its 60 s
  `TimeoutExpired`; `LaunchDuplicate`, `LaunchRefused` and `ResumeRefusedError` unchanged.
  `report_folder(run_id, version)` the router's folder of that report version (`graph.router.version_path`,
  creating nothing; an unsafe id a `ValueError`, `detached.check_run_id`); `connect(run_id)` an
  `httpx.AsyncClient` over the run's UI socket, its own async context manager, reaching it through its folder's
  descriptor as the run binds it (any depth; the descriptor closed at `aclose()` and at the `async with`'s
  exit). Reads write nothing (the receipt store opened read-only at
  `ledger_dir/receipts`, no folder made).

## Dependencies
- External: `pydantic`, `langsmith`, provider SDKs (`anthropic`,
  `openai`, `google-genai`), source clients (`arxiv`, `ads`, `tavily-python`),
  `python-dotenv`, `pyyaml`. Pinned in `environment.yml`.
- Internal: imports from the sibling `research_toolkit` package at runtime
  (analyst tools); that package is managed/installed separately by the human.

## Dictionary-level reference
- `__version__: str` — package version. `"0.0.0"` until the first non-skeleton
  release.
- `run_research(request, ..., chatter=10, monitor_jsonl=None, report_formats=None,
  install_signal_handlers=False) -> ResearchRun` — monitored library entry for CLI/notebook use.
  Raises `run_control.UserInterruptionError` when a human stops the run (`/stop`, or SIGINT/SIGTERM
  when `install_signal_handlers`); only a process that owns its signals may pass that flag.
- `run_control.RunControl` — run-wide control shared by the agents and the HITL command channel.
  `authoring_sessions` holds every open coding session by its kind B group (`<holder>/<call>`,
  row K5), closed leaf to root by a stop's cleanup and the run's teardown; `unclosed_sessions` holds
  sessions whose close raised, closed again by the run's teardown (C2c).
  `credentials` holds the run's store keys (`store.keys.RunKeys`, S4), revoked by the run's teardown
  and a stop's cleanup once nothing holding them runs (leaf to root); a dead unit's alone through
  `credentials.revoke(unit)`.
  Steer is cooperative (queued, delivered at the target's next ReAct turn); **stop is an
  interrupt**: `interrupt(reason, by)` flags the run and cancels the registered run task, so it
  needs no cooperation from the pipeline.
  **Per-seat inboxes (E12):** every text a seat receives — a `/steer`, the human's reply, another
  seat's `message`, the coder's question, a runtime notice — is an `InboxEntry(sender, text,
  handles, kind, in_conversation=False, noted=False)` queued by `add_steer(key, text, *,
  sender="human", kind="steer", handles=(), in_conversation=False, noted=False)` (step 3 DR3, E13:
  `in_conversation` marks a text put back that the seat's agent runtime already holds unanswered,
  rendered as a short pointer to it, never repeated, while the session `conversation` names (stamped
  by the unit's driver) is open; `noted` a text put back that the seat was shown already, which
  `roles._note_inbox` does not note twice; step 5 S1: `msg_id`, the put's deterministic id where the
  runtime re-issues it, `report/<child>/<key>`, kept on a re-queue, and kind `report`, a child unit's
  filed report or recorded failure put only by the run's spawn registry, its handles the receipts the
  report cites, rendered `[Report from <child>]`; row BR: kind `brief`, a brief a child unit filed
  with its report (its document and version, no handle), put before the report, not waking,
  rendered `[Brief from <child>]`), `answer` (row RC2: the answer to a job the seat asked, or why none
  came, put only by the run's spawn registry, id `answer/<job>`, its handles the receipts the answer
  cites, admitted to the asker's citable scope when shown; rendered `[Answer from <unit> to your job
  <job>]`)
  and drained once by `drain_inbox(key)` (`drain_steer`, the `/steer` clear, returns the texts); `render()` (a
  written text's ⟦ ⟧ printed as [ ], `provenance.bindings.escape_reserved`; a report's or an answer's boxes kept) is the user
  turn the seat reads; `peek_inbox(key)` lists the waiting entries without draining them, and
  `WAKING_KINDS` (`message`, `reply`, `steer`, `announcement`, `report`, `answer`, `alert`: a runtime notice that
  wakes, rendered `[Notice]`, row 6a A; `announcement`, `ANNOUNCEMENT`, the human's word to the whole team, one put
  per unit by `hitl.commands.announce_command`, rendered `[Announcement from the human to the whole team]`, its ⟦ ⟧
  printed as [ ] as a steer's) are the kinds a seat is resumed to read (D5;
  `agents/DOCS.md` `TurnOutcome`, `hitl/DOCS.md` `wake`). `request_stop` (and `fail`, setting `fatal`)
  halts every open coding session before any await (`authoring_sessions`, each `AuthoringSession.halt(self)`, a gate it stops ending its call as the stop's cancel does:
  its CI runs stopped, its coder interrupted and sent nothing new; its close stays with the stop's
  cleanup, step 3). `fail(exc)` (ruling D6) ends the run with
  a failure raised in a channel task nobody awaits: it sets `fatal` and cancels the registered run
  task, and `run_research` raises `fatal` instead of treating the cancel as a stop. A second
  `interrupt` (a second `/stop`) does nothing, so it cannot cancel the cleanup the first started.
  `cancel_resumed(timeout=None)` cancels the channel tasks and waits at most `timeout`, raising
  `TimeoutError` with how many still run. `running` says whether a run task is registered and
  live; `stopping` (read-only) is the task running a stop's or failure's stop steps, which cancels
  the run task when they end (`None` before any, or when no stop step is registered); the stop's or
  failure's cancel goes out once (`_cancel_sent`). Only the first
  failure counts and none after a human stop (the stop wins); `interrupt` after a failure does
  nothing. Both cancel through `_cancel_run`, which reads the run task when it fires (none once the
  router has returned and unregistered it) and never cancels a task twice. `set_live`/`is_live` mark a running loop; `register_resumed(sender, seat,
  task)` / `resumed_by(sender)` track seats a message resumed; `note_owed(sender, seat)` / `owed_by(sender)` track seats a
  message reached while they worked (none for a text answering one owed), settled by a text from `seat` to
  `sender` (`add_steer`) or either one's turn ending (`set_live(…, False)`), in this process only; `register_background(task)` holds
  awaited human replies; `cancel_resumed()` cancels both (the interrupt cleanup's first step).
  **The inbox on the ledger (step 5 R2c; design R1 §1, the channel's row):** the run binds its
  ledger where it builds its run control (`RunControl(ledger=run_monitor)` in `run_research`;
  `bind_ledger(monitor)`, refusing a monitor without `RunMonitor.record_now` and a second, different
  one; a `SeatRouter` over a ledger refuses an unbound control; a unit run without a run binds its
  own in `Unit.ensure_run_control`), so every put is an `inbox.put` line (team
  `channel`, actor the recipient, `{to, msg_id, from, kind, text, handles, noted}`, with `figures` and, for a
  text the runtime drew boxes in (a child's report, a job's answer; `add_steer(segments=)`,
  `InboxEntry.segments`, kept on a requeue and a restore), `segments`, the text as recorded segments
  printing back to `text`, step 6b row T2), every batch the
  `guard.channel.Inbox` hook shows its seat an `inbox.shown` line (`shown(key, entries, turn=)`,
  `{to, msg_ids, turn}`, after the conversation's `user` part: a crash between the two shows a text
  twice at the resume, never loses one) and every batch cleared unshown an `inbox.cleared` line
  (`clear_inbox(key, reason=)`: the `/steer` clear, a seat whose resumed turn ended the run;
  `clear_inboxes(reason=)` clears every seat's, a finished run's end, "the run ended", row H6).
  `add_steer` returns whether it queued: every put has an id (`msg_id`, else a uuid); a put whose id
  the run recorded and did not clear (this process, or restored) is **dropped**, so a re-issued put
  reaches its seat once; an id names one delivery (a child's `report/<child>/<key>/<n>`, a query's
  `answer/<query id>`), a cleared id is forgotten (put again, a new put). A turn hands back the very
  entries it drained through `requeue(key, entries)` (an entry this process did not drain is
  refused): one never shown queued again with no line, one shown and handed back unread (E13) put
  again, `requeued: true`.
  `inbox_state(rows) -> InboxState(pending, known)` replays the ledger rows: each seat's entries
  put and neither shown nor cleared, in the order they became pending (a pointer into a runtime's
  conversation comes back as a whole text), and every id put and not cleared; it only reads.
  `restore_inbox(state)` queues them unrecorded and learns the ids (the resume sequence, R1 §2 step 7,
  before any unit runs). A text drained by a turn the stop cancelled stays pending on the ledger.
  Residuals (R2c review): after a replay, a handed-back entry that was never shown keeps its original
  put position, while live it went after newer puts; order only, no text lost or doubled.
  `RunControl.add_steer`, `_drained` and `_shown` are unsynchronised: call them only from the event
  loop's thread; `record_now` writes synchronously under the monitor's lock.
- `run_control.UserInterruptionError` — raised in place of the `CancelledError` that carried a
  human stop. Carries `reason`/`by`/`where` and the paths that exist (`artifacts`); no report is
  composed on that path, and `resume=True` continues from the ledger (each unit mid-turn, the
  router at the root's turn it stopped in).
- `run_request(request, ...) -> ReviewerReport` — compatibility wrapper returning
  only the root's last report.
- `ResearchRun` — result object with request, final verdict (the root's last filed report), the
  route's final state (`human_rounds`, `reason`, the published artifacts), and monitor.

- `RunMonitor` — async-safe event collector and renderer from
  `auto_research.monitor`.
- `load_env_file()` — loads the repository's `.env` into the process (python-dotenv, `override=False`); the
  one load, called by `check_required_env` and by `run_research` before the human handler is built ([F31]).
- `check_required_env()` — loads `.env` without overriding existing process
  environment variables, then raises a clear error if any required key group is absent. A member on
  its own vendor's official harness (row AUTH) is also satisfied by its login: the group gains
  `CLAUDE_CODE_OAUTH_TOKEN`, or `CODEX_LOGIN_ALIAS` ("a Codex login", set when
  `models.logins.codex_login_home()/auth.json` exists).
- `runtime_data_dir() -> Path` — resolves `runtime_dir` from `orchestration.yaml`
  (default `~/.auto_research`); `AUTO_RESEARCH_RUNTIME_DIR` (`RUNTIME_DIR_ENV`), when set, names
  it instead, per call, so children inherit it. The test suite sets it for every deterministic
  test (`tests/conftest.py`, D4) so none writes the configured runtime dir; a live test keeps the
  configured one. It moves `runtime_dir` only, and the runs folder every reach and jail binds with
  it (`<runtime_dir>/runs`, `units.reach`); an explicit `papers_dir` key stays where it is, so a
  process that wants a private runtime outside the suite uses its own `AUTO_RESEARCH_CONFIG_DIR`.
- `papers_dir() -> Path` — resolves `papers_dir` from `orchestration.yaml`
  (default `<runtime_dir>/papers`); re-exported through `auto_research.sources`.
- `sandbox_call_timeout_default() -> int` — resolves `sandbox_call_timeout_s` from
  `orchestration.yaml` (default 300): the global sandbox per-tool-call timeout a tool's
  `tool_config.yaml` overrides per tool (`auto_research.sandbox.registry`).
- `ProviderRetryPolicy(max_retries, base_cooldown_s, max_cooldown_s)` /
  `provider_retry_policy() -> ProviderRetryPolicy` — the transient-provider retry knobs
  from `orchestration.yaml` (`provider_retry_max` 8, `provider_retry_base_cooldown_s` 60,
  `provider_retry_max_cooldown_s` 600 — the "Internet stability" section; per-field
  fallback on missing/malformed values). Consumed by `models.retry` at the
  `ModelHandle.call` choke point.
- `RuntimeTimeouts(interrupt_s, fork_s, claude_hook_s, codex_start_s, codex_clean_s, codex_response_grace_s,
  codex_settle_s, door_media_margin_s, door_call_id_wait_s, store_confirm_s, child_close_s, shell_start_s)` /
  `runtime_timeouts() -> RuntimeTimeouts` — the runtime's own waits in seconds, one `orchestration.yaml` key each
  (`_RUNTIME_TIMEOUT_KEYS`), read at each wait; a missing, malformed or non-positive value takes its default (row S).
- `ModelCallTimeouts(silence_s, attempt_s)` / `model_call_timeouts() -> ModelCallTimeouts` — the
  streamed model call's two limits (`model_silence_timeout_s` 120, `model_attempt_timeout_s` 3600;
  per-field fallback on a missing, malformed or non-positive value), read per call by
  `models.providers._streaming.timeouts`.
- `preflight.Preflight` — an ordered registry of launch-time checks. `.register(name, fn)`
  (also usable as a decorator), `.names()`, async `.run_checklist(*, monitor=None)` (runs all —
  sync or async checks — and aggregates failures into `PreflightError`).
  `build_default_preflight(human_handler=None)` assembles the project checklist; async
  `run_preflight(*, human_handler=None, monitor=None)` builds and runs it. Each check is a
  zero-arg fn that raises on failure and lives in its own module; it may return a note, recorded on its
  line (`data.note`, e.g. the human channel's "not applicable" on `ui` alone), and a check whose function
  carries `not_run_after_failure` (a verb) is not run once an earlier check failed: its line reads
  "<verb>: an earlier check failed (<names>)", `ok` null, and the tally counts it apart (main's ruling #9,
  row LV6b-P: the launch ping asks nobody for a refused launch).
  **Checks are recorded onto the run ledger when a `monitor` is passed** — `preflight.<name>`
  at level 5 for a pass, level 1 for a failure, plus a level-3 `preflight.summary` tally. The
  stdout progress lines are unchanged; the monitor is additive, because a detached or notebook
  run (the primary mode) never sees the terminal, and a preflight failure used to leave no run
  artifact at all. `run_research` builds its monitor **before** the preflight to enable this;
  standalone callers (`setup.py`'s smoke test) pass no monitor and are unaffected. A monitor
  fault is swallowed — observability never decides whether a runnable launch proceeds.
- `setup.derive_fs_allow(values, extra_paths=None) -> list[str]` — the `agent_fs_allow` allow-list
  derived from the answered paths (toolkit_root/analyze_env/runtime_dir + domain-dep
  `extra_paths` + `/tmp`); placeholders dropped, deduped, `auto_research` never included.
- `setup.render_orchestration(template_text, values, fs_allow) -> str` — a line-based renderer that
  fills the `*.example` template values while preserving comments (the `agent_fs_allow` block is
  regenerated); `setup.write_configs(values, extra_fs_paths=None) -> Path` writes the live
  `orchestration.yaml`.
- `setup.seed_defaults() -> dict` — default answers: prior live-config values (upgrade) over template
  placeholders. `setup.Answers` resolves each value from the answers file → interactive prompt →
  default, else raises `SetupError` (headless fail-loud). `setup.main(argv)` is the CLI entry.
- **The installer is frozen until Phase 3 ends** (CLAUDE.md §9.10 notes): `setup.py` still speaks of
  the retired `analyze_env` / `analyze_ini_sh` / `repl_init_py` / `analyze_probe` keys and the old
  `toolkit_root` (the launch refuses those keys; the template no longer carries them), and
  `render_orchestration` cannot write `toolkits[0].root`. The helpers below describe it as it is.
- `setup` domain-dependency (page 3) helpers: `render_analyst_env(entries)` / `render_repl_init(entries)`
  materialize the two sandbox hooks from typed entries (`shell_init`/`env_var`/`license_tool` →
  `analyst_env.sh`; `python_init` → `repl_init.py`); `domain_fs_paths(entries)` collects the extra
  `agent_fs_allow` roots (bucket A/D/E); `domain_probe(entries, existing)` assembles `analyze_probe`;
  `package_specs(entries)` splits conda/pip installs; `discover_domain_deps()` suggests from `$HEADAS`/
  `$CALDB`; `seed_extra_fs_paths()` preserves prior domain roots when the page is skipped.
- `setup` research_toolkit (page 4) helpers: `scaffold_toolkit_package(toolkit_root, domain)` writes a
  fresh `<domain>_utils` skeleton mirroring the §9.2 layout (human-half `lib/`, pure-data ai-half
  `skills/`, `tests/`); `init_toolkit_git(toolkit_root, branch="ai")` git-inits + sets identity +
  checks out the runtime's `ai` branch (§9.9); `stage_raw_code(src, runtime_dir, name)` copies raw
  domain code into `<runtime_dir>/staging/` (outside the worktree so `git clean -fd` can't delete it);
  `discover_toolkit()` suggests prior/sibling checkouts; `page_toolkit(...)` resolves `toolkit_root`
  via point / clone / start-fresh.

- `toolkit_contract.ToolkitContract` (frozen, `extra="forbid"`) — `name` (identifier, no harness
  producer's first segment), `root` (expanded), `package_glob` (default `*_utils`, top-level only),
  `template_package` (matches the glob), `authoring_branch` (required), `default_env` (required: the environment, a folder under `envs/`, a unit's own REPL and shell run in and where a package naming none runs and is tested; the launch refuses one without `envs/<default_env>/env.yaml`), `test_classes:
  ToolkitTestClasses` (`fast`, default `"not slow and not live"`: the pytest `-m` expression the
  gate's regression run selects; `live`, default `"live"`: the expression the gate deselects from a
  change's own tests, its run having no network; `data`, default `"data"`: the marker of a test
  reading a named data set, `data("<name>")`). Methods: `is_package(name)`, `packages(root=None)`
  (top-level folders matching the glob), `owns(produced_by)` (the producer starts `<name>.`; the registry serves only keys `<name>.<package>.<tool>`), `key_problem(key, package)` (why a manifest key is outside the
  contract, or `None`).
- `toolkit_contract.store_needs(contract=None, root=None) -> list[str]` — the files under the declared
  `ci.yaml` jobs' test paths whose tests take the throwaway store (a parameter named one of
  `STORE_FIXTURES`, `("store", "seed")`, or a `usefixtures(...)` naming one), read with `ast`; the gate
  gives such a job a CI store (R8-8). `_job_sources(contract, root)` lists those paths' files, shared with
  `data_needs`.
- `toolkit_contract.data_needs(contract=None, root=None, *, paths=None, marks=None)` with `paths`: only
  those files or folders (what one CI run executes), and with `marks` (its `-m` expression) only the marks
  on tests it selects (`_unselected_marks`: a test's own, its classes' and the module's `pytestmark`, by
  name; a mark on no test kept); the re-review's H1.
- `toolkit_contract.data_needs(contract=None, root=None) -> (dict[str, list[str]], list[str])` — `({data set:
  [files]}, problems)`: every data mark in the toolkit's package sources and in the test paths of the
  jobs its `ci.yaml` declares (the bound declaration, else read from its HEAD; `root` the tree read,
  default the contract's), read with `ast` (no test collected or imported): `pytest.mark.<test_classes.data>(...)`, `mark.<data>(...)` with `mark`
  imported from pytest under any name, or a name bound to either; a name that is not one string
  literal is a problem, `file:line`. `check_toolkit_data_sets()` — launch preflight `toolkit_data_sets`
  (module data_sets): every named data set is declared in its own toolkit's `ci.yaml` `data_sets` (else
  refused naming the files and the `ci.yaml`), and every declared set is pinned (the launch's pins; with
  none bound, `resolve_data_pins()` read now), else refused naming the set, its `bucket <b>, kind <k>,
  subject <s>` and how to store it (`python -m auto_research.store produce`, or `ingest` then
  `move-current`); a toolkit whose `ci.yaml` does not read is `toolkit_ci`'s.
- `toolkit_contract.toolkits(config=None) -> list[ToolkitContract]` — without `config`, the
  process's **bound** contract: bound by the first successful read of the configured
  `orchestration.yaml` (the launch preflight, in a run) and kept for the process's life, so the
  evidence predicate, the run (`graph.runtime`) and every reader see one contract; with `config`,
  that configuration parsed and never bound (a benchmark's trial config, a probe given a path).
  Raises `ValueError` when the block is absent or empty, declares a name twice, or two roots that are
  one folder or nest; a `ValidationError` on a bad field. `toolkit(config=None)` — the first entry
  (what a reader needing one toolkit and no unit takes: the run's default analysis environment, a
  `ToolkitRegistry(Path)`); `toolkit_named(name, config=None)` — the declared toolkit `name` (raises
  `ValueError` naming the declared ones); `unit_toolkits(definition)` — the toolkits a unit runs, in
  its definition's order, the first its default (its shell, default REPL and agent process start in that
  toolkit's `default_env`); each runs in REPLs of its own, so each process stamps its own toolkit's
  commit (row T1; raises `ValueError` for an undeclared name or an executing unit naming none);
  `environment_names(contract)` — its
  `envs/<name>/` folders holding an `env.yaml`. `bind(config)` — bind a configuration held as
  data; `reset()` — unbind (tests: `tests/conftest.py` resets around every test).
  `is_toolkit_producer(produced_by) -> bool`; `owner(produced_by) -> str | None` (the declared
  toolkit whose tool it is: what `capture.receipt_call` records as `Receipt.toolkit`);
  `is_toolkit_receipt(receipt) -> bool` (a recorded toolkit commit, and the recorded toolkit declared
  with the producer inside it, or, unrecorded, `is_toolkit_producer`; since `owner` is the producer's
  first segment, the recorded name never changes the outcome); `check_resumed_toolkits(receipts)`
  (raises `RuntimeError` naming the recorded and the declared names when a stored receipt recorded a
  toolkit this contract does not declare; a contract that does not read is left to preflight
  `toolkit_contract`; `run_research` records a refusal as `run.resume.refused` and raises it as the
  launch's `PreflightError`); `check_toolkit_grants()` (launch check `toolkit_grants`);
  `check_toolkits_clean()` (launch check `toolkit_branch_clean`); `check_toolkits_git_identity()`
  (launch check `toolkit_git_identity`).
  `RESERVED_FOLDER = "envs"`: `package_glob` may not
  match it, nor be `*`, contain `**` or `/`; package and toolkit names are ASCII identifiers.
  `harness_names() -> frozenset[str]` — the names a toolkit may not take.
  `check_toolkit_contract()` — the launch check (registered as `toolkit_contract`).
- The coding pipeline's target (kind B, ruling 2026-11-22) travels with its authoring session, never
  through a process-wide binding (row K1): `merge_flow.build_authoring_session(target=…)`, the holder's
  grant (`grant.author_tools: [<toolkit>]`) as a `ToolkitContract`, handed by the session to its gate, CI
  test runs, review and commit. `pipeline_toolkit() -> ToolkitContract` — only the unbound default of a
  pipeline function run by hand (a gate, a CI test run, a session built by a test or a benchmark): the
  contract's toolkit when it declares exactly one; raises `ValueError` when several are declared.
  `committed_tools(contract) -> frozenset[str]` — the tools the toolkit's authoring branch holds at its
  tip (each manifest key, `<package>.<tool>` and `<tool>`), read from git as data, so a running coding
  session's uncommitted work is not counted (row RC0: a tool brief's `depends_on {"tool"}` names one).
- **The toolkit's own CI jobs** (step 6 K3, CLAUDE.md §9.5): `CI_FILE = "ci.yaml"` at the toolkit root,
  `jobs:`, a list of `CiJob {name ([a-z][a-z0-9_]*), tests (paths below the root, '/'-written,
  no '..'), marks (pytest -m; default the contract's fast class), env (envs/<name>; default
  default_env)}`, names unique; `CiJob.report_name` is `toolkit.<name>` (`CI_JOB_PREFIX`); and an
  optional `data_sets:` (module data_sets), `{name ([a-z][a-z0-9_]*): DataSet}`; no other key.
  `DataSet` (frozen, `extra="forbid"`) — `bucket`, `kind`, `subject`: one catalog entry of the run's
  store, each a strict string (an unquoted YAML number refused, never converted), a plain name (non-empty,
  no '/', no surrounding whitespace, not '.' or '..').
  `read_ci(contract) -> ToolkitCi` — read from the checkout's `HEAD` commit (never the working tree),
  defaults filled; never raises: `ToolkitCi(jobs, data_sets, sha256 (of the file's bytes; None: no
  file), problem)`.
  `bind(config)` reads each declared toolkit's declaration (the launch's binding, through
  `graph.runtime.bind_run_contract`); a contract read without a bind binds none; `reset()` clears them.
  `declared_ci(contract) -> ToolkitCi` — the bound declaration of that toolkit (same name and root);
  empty outside a launch (a gate or CI test run by hand runs the required jobs only); raises
  `ValueError` for a bound one with a problem, and inside a launch for a toolkit it did not bind. `bound_ci()`; `ci_record(declarations)` — `{name: {sha256, jobs}}`, what
  `run.start` records as `toolkit_ci`; `ci_resume_problem(recorded, contracts)` — why a resume cannot
  run (no record, or a toolkit's HEAD `ci.yaml` differs by SHA-256, or the set of toolkits differs).
  `check_toolkit_ci()` — launch check `toolkit_ci` (above). The gate runs the bound jobs
  (`sandbox.gate`); an edit to `ci.yaml` fails `change_scope` (only package files and environment
  definitions are in scope).
- **The toolkit's data sets, pinned at the launch** (module data_sets; user ruling 2026-12-08: "we
  completely rely on our formal db"): `resolve_data_pins(config=None) -> (pins, missing)` — each declared
  toolkit's `ci.yaml` data sets pinned to the current products of the store a CI test run mirrors
  (`store.ci.mirror_of(config)`, `store.ci.pin_data_sets`, one catalog read per toolkit declaring any;
  no store configured: every declared set missing; a store that does not answer raises its client's
  error). `bind_data_pins(pins, missing=None)` — bind the run's pins (`{toolkit: {name: DataPin}}`) and the
  sets the store lacked; `bound_data_pins()` (`None` outside a launch); `declared_data_sets(contract) ->
  {name: DataPin}` (empty outside a launch: a gate run by hand has none); `bind()` and `reset()` clear
  them, and so does `release_data_pins()`, which `graph.runtime.release_run_contract` calls when the last
  run of the process holding the contract releases it. `data_sets_record(declarations)` — `run.start`'s `toolkit_ci`: `ci_record` plus each toolkit's
  `data_sets: {name: DataPin as data}` (`ci_resume_problem` and `bind_run_contract` compare only the CI
  record); `recorded_data_pins(recorded)` — the pins a resume binds back. The launch pins them in
  `graph.runtime.bind_run_data_sets` (after the store reconcile, before the preflight).

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history.
- 2026-05-26 -> 2026-09-25 — Phase 1 complete; Phase 2: `check_required_env` (model keys derived from
  `models.yaml`), `preflight.py`, `hitl`, the installer (increments 0–4), `ProviderRetryPolicy`,
  `/stop` and Ctrl-C as one interrupt (`UserInterruptionError`), `RunControl` inboxes [E12].
- 2026-10-06 -> 2026-10-27 — environment accessors (env plan B1/B4); ledger caps retired (user ruling:
  every field whole); `RunControl.fatal` / `fail` (ruling D6), `peek_inbox`, `WAKING_KINDS`;
  preflight `toolkit_manifests`.
- 2026-11-04 — `unclosed_sessions` (C2c); `AUTO_RESEARCH_RUNTIME_DIR` honoured (D4); preflight
  `member_capabilities` and `member_media` (Z1d, Z1e); the setup's preflight metered (Z1f, Z1g).
- 2026-11-09 -> 2026-11-11 — Phase 3 steps 0a/0b: `toolkit_contract` (bound once per process,
  `default_env`, test classes, `ci.yaml` `data_sets`, `data_needs`); private variables (D19); jailing
  unconditional and retired keys refused at launch (ruling D25); the `store` package and its preflight
  items, `RunControl.credentials`, the store CLI; `observations.py` deleted; `store_ci_leftovers` a
  notice (main's ruling 1).
- 2026-11-21 — Phase 3 step 1: preflight `unit_definitions` (C2); the module table gains `harness`,
  `guard`, `units`, `provenance`, `report`, `toolkit_contract`, `run_control` (D1).
- 2026-11-22 — Phase 3 steps 2–3 (S2, DR3, L1d, L1g-a, L1g-b and their reviews): preflight
  `toolkit_grants`; the evidence predicate reads the receipt's recorded toolkit and requires a recorded
  toolkit commit;
  `check_resumed_toolkits` refuses a resume under a renamed toolkit (main's rulings: run-wide check,
  single-toolkit limit kept, multi-toolkit wiring moved to step 3) (S2). `InboxEntry.in_conversation` /
  `noted` (E13: a text an agent runtime holds unanswered comes back as a pointer to it; DR3);
  `check_config_keys` no longer checks the retired `agent_fs_allow`, the runs folder following
  `runtime_dir` (L1d); `toolkit_contract.bind_pipeline` / `unbind_pipeline` / `pipeline_toolkit`, the
  coding pipeline's target named by a seat's `coding_pipeline` grant (`reset()` unbinds it), another target refused while
  another run holds the contract (L1g-b); several toolkits per run, per unit (`toolkit_named`,
  `unit_toolkit`, `environment_names`, `check_toolkits_clean`, `check_toolkits_git_identity`; refused: a
  name twice, shared or nested roots; at launch a top-level package or `envs/<name>` in two toolkits, a
  model-facing tool-name clash; `toolkit_grants` over every toolkit, an executing unit naming exactly
  one; `env.default_definition`/`analysis_environment`/`env_catalogue` take a toolkit (the catalogue
  leaves out another declared toolkit's environments), `check_human_envs`, `check_private_variables` and
  the probe loop over the toolkits; `shared_folders` public for the gate's
  `structural.toolkits_apart`; L1g-a).
- 2026-11-22 → 11-23 — **Phase 3 step 5** (W1, S1, R2c, R2g) and row AC: `load_orchestration_config` moved to
  `config_paths`, the run entry points loading `graph` lazily (PEP 562); preflight `pdf_pager` (user ruling: the host's
  `poppler-utils`); inbox kind `report` (waking; a child's cited receipts admitted to the parent's scope when shown),
  `InboxEntry.msg_id`; `RunControl.add_stop_step` (children end before the starting units' turns, user ruling
  2026-11-23); the inbox on the ledger (`inbox.put`/`shown`/`cleared`, dedupe by per-delivery `msg_id`, `inbox_state`,
  `restore_inbox`), the ledger bound where the run control is built, `requeue` handing back the drained objects (R2c
  review; residuals: replayed hand-back order, the inbox event-loop-thread only); preflight `shell_server` (R2g).
- 2026-11-23 → 11-24 — Rows BR, RC0, RC2: inbox kind `brief` (not waking, `[Brief from <child>]`), the CLI printing no
  follow-up; `toolkit_contract.committed_tools`, read once per authoring-branch tip, raising `ToolkitUnreadable` when
  git cannot read the branch (RC0 review); inbox kind `answer` (waking, the cited receipts named as citable).
- 2026-11-28 → 11-30 — Value boxes and **Phase 3 step 6**: `InboxEntry.render` prints a written ⟦ or ⟧ as [ or ],
  a child's report and an answer keeping the boxes `_for_reader` drew (main's call F2); preflight `toolkit_returns`
  before `toolkit_manifests` (row 10); preflight `toolkit_stores` (a store a unit holds keys to named in each of its
  toolkits' `stores:`); the one-target-per-process global deleted, `pipeline_toolkit()` only the unbound default (K1);
  the toolkit's own CI (`CiJob`, `ToolkitCi`, `read_ci`, `declared_ci`, `ci_record`, `ci_resume_problem`, preflight
  `toolkit_ci`; research_toolkit's `ci.yaml` names `storelib/tests`, toolkit `be85dd9`, user-approved; K3) and
  `toolkit_ci_base` (ruling C1); `RunControl.authoring_sessions` by kind B group (K5); `author_reviewer_decorrelation`
  checks every definition granting `author_tools` (K6); preflight `model_prices` (user ruling 2026-11-30).
- 2026-12-01 — **Step 6a** rows A, L, S, D and M1: preflight `restart_intensity`, `WAKING_KINDS` gains `alert`;
  `langgraph` no longer a dependency; `consensus` removed, one analyst role, `run_research(topology=)`,
  `InboxEntry.figures` and `add_steer(figures=)`; preflight `topology` (`check_topology_file`),
  `config_paths.topology_yaml()`, the definition checks reading the launch's seats beside the templates; docs describe
  the run's state, the resume and `ResearchRun` by the router; `env.model_call_timeouts`.
- 2026-12-02 — Row U1: preflight `model_prices` reads litellm's loaded map (recorded on `run.start`), refuses a member litellm cannot price; `cost.prices` retired.
- 2026-12-02 — Row U1: `env.runtime_context_usage_timeout_s` (main's ruling B6).
- 2026-12-03 — Row D (docs pass): `check_model_prices` described as built (a resume prices at the recorded entries; no registration into litellm's map).
- 2026-12-03 — Row S: `env.runtime_timeouts` / `RuntimeTimeouts` (the runtime's own waits as settings, user ruling 2026-12-01).
- 2026-12-03 — `RunControl.stopping` (read-only): the stop steps' task, which the oracle's drivers await after a run incident so its cancel lands in the entry it ended (main's ruling after the S3 merge).
- 2026-12-03 — `RunControl.note_owed`/`owed_by`: a text to a working seat is owed until it texts back or
  ends its turn (read by `SeatRouter.outstanding`, so `wait_for_reply` holds for it).
- 2026-12-04 — Row T1 (module unit_repl): a unit may run several toolkits. `unit_toolkit` retired for `unit_toolkits(definition)` (in order, the first the default; an executing unit names at least one, each name once); `check_toolkit_grants` drops "exactly one" and keeps every refusal of a name that is not a toolkit.
- 2026-12-04 — Row TT: `config_paths.load_yaml`/`YAML_LOADER` (libyaml's C parser) for every runtime YAML read
  (the installer excepted, frozen); `config_paths` imports PyYAML at module load.
- 2026-12-05 — Row AUTH: `check_required_env` accepts a login for a member on its own vendor's official
  harness; preflight `harness_logins` after `api_key_fallbacks`.
- 2026-12-07 — Row B (module ui_runtime, step 6b): `run_access`, the UI's one runtime module (contract B);
  `run_research` mints its id through `run_access.new_run_id`.
- 2026-12-07 — Row B review (`logs/dev/reviews/ui_runtime_B.md`): a launch or resume refused while a backend
  lives (`backend.pid` included); a resume clears a stale `result.json`; `check` raises on a crash; reads make
  no record folder.
- 2026-12-07 — Row B2 (module ui_runtime, main's rulings on the review): a run's channel by its name and
  `resumable` only where a detached resume reopens it; received texts' drawn boxes read back; a unit's cost
  from `monitor.metrics`; `env.env_names_set` for `channels()`; `LaunchDuplicate.run_state`; seat model
  choices the unit-facing roles; `check` bounded by `ui_check_timeout_s`.
- 2026-12-07 — Row B2 review (`logs/dev/reviews/ui_runtime_B2.md`): `env.env_names_set` follows `load_dotenv`'s
  precedence (a variable this process holds, even empty, wins over the file).
- 2026-12-07 — Row L (module ui_runtime): `run_lock` (the run's kernel lock, its one liveness fact); `run_access`'s
  `is_running` and its launch and resume refusals read it (`backend.pid`, the process record and `result.json`
  retired); `open_questions` lists a coding agent's questions by their `query_id`.
- 2026-12-07 — Row L review: `run_summary` probes the lock before reading the ledger (L-4); a coding agent's question
  closes with the process that asked it (a `run.end` after it, L-3).
- 2026-12-07 — Row T1 (module ui_runtime): `run_access` reads the one channel table (`hitl.resolve.CHANNELS`;
  `_HANDLERS` and `_connectors` retired): `channels`, `_channel_of`, `launch`'s refusal of a non-detached channel;
  `check` refuses the channel at `/channel` through the `--check` entry; `env.load_env_file()` factored out of
  `check_required_env` and called by `run_research` before the handler is built ([F31]).
- 2026-12-07 — Row T1 review: `run_access.launch` refuses a channel by `hitl.resolve.channel_problem` (the launch
  check's rule: `auto`, unknown, `cli`, unset variables) with `ValueError`.
- 2026-12-07 — Row T2 (module ui_runtime): `run_access.session` shows a delivered text by the segments its
  `inbox.put` recorded (`RunControl.add_steer(segments=)`), every other received text plain (rulings 1, 4);
  `LaunchRefused` (`/run_id` by `resolve_run_id`'s rule, `/channel`); `report_folder`; `connect`; `resume` waits
  for the backend's decision and raises its own refusal (review L-2).
- 2026-12-07 — Row T2 review (`logs/dev/reviews/ui_runtime_T2.md`): `connect`'s descriptor closed at the
  `async with`'s exit too (F1); the run-id refusal reads only the id rule (F3); a delivery's recorded segment
  this runtime cannot read shows its text plain (F11); tests patch the launcher and pin the resume's
  decision branches, the printed text over odd shapes, the recipient filter and the restored segments.
- 2026-12-07 — Row E1 (module ui_e2e): `run_access.LaunchFailed {reason}`, one type for every way a launch's or
  resume's backend does not start (`RunDied`, `OSError`, `CalledProcessError`, `TimeoutExpired`).
- 2026-12-07 — Row E2 (module ui_e2e): `run_access.resume` refuses a run whose recorded request today's
  `ResearchRequest` does not read with `ResumeRefusedError` ("recorded in an older shape"; the UI's 409), never a
  raw `ValidationError` (main's ruling F9); such a run's `run_summary` reads `resumable` false (review F3).
- 2026-12-08 — Row LV6b-P (module ui_e2e): a preflight check may return a note (recorded) and be marked `not_run_after_failure` (not run once an earlier check failed, its line naming them).
- 2026-12-08 — Row LV6b-R (module ui_e2e): `run_access.launch` and `resume` tell the backend `--requested-by ui`, so `run.start` and `run.resume` record `requested_by: ui` (user ruling).
- 2026-12-09 — Module data_sets (rows DS1, DS3): `toolkit_contract.DataSet`, `ToolkitCi.data_sets` (ci.yaml
  `data_sets`), the launch's pins (`resolve_data_pins`, `bind_data_pins`, `bound_data_pins`,
  `declared_data_sets`, `data_sets_record`, `recorded_data_pins`), preflight `toolkit_data_sets` replacing
  `toolkit_test_data`; `test_data`, `data_variable`, `DATA_VARIABLE_PREFIX` and `check_toolkit_test_data`
  retired, config `test_data` refused at launch (`preflight.RETIRED_KEYS`).
- 2026-12-15 — Module data_sets, review L4: `toolkit_contract.release_data_pins()`, called when the last run
  holding the contract releases it (`graph.runtime.release_run_contract`), so outside a launch no pin is bound.
- 2026-12-15 — Module data_sets, main's ruling M2: `toolkit_contract.data_needs` also reads the test paths of
  the toolkit's declared `ci.yaml` jobs, so preflight `toolkit_data_sets` refuses an undeclared mark there
  and the CI pipeline gives such a job a throwaway store seeding the pinned sets.
- 2026-12-15 — R8-8 (main's ruling 2026-12-15): `toolkit_contract.store_needs` and `STORE_FIXTURES`; the
  declared jobs' files read by `_job_sources` for both it and `data_needs`.
- 2026-12-15 — Re-review H1: `data_needs(paths=, marks=)`, the sets one CI run's files name on the tests it
  selects (`_unselected_marks`, `_py_files`).
- 2026-12-16 — Module colead_shell, row ST2: `RunControl.request_stop` and `fail` halt every open coding session at the request (`AuthoringSession.halt`), so from the stop nothing new starts in the coding pipeline.
- 2026-12-16 — Module colead_shell, stop join fix: `request_stop` and `fail` pass the run's control to each session's halt (`AuthoringSession.halt(control)`), at whose stop a gate the halt ends holds.
- 2026-12-16 — `run_access.rows_from(..., needles=)`: a filtered read of a ledger's new lines (`read_rows`' own filter).
- 2026-12-17 — Row H6 (module ui_harness): `RunControl.clear_inboxes(reason=)` clears every pending inbox, each recorded `inbox.cleared`; a finished run calls it before its units end (`graph.runtime.end_units`).
- 2026-12-17 — Module announce: inbox kind `announcement` (`run_control.ANNOUNCEMENT`, in `WAKING_KINDS`), rendered as the human's word to the whole team.
- 2026-12-17 — Module small_defects, row 5: the paid `member_media` check is marked `not_run_after_failure` ("not sent"), as the channel ping is.
