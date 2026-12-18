# `auto_research.sandbox` — subprocess sandbox, tool registry, and run workspace

## Purpose

Three tightly coupled responsibilities:

1. **Tool registry** — discovers tools available in `research_toolkit` and
   describes them to each executing analyst at its turn's start.
2. **Execution sandbox** — runs every tool call in a **persistent subprocess**
   per executing unit so XSPEC session state (loaded spectra, fitted models,
   plots) accumulates across its turns.
3. **Run workspace** — per-run and per-agent folder layout under
   `<runtime_dir>/runs/{run_id}/` (`runtime_dir` from `config/orchestration.yaml`). Tool call
   history lives in the run ledger (`agents/history.py`), not in the workspace.

Tool-authoring (brief → author harness → CI pipeline → co-lead review → commit → human merge)
lives in `merge_flow.py` (the authoring session, the author harness's rework loop, `approve_edit`'s
one atomic commit), `gate.py` / `returns.py` (the CI pipeline, the former deterministic gate) and
`review.py` (the provider-decorrelated co-lead review). On gate-pass ∧ review-pass, `approve_edit`
lands one commit on the toolkit's authoring branch; the runtime never merges to master
(CLAUDE.md §8 and §9.7 kind B; the pipeline as built: "The coding pipeline as built" below, moved from `CLAUDE_p2.md` §9).

## Architecture

```
sandbox/
├── registry.py       # ToolkitRegistry — manifest-based tool discovery
├── persistent.py     # PersistentSandbox — long-lived REPL subprocess per executing unit
├── runner.py         # run_in_environment() — one jailed command in an environment; result-text rules
├── opener.py         # Opener — a unit's in-process reads, answered inside its jail (fd over a socketpair)
├── workspace.py      # per-run/agent folder layout
├── builtin_server.py # MCP stdio server: bash_exec (the unit's shell)
├── mcp_client.py     # MCPToolClient — manages stdio MCP server sessions
├── merge_flow.py     # propose_and_pr() — author harness + rework loop (step 2);
│                     #   approve_edit() — atomic commit (step 6); git-identity preflight
├── gate.py           # run_gate() — deterministic mergeability gate (step 3)
└── review.py         # make_review_hook() — provider-decorrelated co-lead review (step 4)
```

**`TOOL_MANIFEST` convention:** each research_toolkit package holds one dict literal
`TOOL_MANIFEST = {...}` in `<package>/skills/__init__.py` (re-exported by `<package>/__init__.py`
for the REPL). `ToolkitRegistry` reads it **statically** (`registry.manifest_literal`: parsed and
evaluated as data, no toolkit code runs in the orchestrator, D25). Adding
a new tool to research_toolkit requires only adding it to `TOOL_MANIFEST` — no
changes to `auto_research`.

**`tool_config.yaml` convention (optional, per package):** a pure-data YAML at a
`<domain>_utils/` package root, read (never imported) by the registry. Today it declares
per-tool **sandbox call-timeout ceilings** — the sandbox SIGTERM-kills a tool call at this
many seconds (exit 124) regardless of any timeout inside the tool, so a genuinely slow tool
(e.g. a HEASARC download) must raise its ceiling above the global default:
```yaml
call_timeout_s:        # seconds, keyed by the tool's short name (manifest key's last segment)
  acquire: 1800
default_call_timeout_s: 300   # optional per-package fallback for tools not listed
```
Precedence: per-tool `call_timeout_s` > per-package `default_call_timeout_s` > the global
`orchestration.yaml: sandbox_call_timeout_s` (default 300). No upper clamp — this is trusted
human/coder-set infra, never LLM input. This keeps timeout policy **modular** (it travels with
the package; the orchestration layer never names toolkit tools) and **hand-editable** (a YAML
file, not a Python `TOOL_MANIFEST` dict). A call may request a shorter timeout via a numeric
`timeout_s` argument, but never one longer than the ceiling (`SandboxToolProvider.execute`).

**Tool execution wiring:** Tool execution lives inside each executing analyst's turn
(`AnalystAgent.run_brief`, step 6a row S). Its ReAct loop uses `SandboxToolProvider`, which exposes
`ToolkitRegistry.tool_definitions()` and MCP tool schemas to provider-native function calling and
dispatches returned calls into `PersistentSandbox`; the run ledger records every call (the unit's
session history). A parent reads a child's work from its filed report and the receipts it cites.

**`is_alive` flag and recovery:** if an executing unit's subprocess exits unexpectedly
or times out, the failing `call_tool()` returns a non-zero result and
`PersistentSandbox` starts a fresh REPL before subsequent tool calls.  The new
process has a clean XSPEC session, so analysts must reload any state they need. A unit's toolkit REPL
that never ran is started by `start_for_unit` (the default's at the unit's first turn, another
toolkit's at its first call): a start that fails then raises `ReplStartFailed` (the turn's recorded
failure, never a tool error the model retries) and the REPL keeps it (`start_failure`), raising it
again at every later start for the unit without starting (main's ruling on row T1's F5). "Never ran" means
never **ready**: the REPL script prints one `{"ready": true}` protocol line once booted (activation sourced, store
environment read, boot file run), `start()` waits for it (bounded by the call timeout, `default_timeout_s`) and sets
the flag only then, so a process that launches and dies at boot (a failing bind, a missing interpreter, a failing
activation) is a start failure too, its stderr tail in the message (row O1-fix2 F1).

**MCP tool path:** alongside `TOOL_MANIFEST` tools, an executing analyst may call
tools served by stdio MCP servers.  `builtin_server.py` runs as a subprocess
and exposes `bash_exec` alone (`read_file` is in-process for every role since 2026-10-17:
`agents.react.execute_read_file`; a folder is listed with `ls` in the shell, row D1). Restricting MCP to
read-only file-tree exploration is deferred beyond Phase 2.
`MCPToolClient`
manages the server sessions and exposes tools to the registry under the naming
convention `mcp.<server_name>.<tool_name>` (e.g. `mcp.builtin.bash_exec`).
`PersistentSandbox.call_mcp_tool()` forwards calls through the attached client.
`ToolkitRegistry.load_mcp(client)` indexes MCP tools alongside manifest tools
so the single `tool_catalogue()` string given to an executing analyst describes both.
`SandboxToolProvider` dispatches MCP tools via `registry.is_mcp(kind)`, so they use
the same ReAct and memory-recording path as manifest tools.

**The default environment (W4, 2026-11-09).** A unit's own REPL and shell run in the toolkit's
default environment (toolkit contract `default_env`; `envs/analysis/` in `research_toolkit`, built
as `ar-analysis`): a derived definition layered on a human conda prefix the host declares by name
(`human_envs`), with HEASoft and CALDB sourced by its `activate.sh`. Being pipeline-owned, its
activation is sourced only inside the process that runs in it, by the shared launcher
(`envs.in_environment`), inside the jail — so the boot file now lives in the toolkit,
which the jail mounts (F21 closed). It has no `boot.py`: the default REPL runs only the packages that
name no environment (download and catalog tools, no XSPEC), the XSPEC tools run in `ar-xspec`
whose `boot.py` holds the session setup, and `bash_exec` runs in the shell server, which never
runs a boot file. A human environment's activation script (a test's) is still sourced
by `_source_ini_env()`, in a **clean environment** (identity, locale and proxy variables plus a system `PATH`, from `/`, under
`bash --norc --noprofile` with stdin from `/dev/null` — bash sources `~/.bashrc` when stdin is a
socket), so the REPL, the shell and the gate's test run never carry the parent's credentials or its
`PWD`: before 2026-10-06 every API key `load_dotenv` had loaded reached them. The author harnesses
are not covered: both SDKs merge their `env` over the parent's `os.environ`.  It sets only
the analysis variables needed headlessly (HEADAS, CALDB, CALDBCONFIG, CALDBALIAS,
GEOMAG_PATH) with no SSH agent, gnome-keyring, or interactive conda activation.

## Interfaces / Contracts

### `ToolSpec` (TypedDict)

```python
class ToolSpec(TypedDict):
    module: str       # importable module path, e.g. "xspec_utils.lib.NuSTAR"
    fn: str           # callable name within the module
    description: str  # agent-facing; in the catalogue an executing analyst's task carries
    args_schema: dict # JSON Schema for the args dict
    writes: NotRequired[list[str]]     # the stores the tool creates products in (step 0b)
    algorithm_version: NotRequired[str]  # part of a product's identity; required with writes
    returns: NotRequired[dict | str]   # what each returned value is, or "navigation" (value boxes)
```

**The manifest is the agent-facing interface, verbatim.** `description` and `args_schema` are
taken from `skills/TOOL_MANIFEST` exactly as authored — the backing `lib/` function's
docstring never replaces them. This is the §9.2 two-halves split: `skills/` is the ai-half,
`lib/` docstrings are the human-half. (Until 2026-07-27 `load()` overwrote the description
with `fn.__doc__` whenever the module imported, which silently discarded the coder-authored,
co-lead-reviewed description for any import-clean tool and made the agent-facing text depend
on a tool's dependency footprint. Pinned by
`tests/test_registry.py::test_manifest_description_wins_over_function_docstring`.)

### `ToolkitRegistry`

```python
class ToolkitRegistry:
    def __init__(self, toolkits, *, disabled_tools=None) -> None: ...  # contracts, or a checkout Path
    def contracts(self) -> list[ToolkitContract]     # the toolkits it serves
    def root_of(self, tool_name) -> Path | None      # the serving toolkit's checkout (the shell: the first's)
    def load(self) -> None                           # idempotent
    def is_known(self, tool_name: str) -> bool
    def list_tools(self) -> list[str]
    def describe_tool(self, tool_name: str) -> str
    def spec(self, tool_name: str) -> ToolSpec       # raises KeyError if unknown
    def call_timeout_ceiling(self, tool_name) -> int # sandbox per-call timeout (tool_config.yaml override, else orchestration.yaml default; no clamp)
    def tool_catalogue(self) -> str                  # multi-line text listing, one block per toolkit
    def tool_definitions(self) -> list[dict]         # provider-neutral function defs
    def kind_for_function(self, function_name) -> str  # reverse the name sanitization
    def pin(self, commits, *, owner=None) -> list[str]  # rows K7, T1: {toolkit: commit}; the names that moved
    def toolkit_of(self, tool_name) -> str | None    # row T1: the toolkit serving a tool (None: MCP, unknown)
    def problems_of(self, toolkits) -> dict          # T1-F8: import_errors, key_errors, manifest_errors of those toolkits
    def refresh(self) -> bool                        # row K7: an unpinned one re-reads a moved checkout
    pinned: dict[str, str]                           # the commit it reads each toolkit at; {}: the checkouts
```

**Pinned (row K7; CLAUDE.md §9.7 Kind B, ruling Q1).** An executing unit's registry is its own
(`units.wiring._wire_execution`, one per instance in `RunContext.registries`) and reads its toolkit at
the commit each toolkit's REPL pins: `pin(commits: Mapping[str, str], *, owner) -> list[str]` (toolkit
name → commit; returns the names whose view moved, reloading once; refuses a name it does not serve;
`pinned` is `{toolkit: commit}`, empty when unpinned; `toolkit_of(tool)` names the toolkit serving a
tool; row T1) reads each named toolkit's manifests and `tool_config.yaml` files from that
commit's view (`toolkit_view.toolkit_view`, the folder its REPL's jail binds), so the tools it
declares are the ones its REPL runs, and a peer's landing declares nothing new under a running turn;
it moves only by `pin` (`units.unit.Unit.move_toolkit`, at a fresh turn or the holder's own commit).
An unpinned registry (the run's catalogue, a coordinating analyst's)
reads each checkout as it stands and records each one's HEAD at a load; `refresh()` reloads it when a
HEAD moved (a coordinating analyst's turn, before its catalogue: `AnalystAgent._catalogue`).

`tool_definitions()` returns `{"name", "description", "input_schema"}` for every
toolkit tool (its `args_schema`) and MCP tool (its `inputSchema`), for
provider-native **function calling** in `AgentRole._react`.
Because provider function names must match `^[A-Za-z0-9_-]{1,64}$`, the dotted
`kind` is sanitized (dots → `_`) for `name`; `kind_for_function()` maps a
returned tool-call name back to the canonical `kind` the sandbox routes on.

A registry serves the toolkits it is given (Phase 3 step 3, L1g-a): a unit's own
(`ToolkitContract`s; an executing unit holds its toolkit's, `units.wiring.wire_unit`), or the run's
every declared toolkit (`graph.runtime.wire_seats`). A `Path` stands a
checkout in for the first declared toolkit (`toolkit_contract.toolkit`), a caller's fixture. Each tool
is owned by the toolkit whose manifest declares it (`root_of`: its receipts' `toolkit_root`, its
`tool_config.yaml`).

Invariants:
- `load()` and `reload()` run no toolkit code: each manifest is the literal read from
  `<package>/skills/__init__.py`; toolkit code runs only inside the jail.
- Packages are the top-level folders matching the toolkit contract's `package_glob` with an
  `__init__.py` (`toolkit_contract.ToolkitContract.packages` plus the `__init__.py` test).
- A package whose `skills/__init__.py` holds no `TOOL_MANIFEST` dict literal contributes no tools
  and is recorded in `import_errors` (`{package: reason}`, logged); a manifest key not of the form
  `<toolkit name>.<package>.<tool>` (the declaring package) is not served and is recorded in
  `key_errors`; `check_toolkit_manifests(root=None)` (default every declared toolkit; `root`, one
  checkout read as the first declared toolkit) is the launch-time preflight that refuses a toolkit
  with any (2026-10-27; it was skipped silently before), and two tools of the run whose provider
  function names (dots → `_`) coincide.
- Every `args_schema` property declares a `kind` (`data`, `parameter`, `path`, `setting`,
  `output` with its `shape`, 2026-11-04, `record`, 2026-11-10) and an optional parameter a `default` (2026-11-03; the input validator, `provenance.inputs`);
  a tool that creates products in a store lists them under `writes` with its `algorithm_version`,
  and no argument names a store's location (`obs_db_root`, kind `store`: refused, naming `record`). `load()`
  records every tool entry the validator cannot check (`provenance.inputs.spec_problems`) in `manifest_errors` (never raises, a malformed
  schema included); `check_toolkit_manifests` refuses them at launch with the run's
  `disabled_tools` applied, and a unit's fresh turn logs them after a reload (`Unit.move_toolkit`).
- `provider_schema(schema)` is the schema a provider receives: `kind` and
  `default` taken out and said in the description (`_KIND_NOTES`); `data`, `parameter` and `path`
  left untyped (a reference, a value with its reason under `value`, or text).
  An `output` argument loses `kind`, `shape` and `default`, leaves `required` (the runtime fills
  it) and keeps its type; its description says, by shape, that the runtime places it in the
  call's own folder (`_OUTPUT_NOTES`). A `record` argument is left untyped (one record or a list)
  and its description says how a record is written and that the call records the version read
  (`_RECORD_NOTE`, also on the typed-only path).

### `envs.py` — software environments as objects (env plan B1, handoff [F18])

An environment is a conda prefix + its activation (init script, REPL boot file) + the externals the
activation points at (human-declared, stamped, not rebuilt). Domain-neutral; reads no config.

```python
@dataclass(frozen=True)
class External: name: str; root: Path; stamps: tuple[str, ...]
@dataclass(frozen=True)
class Environment:
    name: str; prefix: Path; owner: str = "human"
    activate: Path | None; boot: Path | None; externals: tuple[External, ...]
    python -> Path                       # prefix/bin/python
    activation_env() -> dict[str, str]   # the activation sourced clean, or os.environ without one
fingerprint(env) -> str                  # sha256 over conda url#md5, pip name==version+RECORD hash,
                                         # activation script + the vars it sets, boot file, external stamps;
                                         # cached on prefix, owner, conda-meta/history, site-packages mtimes,
                                         # activation/boot paths + mtimes, external roots + stamp mtimes
lock(env) -> dict                        # conda explicit list (@EXPLICIT url#md5), pip pins, activation, externals
write_lock(env, lock_dir) -> Path        # <lock_dir>/<fingerprint>.json, written once
fingerprint_and_lock(env, lock_dir) -> str   # what a receipt stamps: never a fingerprint without a lock
bytecode_cache(env, root) -> Path | None # root/<fingerprint>: the env's own modules compiled once, for a
                                         # jailed start's read-only PYTHONPYCACHEPREFIX (4a-2, below)
```

The application builds them: `auto_research.env.analysis_environment(config, contract=None)` (a
toolkit's default environment, `default_env` of `contract`, a unit's toolkit, default the first
declared, resolved through `env_build.build`; bases
from `human_envs`, externals from `env_externals`), `host_environment()` (the orchestrator's own),
`env_lock_dir()` (`<runtime>/conda/locks`). The REPL (`PersistentSandbox(environment=)`), the shell
server (`SandboxSettings.environment` → `_builtin_server_config`), the gate's Layer-B run of a
package naming no environment, the author's shell (`merge_flow._author_env`, its variables read back
by `runner.analysis_activation_env`), the launch probe and the private-variable check all read the
default environment through this one object.

A lock (`<fingerprint>.json`) carries the components the fingerprint hashes (`components`), a conda
explicit list, pip requirements (`name==version`, `name @ <url>` or `-e <url>` from
`direct_url.json`), the activation script's and boot file's text, and the external stamps. Values
the activation builds from HOME/USER are normalised (`$HOME`), so the identity is not per-user.
Every file the fingerprint reads is opened non-blocking and must be a regular file (a FIFO or
device reads as absent, never hangs the call); text reads are capped (records 16 MB, `INSTALLER`
1 KB, `direct_url.json` 1 MB), and a hashed file over 64 MB is identified by `size:<n>` instead.
A **pipeline** environment's activation is coder-written and never runs in the runtime: its
fingerprint takes the script's bytes only, `describe` lists no `activation_sets` for it, and
`Environment.activation_env()` raises for it; it is sourced only inside a jail (the shell:
`react._in_environment`; the REPL when routing lands, B3b). Human activations are sourced clean
in the runtime as before.
Known limits: `.egg-info` pip installs are not listed; a file edited in place inside site-packages
does not move the cache key; NFS attribute caching can delay a change made on another host.

**Bytecode cache of jailed starts (step 4a-2, ruling R1).** Every jailed Python start (the shell
server, each REPL) binds `<runtime>/pycache/` read-only and points `PYTHONPYCACHEPREFIX` at
`<runtime>/pycache/<fingerprint>/`, which holds the environment's **own** modules compiled by the
runtime (`bytecode_cache(env, runtime_data_dir() / "pycache")`). Before, the prefix was a folder in
the process's fresh private `/tmp`, so every start compiled `mcp`, `pydantic` and the stdlib from
source (shell server 1.53 s → 0.54 s, REPL 0.13 s → 0.05 s on this host, median of 5). Decisions:
- **When: lazily, at the first start of a fingerprint**, not at launch. Every start path passes
  `bytecode_cache` (the shell server, a REPL, a pool REPL of a package's environment, a REPL restarted
  on a rebuilt environment, a test's start), so none depends on a launch step having seen its
  environment; the cost is one seed per environment state per runtime dir (~1.5 s), then a `stat`.
- **What: the seed** (`_SEED_PROGRAM`) imports the REPL's own modules and executes the builtin
  server's source under a name that skips its `main` (an error there is ignored: an
  environment a REPL alone runs in, without `mcp`, keeps what did import). It runs **jailed** in the
  environment's interpreter with `-I` (no `PYTHON*` variable, no activation, no toolkit on the path)
  and `-X pycache_prefix=<staging>`, network off, only the prefix (read-only) and the staging folder
  (writable) mounted. The staging folder is then **pruned** to regular `.pyc` files under the
  environment's prefix (as given and resolved); links and everything else go. So **toolkit and
  worktree code never has an entry**: it still compiles in memory and still never loads an in-tree
  `__pycache__` (git ignores `__pycache__`, so nothing judges it; a planted `.pyc` matching its
  source would replace reviewed code). A miss in the read-only folder is harmless: Python compiles
  the module in memory and skips the write it cannot make (`EROFS`, verified; `SourceLoader.set_data`
  ignores `OSError`).
- **Concurrent first starts: atomic rename**, no lock. Each seeds into its own `mkdtemp` folder
  (`.seed-*`) beside the target and renames it into place; the loser's rename fails (the target is
  non-empty) and its folder is removed. A reader never sees a half-written folder; two concurrent
  first starts both seed once. A lock would add a stale-lock case on a crash and NFS lock semantics
  for no gain.
- **Drift, a rebuild, a pip install: a new fingerprint, so a new folder.** Within a folder Python
  checks each entry against its source's mtime and size, so an in-place edit the fingerprint misses
  compiles from source rather than run a stale entry.
- **Failure:** a fingerprint or seed that fails is logged (`logging` warning) and the start keeps
  the private `/tmp` cache as before (`None`); the cache is a speed-up, never a reason a start fails.
- **Commands keep a writable prefix:** the shell server process reads the read-only cache, but each
  command `bash_exec` runs for the model gets `PYTHONPYCACHEPREFIX=/tmp/ar-pycache`
  (`builtin_server.COMMAND_PYCACHE`, in the server's private `/tmp`), so what a model's `python`
  compiles (astropy, numpy, toolkit imports) persists for the server's life, as before. The REPL
  keeps the read-only cache for its own imports.
- **Residuals:** old folders are never removed (12 MB per environment state for the shell
  server's stack); the REPL's toolkit calls compile the environment packages they import at each
  REPL start, as before (the seed covers start-up imports only).

### `env_build.py` — pipeline-owned environment definitions (env plan B3a)

A definition is a folder `<toolkit>/envs/<name>/` holding only plain files (no links, no other
hard links, nothing else): `env.yaml` (purpose, `base` — a human environment's name, declared by
the host in `human_envs` —, `externals`, and an optional one-line `probe` the launch runs for the
default environment), `env.lock` (conda explicit:
conda-forge URLs with md5 or `sha256:`, this machine's platform or noarch, one line per package),
`env.pip` (wheels conda-forge lacks, each `name==version --hash=sha256:<hex>`), `activate.sh`,
`boot.py`. Lock and pip files are plain ASCII with `\n` line ends. **Built** (a lock, no base) →
created by the runtime into `<conda_dir>/envs/ar-<name>` (a name a human can type; a rebuild moves the previous build aside to `ar-<name>.prev-<sha8>`, keeping only the latest); **derived** (a human `base`, no
lock, no `env.pip` — it installs nothing) → that prefix, read-only, with its own activation and
boot file.

```python
read_definition(folder) -> EnvDefinition          # env.yaml read safely (no link/FIFO, size cap, no anchors/aliases); wrong types read as empty
validate(folder, *, base_envs, externals) -> list[str]   # stages a private copy, checks the copy; reasons as fixes (lines quoted ≤48 chars, YAML errors by line)
build(defn, *, conda_dir, conda_exe, base_envs, externals, runner=subprocess.run, timeout_s=3600, on_build=None, package_archive=None, on_restore=None) -> Environment   # on_restore(kept_name): a kept build put back (D3c)
build_record(conda_dir, prefix) -> dict | None     # {"definition_sha256", "jailed": true, "name", "activate", "boot", "externals"} after a verified build; a derived one has "base" instead of "jailed"
built_environments(conda_dir, externals, base_envs=None, definitions=None) -> list[Environment]   # every finished build, latest per name, activation only from activation/; a derived record resolves its base in base_envs (skipped if gone); `superseded` when its digest is not that of definitions/<id> (or that is gone)
build_policy(*, conda_exe, staged, target, work) -> JailPolicy   # one build's jail
forget(conda_dir, name) -> bool                    # drop ar-<name>'s record (definition deleted); the prefix stays
installed_dists(prefix) -> list[str]               # <lib>/<name>.dist-info of every installed distribution, sorted
replay(lock, *, conda_dir, conda_exe, runner=subprocess.run, timeout_s=3600) -> dict   # B4: a recorded state's conda part rebuilt into replay/<fp16>, compared
recorded_dists(conda_dir, prefix) -> list[str] | None   # the baseline written at build (sidecar built/<prefix>.dists)
StoppableRunner()                                  # subprocess.run stand-in; .stop() kills what it runs (own session each)
conda_root(conda_exe) -> Path                      # the installation, as spelled; refused if not one or if it holds $HOME
host_subdir() -> str                               # conda's platform name for this machine
verify(defn, prefix)                               # stages the definition, then BuildMismatch unless records == the lock and pins installed
```

`build`, under `<conda_dir>/.install.lock` (opened `O_NOFOLLOW`, outside every build's reach):

1. `conda_dir` and its `envs/`, `built/`, `staging/` must be real folders of this user (no links);
2. the definition's files are copied once (`O_NOFOLLOW | O_NONBLOCK`, plain file re-checked on the
   descriptor; the folder opened once `O_DIRECTORY | O_NOFOLLOW` and every file read relative to
   it) into a private `<conda_dir>/staging/build-*/def/<name>/` — `def/` keeps it apart from the
   build's jail-writable `tmp`, `home`, `pkgs` whatever the definition is named; **the copy** is validated, hashed
   (full sha256), built from and verified — a definition
   changed after review is never installed;
3. a prefix whose record `<conda_dir>/built/<prefix>.json` (written only by the runtime, temp +
   replace, `O_NOFOLLOW`) names this sha256 and says `"jailed": true` (every build writes it) is
   verified and reused — a record lacking it, or one an unjailed build wrote before D25
   (`"jailed": false`), is rebuilt and never listed or swapped back — and nothing at all in a `conda_dir` holding that era's
   `built/unjailed.json` marker, which `build` and `replay` refuse with how to rebuild (a reused prefix failing `verify` raises every time: a loud tamper signal). Before a
   rebuild the old record is deleted first, so an interrupted rebuild is never reused. The
   finished build a rebuild moves aside (`<prefix>.prev-<digest8>-*`, only the latest kept) keeps
   its record and distribution list under `built/kept/` (never listed); a later build of that very
   lock verifies it — and that it holds exactly the distributions recorded at its build (a hand
   change is drift) — and puts it back instead of building (`_swap_back`, D3b: a branch switched
   back), logged as one `env.restored` line, "restored kept build `<kept>` as `ar-<id>`"
   (`on_restore`, `merge_flow.restored_summary`; D3c). A rebuild that fails puts the build it
   replaced and its record back as they were (D1c). Whether a build is **superseded** is derived,
   never stamped (D3c ruling): `env.env_catalogue(config, contract=None)` passes the unit's toolkit's
   `envs/` (leaving out an environment another declared toolkit defines), and a record
   whose digest is not its definition's there is listed with `Environment.superseded` (shown by
   `list_env`); every toolkit call routed into it is flagged `env_untested`, and the commit note
   and the launch event say "The previous build stays in use; its results are flagged untested
   env" (`merge_flow.PREVIOUS_IN_USE`). Each launch tries that build once more (a fix or a passing
   network fault may have cleared it). Anything else at that path is removed (read-only leftovers
   made writable first) and an empty target created;
4. `conda config --show pkgs_dirs` must be exactly this build's own cache, then — when the caller
   passes `package_archive` (every runtime caller: the launch and commit builds, the gate, the
   coder's candidate builds) — the shared package archive `<agent conda dir>/pkgs-archive/`
   (D3b, [F30]). conda reads the archive as a read-only cache (bound read-only in the jail) when a
   file's URL is in its `urls.txt` and its bytes match the lock's md5/sha256, else downloads into
   the build's own cache (probed on conda 24.9.2, 2026-11-04: a tampered archive file is
   refetched). After a successful build the runtime, outside the jail and under the archive's own
   lock, adds each package file the lock names whose bytes match its lock line
   (`_archive_packages`), so the next build of the same packages downloads nothing; the archive
   holds package files and `urls.txt` only, never extracted folders; an archive holding any
   folder is not used;
5. every command's output goes to `staging/build-*/output.log` (no build binds it), never into
   memory; errors quote its last 400 bytes;
6. `conda create --yes --quiet --prefix … --file <staged lock>` (explicit: no solver), then
   `pip install --isolated --no-deps --no-cache-dir --require-hashes --only-binary=:all:`;
7. `verify`, then the record; the staging folder (copy, cache, home, `/tmp`) is removed whatever
   happened.

Every command runs in the jail of `build_policy` (unconditional, D25): conda's installation and
the staged copy read-only; only the target prefix and the build's own cache and home writable;
private `/tmp`; network on. No bwrap → refused. The process environment is only `_BUILD_PASS` (PATH, locale, proxies, CA
bundle; a proxy URL with credentials is visible to package scripts — accepted) plus `HOME`,
`CONDA_PKGS_DIRS`, `CONDA_ALWAYS_COPY=true`, `CONDA_CHANNELS=conda-forge`,
`CONDA_REGISTER_ENVS=false`, `CONDA_SAFETY_CHECKS=enabled`, `CONDA_EXTRA_SAFETY_CHECKS=true`,
`CONDA_SSL_VERIFY=true`, `PYTHONNOUSERSITE=1`. `verify` checks records, not file contents: a
prefix is written only by its own build, and the records live in that prefix, so `verify` is a
consistency check, not a defence against the build's own scripts. Definition files are capped at
4 MB, records and dist-info files at 4 MB (64 MB in all), every read `O_NOFOLLOW | O_NONBLOCK` on a regular
file. A pinned wheel is matched by its `<name>-<version>.dist-info` folder and METADATA together.
Error text quotes ≤48 chars per value and ≤400 chars of build output. It also refuses a conda
record that is a link, not a regular file or not a JSON object, a `pyvenv.cfg` (prefix or `bin/`)
or `bin/python*._pth` (each moves Python's standard library; the only start-up files looked for),
and a `lib` or `site-packages` that is a link. It does **not** look for start-up files (`.pth`,
`sitecustomize`, …) a build's package script may drop outside its records — ruling 2026-10-06: they
escape the fingerprint, an accepted residual risk (CLAUDE.md §9.6). Its cost is bounded: record
count checked against the lock first (listing capped at 200,000), records streamed one at a time
(4 MB each, 64 MB in all with the pinned METADATA files), site-packages listed only when there are
pins (≤4 real `lib/python*` folders, links not followed), a second install of a pin refused the
moment it is listed, before anything is read. `verify` also checks the staged lock and pip files first. Problem lists
from `validate` stop at 20 with a count of the rest; unknown keys are quoted short; a definition
folder with many files is one refusal. Inside the jail the network is fully on (localhost included) and the conda
installation is readable — accepted. `Environment.activate`/`boot` point at a runtime-owned,
read-only copy of the reviewed bytes, `<conda_dir>/activation/<sha16>/{activate.sh,boot.py}`
(content-addressed; built and derived alike; an existing copy is reused only if it is a regular
file of this user with one link and no write bit, else replaced), never the toolkit file: the toolkit is writable to an
author during authoring, and the fingerprint sources the activation outside any jail. A script that
locates files relative to itself sees that folder. `env.yaml` anchors and aliases are refused (a
524-byte alias nest reached a 4 GB `MemoryError`); any parse failure (deep nesting, an over-long
integer, an unknown tag) is a one-line refusal naming at most the line; `env.yaml` is capped at 16 KB and refused unread
past 64 brackets (PyYAML's scanner is superlinear on nested flow openers). Staging for `validate`/`verify`/derived runs
under the host temp root; no jailed agent binds it (reviewed) — `build` re-stages under
`conda_dir/staging`. The install lock relies on `flock` over NFS (lockd). Agents never run conda. App side:
`auto_research.env.agent_conda_dir()`, `conda_executable()` (config `conda_exe`, `$CONDA_EXE`,
PATH). Live-verified 2026-10-06: a conda-exported lock rebuilt exactly, jailed, `~/.conda`
untouched (`tests/test_env_build.py`, opt-in `--live`).

**Solving and pinning (B3c-3).** `solve(specs, *, conda_exe, work, runner, timeout_s)` →
`env.lock` text: a conda-forge-only `create --dry-run --json` into a throwaway prefix with an
empty package cache, its `LINK` order mapped to `FETCH`'s URL and md5; specs must be plain
constraints (`_SPEC`), nothing is installed. `pin_wheels(python, requirements, *, work,
runner)` → `env.pip` lines: each `name==version` downloaded as one binary wheel with the
candidate's own Python (`--isolated --no-deps --only-binary=:all:`), hashed here. Both run with
the build's environment, in the jail, with only `work` writable.

**Build on commit (B3c-4).** A direct-branch `AuthoringSession.commit` builds every environment the
commit concerns (`merge_flow.committed_environments(toolkit_root, manifest)`: each changed, undeleted
definition and the `env:` of each changed package) into `env.agent_conda_dir()` with the configured
human base and declared externals (`build_committed_environments`), before the
caller reloads the registry; each result is a ledger event (`env.build` / `env.build.error`: env,
name, prefix, definition digest, seconds, commit sha) and the holder's commit answer carries
`session.env_note` ("Environment built: ar-x." or why it did not build; the commit stands). Worktree
mode builds nothing. `env.env_catalogue` then lists the build, so `use_env` can choose it. A
commit deleting a definition drops its record (`env_build.forget`; ledger `env.forget`), so the
catalogue stops listing it; its prefix stays for a process still running in it. A reused prefix
whose activation, boot file or externals changed gets its record rewritten. The build runs on an
`env_build.StoppableRunner` (each command in its own session), which a stop kills; the candidate
tools use one too, killed by `CandidateEnvs.close()`. Any failure after the commit is a note, never
an exception (the commit stands). Accepted residuals: a built→derived switch leaves the old prefix
on disk without a record; the build reads the live tree just after the commit (a write in between is
sabotage-only); a rebuild is visible at once to a new path lookup (the shell binds the whole
`envs` folder), so a run sharing the runtime dir that uses `ar-x` while another rebuilds it may run
a half-built prefix. The gate admits a deleted definition (`structural.env_definition.<name>`)
unless a package anywhere in the toolkit still names it.

**Launch reconcile and drift (B3c-5).** `merge_flow.reconcile_environments(toolkit_root, *, runner)`
runs at every launch after preflight (`graph.runtime._reconcile_environments`, on a
`StoppableRunner`): each definition on the toolkit branch is compared with its build. A missing or
stale record is built (a commit build that was stopped). A definition that does not validate is
`failed` and its build left alone (`previous_in_use` when that build stays in the catalogue,
`merge_flow.earlier_build_in_use`). A kept build of the current definition put back reads
`restored` (its name in `restored`; `env.restored`, D3c). A built prefix that fails `verify`, or whose installed
distributions differ from the baseline recorded at its build (`installed_dists`, sidecar
`built/<prefix>.dists`; a `pip install` by hand), has drifted: its state's lock (activation
included) is written to the lock store, the prefix kept as `ar-<id>.drift-<fp8>`, and a fresh build
made from the unchanged definition; if that build fails the drifted prefix and its record are put
back and stay in use. Every other definition goes through `build()`, which reuses an intact prefix
and refreshes its record (an activation-only commit whose build was stopped). A built environment whose declared externals' stamps changed is
reported and the new stamps recorded (`external_stamps`; an external cannot be rebuilt). Ledger:
`env.build`, `env.restored`, `env.drift`, `env.external_changed`, `env.build.error`,
`env.reconcile.error`; nothing stops the launch. While it runs the ledger hears
what it builds (D1/D1b; run polevo-20261104 was silent for 34 min): `merge_flow.run_builds` runs
the builds in a thread, records `env.build.start` (level 2, with its cause) for each **fresh**
build — `env_build.build(..., on_build=)` reports why it did not reuse the prefix (`missing`,
`stale`, `unjailed` — a record an unjailed build wrote before D25 —, `interrupted`; the reconcile
adds `drift`), a reused prefix is not
announced — and every `BUILD_HEARTBEAT_S` (5 min) `env.build.progress` naming the latest build
started (named only once its start line is recorded: the thread schedules the record on the loop, which sets the heartbeat's state after it; the thread never waits on it, but `run_builds` awaits every start record on the loop before it returns or raises the builds' exception, so each start line lands before the caller records the result, with no bound; a cancel does not wait for one) and the minutes elapsed; a fresh build's result reads `built` with that cause (its entry
from `build_committed_environments` carries `fresh`, set as the build starts). The build
after a direct-branch commit (`AuthoringSession._build_environments`, through the module function
`build_commit_environments(toolkit_root, manifest, target, *, monitor, commit_sha) -> str`, which K8's
adoption (`AuthoringSession.adopt`) and a stopped holder's commit adopted at a resume
(`units.pipeline.Pipeline.close_stopped`, row S5) call too) records the same events,
with the commit's SHA; its note to the holder names a restored environment as restored. Derived environments are only
recorded (their prefix is the human's), their declared externals stamped like a built one's. A stop
leaves the remaining environments untouched. Residuals: reconcile checks without the install lock,
so a run sharing the runtime dir may race its record rewrite; a build from before the dist
baseline takes its first baseline from its current state. Units are told nothing yet:
per-call drift detection and the tool-result notice come with routing (B3b), when units run tools
in these environments.

**Replay (B4).** `replay(lock, *, conda_dir, conda_exe, jailed, runner, timeout_s)` rebuilds the
conda part of a recorded state (an `envs.lock`, as the lock store keeps one per fingerprint) into
`<conda_dir>/replay/<fp16>`: the explicit list installed as it is, jailed like a build, from a
private cache; Anaconda's channel accepted beside conda-forge (the human's environments use it),
every line with its checksum and this machine's platform or noarch; a prefix already holding the
recorded packages is reused, a finished one that differs (a package installed to debug) is kept
aside as `<fp16>.changed-<hex6>`, and a lock recording a package without a URL, or one twice, is
refused. Report: `conda_match`, `missing`, `extra`, `pip_not_replayed` (the
lock names pip versions, not files). App side: `env.replay_environment(fingerprint)` reads the
lock store (refusing a lock that does not hash to the fingerprint it is filed under), replays into
`agent_conda_dir()/replay/`, writes the recorded activation and boot file beside the prefix with
their `owner` (a pipeline environment's are coder-written: source them in a jail), and says for
each recorded external whether it is `same`, `changed` or `undeclared` now. Live-verified
2026-10-06: a recorded conda-forge env replayed and matched (a live cell, opt-in by `--live`); a review
replayed `.tar.bz2`, `.conda` and `repo.anaconda.com` lines with matching records.

**Layer B in the named environment (B3c-2).** `run_gate` groups the changed tests by the
environment their package's `tool_config.yaml` names (`_run_layer_b`, read from the judged
export). Each named definition is built from the judged bytes into the gate's own conda dir
(`agent_conda_dir()/gate`: never listed in the catalogue, reused while its digest is unchanged;
`_gate_environment`, a `StoppableRunner` a stop kills; a derived one's human base activation is
copied there so the jail can reach it) and the default runner runs pytest with that environment's
Python through `envs.in_environment` (`keep`: the return recorder's variables and `PYTHONPATH`), so
a coder-written activation is sourced only inside the jail, which binds the prefix and the
activation copy read-only (`_jailed_pytest(extra_ro=)`). A build failure is a failed
`layer_b.env.<id>`; tests of a package naming none run in the toolkit's default environment
(contract `default_env`), built the same way from the judged export, so the live build and its
record (`built/ar-<default_env>.json`) are never touched by unreviewed files (an injected runner gets
no environment for them); one
merged outcome; each group's return recorder watches only its own environment's tools. Gate builds
live in one folder per definition digest (`gate/<sha16>/`, so concurrent gates never move one
another's build) and a folder unused for a day is removed under one prune lock; a derived
environment's copied base activation lives inside its digest folder. In the environment path the jail's
private folder of each declared private variable is handed to the launcher alone, which puts the
kept part back after the activation. An
injected test runner receives `environment=` for a named group. Residuals: the build is outside the
per-run test timeout (only conda's own 3600 s per command bounds it); a changed tool whose package
has no tests in the changeset and names an environment no test group runs in is not watched.

**Routing (B3b).** A package names its tested environment in `tool_config.yaml` (`env: <id>`;
`ToolkitRegistry.tool_env(kind)`, cleared on `reload`). `tool_definitions` declares an optional
`env` argument on every toolkit tool (unless it has one of its own) and appends "Runs in its tested
environment ar-<id>." to a routed tool's description. `PersistentSandbox.call_tool(...,
environment=)` runs a call in another environment on its own REPL from a per-unit pool (started at
its first call; same workdir, toolkit and jail policy; label `repl-<name>`; replaced when the
catalogue's record changes; closed by `restart` (a commit reload) and `shutdown`, killed by
`abort`/`kill_now`; a failure or an environment-change restart of the unit's own REPL keeps them).
A pool REPL in a pipeline environment whose activation is the runtime's copy (under
`agent_conda_dir()`) starts through `envs.in_environment` inside the jail, its prefix and its
coder-written activation and boot files bound read-only as files; a derived one with no activation of its own sources its
human base's as the analysis REPL does. `call_environment`, `call_stamp` and the notice then name
the pool REPL's. The unit side is `react.SandboxToolProvider._route_environment` (agents/DOCS).

### `coder/env_tools.py` — the coder's environment tools (env plan B3c-3)

`CandidateEnvs(worktree, cand_dir)` holds one authoring attempt's tools, served by both harnesses'
escalation servers: `env_solve(env_id, specs)` writes `envs/<env_id>/env.lock`;
`env_pin_wheels(env_id, requirements)` writes `env.pip` (needs an activated candidate);
`cand_env_activate(env_id)` validates and builds the worktree definition into
`cand_dir/conda` and fills `cand_dir/active/bin` with one wrapper per executable, each the same
launcher an executing unit's `use_env` shell uses (`envs.in_environment(environment, command, toolkit_root,
pass_args=True)`: `/usr/bin/env -i` with the jail's home, temp, parameter folder, locale, identity
and proxies; the activation sourced, an activation that fails or exits reported with exit 97; the
jail's own folder restored before each declared private variable's separator, the declaration re-exported; the candidate first on `PATH`; the worktree on
`PYTHONPATH`). The activation is the worktree's `activate.sh`, or the built one when the definition
has none (a derived environment's base activation). A core command the candidate lacks (`python`,
`pytest`, `pip`) answers so with exit 127 instead of falling through to the analysis environment.
Conda's own `etc/conda/activate.d` hooks are not run (as for the REPL and `use_env`). With no id, or after a failed build, the folder is emptied.
The coder runs no conda. The runtime writes `env.lock`/`env.pip` only into a plain folder inside
the worktree (no link on the way; written by replace) and nothing after `close()`, which
`AuthoringSession.aclose` calls first; each attempt has its own folder
(`CandidateEnvs.attempt_dir(<worktree_base>/envs_cand, tool)` → `<tool>-<hex8>`, earlier ones removed
best-effort), since a build orphaned by a stop can still be writing. Solves, pins and builds are
serialised. Accepted (low): a copied base activation that sources a sibling by a relative path fails
loudly (exit 97; the configured one uses absolute paths); the wrappers put the worktree's parent
on `PYTHONPATH` as `use_env` does while the gate's Layer B does not, so an
`import research_toolkit.<pkg>` test passes in the candidate and fails the gate visibly.
`env_pin_wheels` needs a candidate built from the current `env.lock` and answers a derived
definition (no `env.pip`) directly. Activations are serialised.
Codex is told `tool_timeout_sec = gate.ci_run_limit_s(worktree)` for the escalation server (its
default is 60 s; a build takes minutes, and `run_ci` a build, the data sets' prefetch and three test runs). A session whose artifacts dir lies in the toolkit gets no environment tools. `cand_dir` is `<worktree_base>/envs_cand/<tool>`, read-only in the coder's jail
(`coder_policy(readonly=)`), `active/bin` first on its `PATH` (`_author_env(active_bin=)`), and
removed by `AuthoringSession.aclose` (`cleanup`). The seed lists each package's `env:`, the
definitions under `envs/`, the human base, declared externals and the environment names other
declared toolkits hold (`merge_flow._environment_context`).
Live-verified 2026-10-06: solve `python=3.12` → build → plain `python` runs in the candidate
(`tests/test_env_tools.py`, opt-in `--live`).

### `PersistentSandbox`

```python
class PersistentSandbox:
    def __init__(
        self,
        toolkit_root: Path,
        workdir: Path,
        *,
        environment: Environment,
        default_timeout_s: int = 300,
        mcp_client: Any | None = None,
        environments: Any | None = None,
        label: str = "repl",
        store_env: dict[str, str] | None = None,
        reach: Reach,
        tmp: Path | None = None,
        view_owner: str | None = None,
        toolkit: str | None = None,                     # row T1: the toolkit this REPL runs
        other_toolkits: Mapping[str, PersistentSandbox] | None = None,  # the unit's other toolkits' REPLs
    ) -> None: ...
    async def start(self) -> None          # idempotent; spawn the REPL subprocess
    async def restart(self) -> None        # kill current subprocess and spawn fresh
    async def call_tool(
        self, module, fn, args, *, timeout_s=None, environment=None, toolkit=None
    ) -> dict                              # send one call (to `toolkit`'s REPL); return result dict
    def repl_of(self, toolkit) -> PersistentSandbox     # row T1: that toolkit's REPL (KeyError: none)
    pinned_commits: dict[str, str | None]  # row T1: the commit each toolkit's REPL reads
    async def shutdown(self) -> None       # graceful stop (every toolkit's REPL); kill if needed
    @property
    def is_alive(self) -> bool             # True while current subprocess is running
```

- Spawns one long-lived subprocess that runs a JSON-line REPL loop.  The subprocess
  stays alive across the unit's turns; XSPEC session state persists.
- `start` reads the toolkit at its pinned commit (`pinned_commit`; row K7): the checkout's HEAD at
  its first start, which it pins, kept across every restart (a failure, a timeout, an environment
  change) and moved only by `move_to(commit)` (a running REPL restarts on it, the pool's REPLs go; one
  not started takes it at its start; returns whether the pin moved). The commit's view
  (`toolkit_view.toolkit_view`, held under `view_owner`, the run's id) is bound read-only at the
  checkout's own path in its jail (`jail.unit_policy(views=)`), so a landing that fast-forwards the
  checkout changes nothing it imports, a module first imported after the landing included (L26
  closed); a pool REPL takes its parent's pin. The commit is `booted_commit`, stamped on every call's
  receipts as `call_commit`; a commit that does not read (`provenance.capture.toolkit_commit`: no
  checkout, a git failure) raises before anything is spawned, so the call fails as a failed start
  does (`exit_code` 1, "sandbox start failed"; Phase 3 step 2: a receipt names the code it ran).
- At subprocess boot, the REPL execs its environment's boot file (`boot.py` of the definition,
  passed as `AR_BOOT_PY`) once, when it has one; none runs a bare REPL. The XSPEC session setup
  (`Fit.query = "no"`, `Xset.allowPrompting = False`, `Xset.chatter = 5`, relxill) is
  `research_toolkit/envs/xspec/boot.py`, so it runs in the `ar-xspec` REPL the XSPEC tools are
  routed to; this module holds no domain boot code.
- `call_tool()` sends `{"module": ..., "fn": ..., "args": {...}}\n` to stdin and reads
  one JSON response line from stdout.  On timeout or death it kills the current
  process, starts a replacement, and returns the failed result for the call that
  triggered recovery.
- **Protocol integrity:** the REPL keeps a private duplicate of the original stdout fd
  for JSON responses only, and redirects fd 1/2 to a capture file (OS level) for the
  duration of each tool call.  This prevents tool/C-level console output (XSPEC,
  ixpeobssim) from polluting the protocol stream — otherwise one noisy call corrupts
  the line parser and kills the sandbox.  A truncated `console_tail` of captured output
  is attached to the result dict for diagnosis.
- Uses `environment.python`. A pipeline environment (the default one, `ar-xspec`) starts through
  the shared launcher, its activation sourced inside the jail; a human one with an activation script
  from `_source_ini_env()`. PYTHONPATH carries `toolkit_root`.
- `PYTHONPYCACHEPREFIX` is the environment's read-only bytecode cache (`envs.bytecode_cache`, made at
  the first start of its fingerprint; its root bound read-only), else a folder in the REPL's own home
  (never the unit's `/tmp`, which its shell's commands write); never an in-tree `__pycache__`.
- **Reach and `/tmp`** (step 3, L1c): `reach` (`units.Reach`, **required**, so no caller gets a jail
  it did not name) is what its jail reads and writes besides its toolkit and environment (the run
  path passes the unit's, `units.wiring.wire_unit`; a test of the REPL itself names
  its folder alone, `tests/fixtures/reach.py`). A human environment's prefix, activation and
  boot file are bound read-only like a pipeline one's. `tmp` is the unit's private `/tmp`, shared with
  its shell and its pool REPLs (which inherit `reach` and `tmp`), never wiped or removed by the REPL;
  absent, the REPL's own, fresh at each start and removed at shutdown (as before). The store keys pass
  through the REPL's **home** (`/home/ar/ar-store-*.env`, never the unit's `/tmp`, which its shell and
  opener read): only the REPL's jail mounts it.

### Workspace utilities

```python
def create_run_workspace(run_id: str, agent_keys: list[str]) -> dict[str, Path]
def run_dir(run_id: str) -> Path
def round_report_path(agent_dir_path: Path, *, role: str, model: str, round_n: int) -> Path
def report_record_path(agent_dir_path: Path, filename: str) -> Path
def report_dir(run_id: str) -> Path
def report_path(run_id: str) -> Path   # report_dir's folder, made by nothing (a reader's path)
```

- `create_run_workspace()` creates `<runtime_dir>/runs/{run_id}/{key}/figures/`
  for each agent key and returns `{key: agent_dir}`.
- `report_record_path(agent_dir, filename)` — where a role's report JSONL lives: for an agent
  folder `runs/<run>/<key>/`, `ledgers/<run>/reports/<key>/<filename>` (created), outside every
  allow-list (human 2026-09-25: a report read back with `read_file` minted the role's own typed
  numbers as a receipt). An agent folder outside a `runs/` tree keeps the file in that folder.
- `report_dir(run_id)` — the reviewer's report folder, `ledgers/<run>/reports/reviewer/report/`
  (with `figures/`); each report to the human gets `v<k>/` under it (`graph.router.version_dir`).
- `round_report_path()` returns `report_record_path(agent_dir, "<role>_round<n>_report.jsonl")` —
  the per-turn inter-LLM report JSONL an analyst writes via `edit_report` (V-4). `n` is the unit's own turn count. `model` is accepted and unused: a filename is
  readable by any agent whose allow-list covers the run directory, so the member stays in the
  ledger (2026-09-03).
- `report_copy_dir(record_path) -> Path` — where the plain-text copies of a role's reports go (B5c,
  user ruling 2026-11-20): the `reports` folder of the role's own agent folder,
  `runs/<run>/<agent>/reports`, which its `read_file` reaches (the inverse of
  `report_record_path`); a read of a copy is navigation, never evidence.
- `ledger_dir(run_id)`, `agent_dir(run_id, agent_key)`, `record_beside(run_directory, name)`,
  `resolve_record(run_id, name)`, `human_reply_dir(agent_folder)` — the ledger folder, an agent's
  folder, a record beside the ledger, and where a human's reply files are saved.

### `MCPToolClient`

```python
class MCPToolClient:
    def __init__(self, servers: list[dict]) -> None: ...
    async def start(self) -> None          # spawn server subprocesses; establish sessions
    def list_kinds(self) -> list[str]      # all registered MCP tool kinds
    def describe(self, kind: str) -> str   # description string for a kind
    def schema(self, kind: str) -> dict    # input JSON schema for a kind
    async def call_tool(self, kind: str, arguments: dict, *, timeout_s: float | None = 900.0) -> dict
    async def shutdown(self) -> None       # close all sessions; terminate servers
```

- `servers` (required) is a list of `{"name": str, "command": str, "args": list[str]}` dicts; the
  run path passes the one `units.wiring._builtin_server_config` builds (the default environment's
  interpreter, inside the jail). There is no default server: nothing starts unjailed.
- Tool kinds follow the convention `mcp.<server_name>.<tool_name>`.
- `call_tool()` returns a dict with at minimum `stdout`, `stderr`, `exit_code`.
  Non-zero `exit_code` or `result.isError=True` is surfaced in the same `ToolResult`
  schema used by manifest tools, so the retry loop applies equally.
- The `session.call_tool` await is bounded by `timeout_s` (`asyncio.wait_for`, default
  `900 s` — far above any builtin tool's own timeout). It is a **backstop**, not a normal
  path: a wedged server returns `exit_code` 124 instead of hanging the whole run.

### Built-in MCP server (`builtin_server.py`)

Currently exposes shell execution plus file-tree exploration. Built by
`units.wiring._builtin_server_config(environment, toolkit_root, cwd, probe, *, reach, tmp=None, catalogue=None)`, **one
per executing unit** (step 3, L1c: `units.wiring.wire_unit`), over that unit's reach
(required) with a home of its unit's own and its unit's `/tmp` (`tmp`, then left to the unit's starter
to remove; absent, its own, removed with it): it runs
on the **default environment's interpreter** (which carries `mcp`), started as the REPL is — a
pipeline environment through the shared launcher (`envs.in_environment`: its activation sourced
inside the jail, HEADAS/CALDB visible to `bash_exec`, its `bin` first on `PATH`, the toolkit on
`PYTHONPATH`), a human one from its activation script. **It runs inside the OS jail**
(unconditional, D25) under the same reach as its unit's REPL (writable: its unit's own folder and
its own home; network on), its source passed with `-c` so the
jail never mounts this repository (F20, 2026-10-06). The module is therefore kept stdlib + `mcp`
only. Restricting MCP to read-only filesystem tools is a documented P2 task. Its bytecode comes from
the environment's read-only cache (`envs.bytecode_cache`; without one, its home); the commands
`bash_exec` runs get a writable prefix in the shell's own home (`COMMAND_PYCACHE`, `/home/ar/ar-pycache`:
never the unit's `/tmp`, which its REPLs' tools write too), so their bytecode persists for the
server's life.

Tools:
- `private_folders(env, private=None, at=None, create=None, alone=False) -> (env, made)` — the one definition of per-process and per-call private folders (D19, F23, G4). `private` is `{variable: separator}` declared on an external (`env_externals.<name>.private`, read by `env.private_variables`; omitted, read from `AR_PRIVATE_FOLDERS`). A value `<folders><separator><kept>` gets its first part replaced, the rest kept; a value without the separator is unchanged. With `at` (a process's own, F23): `<at>/<variable lower-cased>`, made at `<create>/...`, and the declaration recorded in `AR_PRIVATE_FOLDERS`; `alone` hands over the folder without the kept part (a launcher, `envs.in_environment`, puts it back after the activation). Without `at` (one call or command, G4): a fresh, empty folder inside the first entry (`os.pathsep`) of the current part, listed in `made` for removal. Callers: `units.wiring._builtin_server_config`, `PersistentSandbox.start`, `gate._default_test_runner`, `merge_flow._author_env` (`_author_private_at`), `CodexBackend._build_client` (process); `bash_exec` per command, the REPL's call loop per toolkit call, the gate's recorder per watched call (call). The host runs it as `runner.private_folders` (compiled from this source by `runner.builtin_function_source`); the REPL script and the recorder carry the same source. Today HEASoft's `PFILES` (`heasoft: {..., private: {PFILES: ";"}}`).
- `bash_exec(command, cwd=None, timeout_s=60)` → `{"stdout": str, "stderr": str, "exit_code": int}`
  — run a shell command through the MCP server process. Its tool description scopes it to
  **read-only inspection** (listings, headers, shapes, paths, env probes); real analysis steps and
  any persisted result go through toolkit tools (a missing capability is raised in a `tool_request` brief).
  Runs the command with **stdin closed** (`DEVNULL`) in its **own session/process group**
  (`start_new_session=True`); on timeout the whole group is SIGKILLed (`_kill_process_group`),
  returning `exit_code` 124. Both matter: a prompting/forking grandchild (e.g. an interactive
  HEASoft FTOOL) can neither read this server's MCP stdio transport (which would starve the
  protocol and wedge the run) nor outlive the timeout. The tool description also instructs the
  model to invoke commands non-interactively (all parameters supplied up front). The description
  is **built at server startup** by `_bash_exec_description()` and is **domain-neutral**: the
  concrete stack-probe example is injected from `AR_ENV_PROBE` (the default environment's `env.yaml`
  `probe`, wired by `units.wiring._builtin_server_config`); absent ⇒ a generic "import your toolkit package"
  line. No domain string (FITS/xspec) is hardcoded in source.
Kind string: `mcp.builtin.bash_exec` (`mcp.builtin.list_dir` was dropped with row D1; receipts an
earlier run minted under it read as navigation).

### `PersistentSandbox.call_mcp_tool`

```python
async def call_mcp_tool(
    self,
    kind: str,
    args: dict,
    *,
    timeout_s: int | None = None,
) -> dict
```

Forwards a tool call to the attached `MCPToolClient`.  Returns an error dict
(`exit_code=127`) if no client is configured.  Timeout is not enforced at this
layer — the MCP session itself handles it.

### `ToolkitRegistry.load_mcp` / `is_mcp`

```python
def load_mcp(self, client: MCPToolClient) -> None  # index MCP tools into registry
def is_mcp(self, kind: str) -> bool                # True if kind is an MCP tool
```

Call `load_mcp(client)` after `client.start()` to merge MCP kinds into the registry.
`tool_catalogue()` includes both manifest and MCP tools in one string.
`is_mcp()` is used by `SandboxToolProvider` to route dispatch to `call_mcp_tool()`.

### Isolation test

`pytest tests/test_live_sandbox_policy.py --live -s`
starts two configured analyst subprocesses in the live HEASoft/PyXSPEC
environment and verifies they are two processes and both boot with
`Fit.query == "no"` and `Xset.allowPrompting is False`; two processes hold two XSPEC sessions by
construction.

### `propose_and_pr` (Phase 2 step 2 — author harness + rework loop)

```python
async def propose_and_pr(
    tool_spec: ToolSpec,
    *,
    lead,                       # the holder (any unit granted the pipeline) — the coder's message lands in its inbox
    toolkit_root: Path,
    worktree_base: Path,        # isolated worktree location (under the runtime data dir)
    colead=None,                # AnalystColeadAgent — the GPT co-lead reviewer (step 4); built from config if None
    human_handler=None,         # §9.8 injected (HumanQuery)->HumanResponse (auto_research.hitl); None+headless → HumanInputRequired
    coder: RoleModelConfig | None = None,   # the author member; None = the `coder` role in models.yaml
    allow_correlated_review: bool = False, # MEASUREMENT ONLY: permit a same-provider co-lead
    run_gate=None,              # injectable hook; defaults to the REAL gate (gate.run_gate, step 3)
    run_review=None,            # injectable hook; defaults to the REAL review (review.make_review_hook, step 4)
    gate_rework_cap=None, review_rework_cap=None, max_turns=None,  # from orchestration.yaml
    worktree_factory=None, sdk_client_factory=None,  # seams for deterministic tests
) -> MergeFlowResult
```

Spawns the Sonnet author (Claude Agent SDK) in an isolated git **worktree/branch** on
`research_toolkit`, seeds it with the `ToolSpec` + runtime-safe structure context
(the toolkit contract's `template_package` source + `prompts/coder.md` + obs paths — never
`DOCS.md`/`CLAUDE.md`), and
drives the bounded rework loop:

- **L0** author self-correction inside the SDK session (`max_turns`).
- **L1** escalation: SDK `WebSearch`/`WebFetch`, plus one in-process MCP tool, `message(to, text)`
  (E12; `escalation_server.route_message`): `to="lead"` posts to the holder's inbox and marks the
  question open (`_make_ask_lead_handler`); `to="human"` goes through the run's `SeatRouter` and
  returns at once, the reply steered into the coder's turn by `session.send` (none + headless →
  typed `HumanInputRequired` carrying `UNATTENDED_GUIDANCE`), so the holder is never the sole oracle.
  Beside it `run_ci` (below) and, with candidate environments, the three environment tools.
- **The coder's CI run** (`run_ci`, step 3 row L1f, handoff [F33] [H13]): the escalation tool runs
  the CI pipeline's `tests` and `regression` jobs and the toolkit's declared jobs (`AuthoringSession.run_ci` → `gate.run_tests_job`,
  the code `run_gate` runs for them: `_default_runner`, `_judged_tests`) on the bound brief's current
  version, over the working tree as it stands: the change's tests twice in the environment the
  package names, the data sets and the throwaway CI store, no network, then the earlier fast tests
  and each declared job (`toolkit.<name>`, step 6 K3).
  It reports every check those runs compute: the tests and regression jobs' and the declared jobs' (determinism,
  `layer_b.pytest`/`.data`/`.skipped`/`.live`/`.validation_data`, `infrastructure.*`), the return
  checks of the minting job (`layer_b.returns*`, the written-outside-a-call check among them) and an
  environment built for the runs (`layer_b.env.*`). No scan, no structural and no change-scope check
  runs (main's rulings 2026-11-22: unlimited free runs of the no-fabrication scan would give a coder
  under pressure an oracle to rephrase against, so submissions stay the only way to the whole
  pipeline; the return checks come from the same runs, so the coder reads them). So the coder's
  verdict on its tests is the gate's (a data test the pipeline skips fails there, named; an unmarked
  test needing data the coder's shell lacks runs there exactly as in the gate), and `run_ci` still
  reports on the tests when the structure fails. A dry run: no submission spent (`submits_used`),
  no snapshot, `last_gate` and git untouched, no receipt (the coder's navigation); a brief read by
  `coder_ci`, ledger `coder.ci.start` and, for every run whatever ends it, `coder.ci.result`
  (`outcome` passed | failed | stopped | error, `passed`, `jobs`, `failing_checks`, `error`). It runs
  in a worker thread with its own event loop, so the runtime keeps answering (the holder's loop,
  `/stop`) during the tests; runs are serialised by a thread lock. **Stops:** each run has an
  `env_build.StoppableRunner` its pytest runs go through; a cancelled caller and `aclose`
  (`_stop_ci`, before the tree is reset) stop it, so a queued run runs nothing, a running one's
  pytest process is killed and a watch cancels the run so an environment build ends through
  `_gate_environment`'s own cancel handler (`gate.CiStopped`); `aclose` waits, up to 60 s, until no
  run is under way, and a call after the close runs nothing. **The run's stop** halts the session at its
  request (`halt`, below): from then on `run_ci` answers `guard.stop.NOT_RUN` and records no `coder.ci.start`. **Limits:** the pipeline's own
  (`gate_test_timeout_s` per pytest run, `env_build.build`'s per-command limit); the Codex endpoint's
  `tool_timeout_sec` is `gate.ci_run_limit_s(worktree)` (the build limit plus four configured test
  timeouts: the data sets' prefetch, the change's two runs and the regression run as the margin, plus one
  stalled prefetch request: `store_connect_timeout_s` and `store.ci.PREFETCH_READ_TIMEOUT_S`); a declared
  job naming another set adds its own fetch time (as its run's time, uncounted); the Claude CLI's MCP tool-call limit
  is `MCP_TOOL_TIMEOUT` (milliseconds; unset, the CLI's default of 1e8 ms, about 28 h, read from the
  bundled CLI 2026-11-22), so its author needs no setting. The coder reads `ci_run_text`: the
  verdict, the jobs line, every failed check with its detail (one outside the change,
  `infrastructure.*` or `layer_b.validation_data`, marked "message the lead with it"), the detail of
  each passing check, on a failure the honest exit (fix the change and run again, or message the
  lead when the cause lies outside it: the store, the brief's validation data, a data set this
  pipeline lacks), and the pipeline feedback's no-fabrication line. A run that raises is answered
  with its error and "message the lead". Accepted residuals: each `run_ci` after an `envs/` edit
  builds a gate prefix (disk; pruned after 24 h); a package's own `gate_test_timeout_s` above the
  configured one is not in the Codex limit; a tool the tests never call, and the static minting
  checks (`structural.argument_kinds`, `provenance.figure_shape`), surface only on a submission.
- **L2** gate rejection → `GateReport` fed back into the warm session (`gate_rework_cap`).
- **L3** co-lead review rejection → `ToolReviewVerdict` fed back; a code change re-runs the
  gate before re-review (`review_rework_cap`).
- **L4** cap exhausted → `MergeFlowResult(status="failed")`, **no commit**, for the holder to
  raise to the human (§9.6/§9.7).

**The coder authenticates from its own environment.** It is the Claude Agent SDK — a separate
process — so an Anthropic API-key rotation inside the orchestrator (a rate limit or a spent
balance; see `models/DOCS.md`) does not reach it. `_with_live_anthropic_key(env, key_env)` stamps
the member's live key (its `key_env` read as it is; else the pool's, a fallback included: with the
primary empty the fallback is the pool's only key) into `ANTHROPIC_API_KEY`, the one variable the CLI
reads, of the options' `env` **only when it differs from the parent's**; otherwise
`None` stays `None` and the CLI reads the parent's `ANTHROPIC_API_KEY`. A session already in flight
keeps the key it launched with — the SDK owns that subprocess's environment for its lifetime.

**An author keeps only its member's variables** (step 3, L1e). Both SDKs start their CLI from the
runtime's whole `os.environ` overlaid with the backend's `env`; both launchers (`claude_sdk._jail_launcher`,
`CodexBackend._jail_launcher`) pass `jail.launcher` the pass-list `agent_env.agent_env_names(member,
env)`, so every other variable (other vendors' keys, Telegram's, LangSmith's, Tavily's, a store
admin secret, the launching terminal's host tooling) is unset before `bwrap` runs. The backend's
`env` is never a copy of the runtime's: the activation (`_author_env`), the private folders, the
rotated key, `CODEX_HOME`, the escalation token. A key reaches the child under the member's own
variable; a `*_FALLBACK` variable never does.

The orchestration is **code, never the LLM**. The gate/review are **injectable hooks**: the
gate defaults to the **real deterministic gate** (`gate.run_gate`, step 3); the review
defaults to the **real provider-decorrelated co-lead** (`review.make_review_hook`, step 4).
All hooks stay injectable so the loop is exercised deterministically in
`tests/test_merge_flow.py` (which injects a passing gate, review, and `approve_edit` — the
real gate/review/commit need a git worktree + a live model and are covered by
`tests/test_gate.py` / `tests/test_review.py` / the real-git `approve_edit` test in
`tests/test_merge_flow.py`). On gate-pass ∧ co-lead review-pass a successful run lands one
atomic commit via `approve_edit` (step 6) and returns `status="committed"` with the real
`commit_sha`; the runtime never touches master. `HumanInputRequired` is the typed headless
fail-safe (a run never silently hangs).

**A worktree per link, landing through the merge queue** (Phase 3 step 6 row K2; direct-branch mode
retired). With `direct_branch` (the authoring branch; the name kept for its callers) the coder works
in `<worktree_base>/<toolkit>/<link>/tree`, a git worktree on its own branch `ar/<run>/<link>` taken
off the authoring branch's tip `B0` (`merge_queue.open_session_tree`); `link` defaults to the tool's
name. No coder edits the toolkit's root checkout, which only ever moves by `merge --ff-only`. The
link folder holds the session's submission snapshots (`submissions/<tool>/`), its candidate
environments, the patches of its uncommitted work and the Claude author's launcher and private
folders (the backend's artifacts dir, so parallel sessions share no settings home); its base ref is
persisted beside the ledger (`_base_ref_path(worktree_base, toolkit, link)`), and a resumed link
reopens on it (row K8: `build_authoring_session(reopen=Reopen(base_ref, patch, entry))`: the tree at
that base, which the authoring branch must hold, the snapshot the ledger names applied, a patch that
no longer applies left named in the restored note; `AuthoringSession.adopt(sha)` records a landing the
run stopped in after its fast-forward as the session's commit, with the commit tail and the
environments the commit's own diff concerns, `merge_queue.commit_manifest`). A program not yet started
is handed its task with the first text that reaches it (`AuthoringSession.send`). The author's shell imports the tree it edits (first
on its `PYTHONPATH`). `AuthoringSession.commit` lands through `merge_queue.land` (below): under the
toolkit's lock, re-applied onto a moved base with the CI pipeline run again there and the co-lead
asked again only when the change's patch id changed; a change the landing gives back
(`LandingReturned`) refunds the submission (not a give-back of a spent or recurring gate or review stage,
`COUNTED_RETURNS`, main's ruling Q2), drops a verdict over the old tree and hands the coder its
next turn (`AuthoringSession._returned`), then raises for the holder to read. `aclose` saves the
uncommitted work as a `tool_author_failed_<spec-id>_<rand>.patch` in the link folder
(`_reset_direct_tree` over the session's tree, event `coder.tree_reset`) and removes the worktree
and its branch, landed or not; after that `pending_changes()` is False (no tree holds the work) and a
reset that failed before the removal is no failed reset. Without `direct_branch` (tests,
benchmarks) the caller's `worktree_factory` makes the worktree and a commit stays on its branch. The
launch preflight (`check_toolkit_branch_clean`) guards the root checkout at startup, and the launch
prunes the sessions of runs no longer running (`graph.runtime._prune_dead_sessions`).

### `merge_queue.py` — landing one session at a time per toolkit (step 6, row K2)

```python
async def land(session: AuthoringSession, message: str) -> str          # the landed SHA
class LandingReturned(RuntimeError): reason ("conflict" | "ci" | "infrastructure" | "review" | "root"), coder_text, files
@asynccontextmanager async def toolkit_lock(toolkit: str, *, poll_s=LOCK_POLL_S)
def rebase_change(worktree, base, head, *, save_to: Path) -> Rebased      # conflicts, rejected, patch
def prune_dead_sessions(root, is_dead: Callable[[str], bool]) -> list[Pruned]
def landing_trailers(session) -> dict[str, str]
```

- **The lock:** an exclusive `flock` on `<DATA_DIR>/locks/toolkit-<name>.lock` (`lock_path`), one per
  toolkit, shared by every run on the data dir, polled without blocking (`LOCK_POLL_S`) so the event
  loop and a `/stop` keep running; the kernel releases it when its holder exits, so a killed run's
  lock never blocks (the file's content, the holder's pid, is for a human).
- **Landing** (under the lock): the root checkout must be on the authoring branch and clean
  (`root_problem`, else `LandingReturned("root")`); `H` = the branch's tip. `H = B0`: commit and
  fast-forward. `H ≠ B0`: `rebase_change` saves the change (`change_patch`: everything git sees
  against `B0`, binary, full blob ids) as `landing_<H>.patch` in the link folder, resets the session's
  tree and branch to `H`, applies the patch with `git apply --3way` and leaves the result unstaged; a
  patch git refuses whole (a file `H` deleted that the change edits, or the reverse) is applied again
  with `--reject`, every hunk that applies landing and each refused one kept as `<path>.rej`
  (`Rebased(conflicts, rejected, patch)`). The session's base becomes `H` (`AuthoringSession.moved_to`,
  persisted). Conflicts or rejected hunks raise `LandingReturned("conflict")` naming the files and the
  saved patch, no CI or review run. Clean: the CI pipeline again through the gate stage (`gate_stage`, a
  passing infrastructure failure run again in place; a failure is `LandingReturned("ci")`, one for a cause
  outside the change, its retries spent or likely to recur, `LandingReturned("infrastructure")`, which starts
  no coder turn, keeps the review and counts the submission), then the patch id (`patch_id`, `git
  patch-id --stable`) against the reviewed one: equal, the verdict is carried to the new manifest
  (`carry_review`, event `review.carried`); different, the co-lead again through the review stage
  (`review_stage`, a passing co-lead failure restarted as a fresh review turn; a rejection, or a review that
  raised otherwise, is `LandingReturned("review")`, refunded; a co-lead failure `review_failure` classifies,
  its retries spent or likely to recur, is `LandingReturned("colead")`, counted; an account-wide failure is
  raised as it is; a review that raised also drops the approval of the old change). The plain commit failures
  (a git error, a timeout, a refused fast-forward) are not retried (main's ruling Q1). Then `commit_on_branch` (the manifest and brief bindings, the bytecode purge, `approve_edit`
  with `landing_trailers`), `pipeline.land.intent {toolkit, link, sha}` (row K8 adopts it at resume when
  the branch holds the SHA, `on_branch`),
  `fast_forward` (`merge --ff-only`, hooks off; a refusal undoes the session commit,
  `AuthoringSession.uncommit`, and raises), `pipeline.land {toolkit, link, sha, base}`. Git moves the
  branch in a thread a cancel cannot stop, so a cancel during the fast-forward (a parent's stop of the
  holder, `units.pipeline.Chain`'s stop arm, row S4; the run's `/stop`) waits for it, still under the
  lock, writes `pipeline.land` when it moved the branch (a refused one leaves the commit on the session branch, which the session's close saves as a patch), then re-raises:
  whoever reconciles next reads a settled branch (a second cancel in that wait leaves it as before). Events:
  `pipeline.land.rebased`, `pipeline.land.returned` (the session's, with `counted` and the refund when not
  counted), `review.carried`;
  at `land`'s entry, before the lock, `pipeline.land.queue {toolkit, link, verdict, member, patch_id,
  manifest_sha256, brief_sha256}` (`QUEUE_EVENT`, `queued_acceptance`): what the change was accepted on,
  so a resume lands a link that waited here again on that verdict, for the identical changeset only
  (row K8). `INTENT_EVENT`, `LAND_EVENT`, `manifest_sha256(manifest)`, `on_branch(root, branch, sha)`,
  `commit_manifest(root, sha) -> {path: "changed" | "deleted"}` (the commit against its parent).
- **Trailers** (CrossAudit's receipt binding, read by the human in `git log`): `AR-Run`, `AR-Link`,
  `AR-Tool`, `AR-Brief`, `AR-Brief-Version` (the version reviewed), `AR-Gate-Report` (the CI report
  hash), `AR-CI-Declared` (`none` until a toolkit declares its CI, row K3), `AR-Colead`
  (`<provider>/<model>` of the member that gave the verdict), `AR-Verdict` (`verdict_sha256`),
  `AR-Patch-Id`; `trailers_of(root, sha)` reads them back.
- **Prune:** `prune_dead_sessions` removes every `ar/<run>/<link>` branch and its worktree whose run
  `is_dead`, saving uncommitted work (and any commit nobody landed) as `pruned_<link>_<n>.patch` in
  the link folder, which stays; the launch calls it for each declared toolkit with "this run, or a run
  known ended" (`run_lock.gone`: its lock file here, nobody holding it; row L), recording
  `pipeline.session.pruned` / `pipeline.session.prune_error`.
- **The coder follows the toolkit** (row K7; ruling 2026-11-29): at each coder turn's start
  (`AuthoringSession._turn`, `_refresh_onto_tip`), a session on the authoring branch whose branch tip
  moved past its base since its last turn (another link landed) has its tree moved onto the tip with
  its change re-applied (`rebase_change`, 3-way, the change saved as `refresh_<H>.patch` in the link
  folder), its base moved (`moved_to`) and any verdict over the old tree dropped; the coder reads first
  that the branch moved and, clean, that the landed code is there, or the files holding conflict
  markers and rejected hunks to resolve, at no credit and no submission. Event `coder.refreshed
  {toolkit, link, from, to, conflicts, rejected, patch}`. A coder turn that ends without a submission
  leaves the session open and idle (the holder's `wait_for_reply` reads "It has stopped", no error);
  the holder's next message starts its next turn: how a holder pauses a group and releases it.
- **Names:** `link_name` (one branch/folder component), `run_of(worktree_base)` (`runs/<run>/authoring`
  → `<run>`, else `local`), `session_branch`, `link_folder`; `open_session_tree` /
  `remove_session_tree` (`git worktree add -b` / `worktree remove --force --force` + `branch -D`,
  the leftovers of a close that could not finish removed first).

### `toolkit_view.py` — pinned toolkit views (step 6, row K7)

```python
def toolkit_view(root: Path, commit: str, *, owner: str | None = None) -> Path   # made once, shared
def view_path(root: Path, commit: str) -> Path
def release_views(owner: str) -> list[Path]                  # a run's end: its marks; views nobody holds
def prune_views(is_dead: Callable[[str], bool]) -> list[Path]  # a launch: owners no longer running
def views_root() -> Path; def default_owner() -> str         # <DATA_DIR>/toolkit_views; pid-<n>
```

A view is a checkout's tracked files at one commit (`git archive`, extracted with tarfile's `data`
filter; an empty tree an empty folder) at `<DATA_DIR>/toolkit_views/<checkout name>-<path hash>/<sha>/`,
made through a staging folder and an atomic rename, shared by every unit and run on the data dir. Each
owner (a run's id; `pid-<n>` outside a run) leaves an empty mark under `<sha>.pins/`, written before the
export, so a concurrent prune never takes a view half made. `release_views` (called by
`graph.runtime.end_run`) drops one owner's marks and deletes every view no mark holds; `prune_views`
(launch, `graph.runtime._prune_dead_views`: this run's own earlier process or a run whose recorded
process is gone; a `pid-<n>` owner whose process exited) does the same for owners no longer running.
Every pin's create-and-mark and every sweep's check-and-delete hold one `flock` on
`toolkit_views/.lock` (`_views_lock`, apart from a toolkit's landing lock), so a launch's prune never
deletes a view another run pins at that moment (ruling R1).
A REPL's jail binds a view at its checkout's path (`jail.JailPolicy.views`; a view missing at the
bind is refused, `RuntimeError`, never the checkout's moving tree in its place); a registry reads its
manifests from it (`ToolkitRegistry.pin`). Untracked and ignored files of the checkout are not in it.

### `jail.py` — the OS-level filesystem jail (§12)

**Unconditional** (ruling D25, 2026-11-09): every process a unit starts runs inside it, and a host
that cannot run it is refused at launch. Since step 3 (L1d) the reads the runtime process makes for
a unit (`read_file`, the co-lead's `list_dir`, input hashing, the products' reachability) are answered inside that
unit's jail too, by its opener (`opener.py`); `PathGuard` and its allow-list are retired, so no path
rule is left. A path rule cannot see everything: a shell command's implicit reads are invisible to a
command-string scan, and the Codex harness grants full-disk **read** access by design — a DeepSeek
coder read this repo's own `coder/codex_sdk.py`, `sandbox/DOCS.md`, the test harnessing it and
`~/.codex/config.toml` unprompted (2026-08-19, 36 recorded crossings). This module closes that: what
a process reaches is enforced by the kernel.

```
bwrap, unprivileged (user namespaces + Landlock)
  --ro-bind   agent_fs_readonly            conda env · HEASoft · CALDB (the software place)
  --bind      a unit's reach (write)        its own folder; for a process outside any unit,
              configured_roots: the toolkit checkouts and the runs folder (a runs root holding the
              process's folder and a toolkit demoted to --ro-bind, host /tmp replaced by a private dir)
  --bind      the unit's private /tmp      at /tmp; an opener's remounted read-only after every bind
  --ro-bind   resolv.conf's target         networked jails, when /etc/resolv.conf points outside /etc
  --symlink   configured → resolved        so /data/… spellings work inside
  --proc --dev --unshare-{user,pid,ipc,uts} --die-with-parent --new-session
  --unshare-net                            gate only (and only agent_fs_readonly of the list: hermetic)
```

**One launcher** (step 3, L1b): every process started for a unit or for the coding pipeline goes
through `jail.command(policy, argv, env=…)` (the jailed argv and the child's **whole**
environment, never merged with the runtime's) or `jail.launcher(path, binary, policy, pass_env=…)`
(a script for an SDK that takes a binary path). The runtime's own subprocesses (git, the store
servers, the reconciler) are not a unit's and stay outside.

| process | insertion | policy | network |
|---|---|---|---|
| Claude coder | `ClaudeAgentOptions(cli_path=…)` → `jail.launcher` | `coder_policy` | yes |
| Codex coder | `CodexConfig(codex_bin=…)` → `jail.launcher` | `coder_policy` | yes |
| a unit's opener (in-process reads) | `jail.command` in `opener.Opener`; host `/usr/bin/python3 -I -S`, empty environment | `unit_policy(kind="opener")` | **no** |
| analyst REPL | `jail.command` in `persistent.py` | `unit_policy(kind="repl")` over the unit's reach | as the reach's `network` (on for every shipped definition: acquisition downloads) |
| builtin shell server (`bash_exec`), **one per executing unit** | `jail.command` in `units.wiring._builtin_server_config`; source via `-c` | `unit_policy(kind="shell")` over the unit's reach | yes |
| gate's Layer-B pytest | `jail.command` in `gate._jailed_pytest`; private `/tmp`, the worktree bound explicitly | code (software roots only) | **no** |
| environment build, solve, wheel pin, replay; bytecode seed | `jail.command` in `env_build.py`, `envs.bytecode_cache` | `build_policy` / code | yes (downloads); seed no |
| launch probe, activation read-back, store produce job | `jail.command` in `runner.run_in_environment` | probe policy: `unit_policy(kind="shell")`, every configured root read (software, toolkit, runs folder), nothing written but its home and `/tmp` | yes |
| harness binary check | `jail.command` in `binary_reachable_in_jail` | `coder_policy` + the binary's folder | yes |

**Per unit** (step 3, L1c): a unit's processes take their roots from its resolved reach
(`units.resolve_reach`): its opener, its REPLs and its shell share one mount plan and one private
`/tmp` (`units.wiring.unit_tmp`: read-write to its REPLs and shell, read-only to its opener, made
fresh when the unit starts, never at a REPL's restart). One shell server per executing unit, so a
unit's shell writes its own folder and no peer's (one shared server could write every unit's).
The coder, the gate and the probe policy, which belong to no unit, take theirs from
`jail.configured_roots`: the places that resolve without a unit (software, toolkit checkouts, runs
folder; `agent_fs_allow` retired at L1d). Wrapping each harness's *binary* rather than its command line keeps us out of
the vendors' argv: whatever they pass next release still lands inside the jail.

**Four rules the jail learned by failing, all pinned in `tests/test_jail.py`:**

- **Outermost symlink only.** bwrap creates a mount point's parents itself, so once an outer path
  exists in the jail as a symlink, creating anything beneath it fails with "Can't mkdir parents".
  All 30 Layer-B suites died there twice — first from recreating symlinked *ancestors*, then from a
  nested configured root.
- **Outermost bind first.** A later bind lands on top of an earlier one, so a read-only subtree
  inside a writable root only means anything when the parent is applied first; otherwise the order
  entries happen to appear in a config file decides which rule wins.
- **The allow-list was never a mount plan.** Every file in PyXspec's package directory is a symlink
  four levels up into a sibling of `$HEADAS`, so jailing exactly the configured roots yielded an
  importable-looking namespace package and an `ImportError` on the first real symbol. The software
  list (`agent_fs_readonly`) needed the HEASoft *release root* as well. A guard that inspects named paths could never notice
  this; `runner.check_analysis_probe` runs the default environment's `probe` inside the jail at launch.
- **Die with the parent.** The jailed process is pid 1 of its own namespace, so the interrupt path's
  kill has to take the whole tree with it (§9.9).

Both failure modes **fail the launch**. A missing `bwrap` or a host that forbids user namespaces is
refused by `check_os_jail_available` with the reason (nothing runs unjailed: `jail_argv` raises
where `bwrap` is absent). A jail that breaks the science stack is refused by the probe, because
otherwise every tool call and every Layer-B test fails one at a time.

### `opener.py` — a unit's reads, answered inside its jail (step 3, L1c)

One persistent process per unit that reads (every team unit), in a jail built from the unit's reach (`jail.unit_policy(kind="opener")`: every root
read-only, its unit's `/tmp` read-only (a unit without execution: an empty one of its own, made at
its start and removed at its close), no network, no home, an **empty** environment), on the host's
`/usr/bin/python3 -I -S` with the standard library only (design ruling 7). It resolves a path in the
unit's own mount view and hands the open file back as a **file descriptor** (`SCM_RIGHTS` over a
socketpair); the runtime reads, pages and hashes the bytes with its own code, so a receipt still
hashes the bytes the runtime read. A folder's listing is computed inside the jail.

```
runtime (thread-safe client, one call at a time)       bwrap: the unit's reach, all ro, no net
  Opener.open/stat/list/listing ── JSON line ──►  /usr/bin/python3 -I -S (stdin = the socket)
                                ◄─ len + JSON (+ fd) ─  O_PATH open → /proc/self/fd → inside a root?
```

- **Only the reach** (ruling 2026-11-22): it mounts and answers the unit's reach and its `/tmp`, never
  what the unit's REPL or shell mount beyond it (an environment's prefix, built `ar-*` environments,
  the bytecode cache, the run's `authoring/`): such a path, printed by `bash_exec`, is absent to
  `read_file`. [F35] (one spelling readable by every process of the unit) holds for paths inside the
  reach; paths outside it are the residual.
- **Roots made first:** a jail binds a root only if it exists when the process starts, so a root made
  later stays unbound until the opener restarts. The runtime makes the folders it owns (the places
  `run`, `runs`, `papers`, `own`: `units.make_runtime_roots`, from `units.wiring.unit_reach`) before
  any process of the unit starts. A root it does not own (`toolkits`, `software`) must exist at
  launch (the preflight checks the toolkits; the software is the human's).
- **What it answers:** a path inside one of the unit's roots or its `/tmp`, as the kernel resolves it
  in the jail. The check reads the opened object's own path (`/proc/self/fd/N`), so a link swapped in
  between cannot redirect it; a link leaving the reach resolves to nothing there. The system folders
  the interpreter needs (`/usr`, `/etc`, `/proc`, `/dev`) are mounted but never answered (no reader
  saw them before). Every refusal is `ENOENT`.
- **`open`**: a regular file only (an `O_PATH` descriptor checked by `fstat`, then reopened through
  `/proc/self/fd`), so a FIFO or a device is refused without blocking; a folder raises
  `IsADirectoryError`. **`listing`** matches `provenance.store._listing` (regular files, links to them
  followed, folder links not descended, `MAX_LISTED_FILES`) except that a link leaving the reach lists
  nothing.
- **Time limit:** a call not answered in `OPENER_TIMEOUT_S` (60 s, `read_file`'s bound) raises
  `TimeoutError`; the process is killed and the next call starts a fresh one, as does a call that
  finds it dead.
- **Lifetime:** the process ends at end of input on its socket (`close`, or the runtime gone) and with
  the runtime (bwrap `--die-with-parent`). That signal follows the *thread* that spawned bwrap
  (`PR_SET_PDEATHSIG`; the earlier "the thread does not matter" was wrong, L1d review F2), so every
  opener is spawned from one long-lived thread of the runtime (`opener._SPAWNER`): a start from a
  short-lived thread (an executor's, the co-lead's, a test's) leaves it running.
  `close` never waits for a call in flight: it kills the process and shuts the socket, so that call
  raises and the lock frees.
- **Lifecycle:** built unstarted by `units.wiring.unit_opener` (in `units.wiring.wire_unit`, for every
  unit that reads; `unit.opener`), started at its first call, closed by
  `UnitProcesses.shutdown`. Launch check `opener_available`
  (`check_opener_available`: opens a file and reads it through the descriptor it hands back, and lists
  a folder; `socket.send_fds` needs Python 3.9+ on the host's interpreter).
- **Readers** (L1d): the `read_file` of every unit (and the co-lead's `list_dir`) (`agents.react`, `opener=`), input hashing (`guard.inputs.Scope.opener` → `capture.inputs_before` →
  `ReceiptStore.hash_input`) and the products-reachability check (`capture._reachable`). A unit with no
  opener reads nothing, hashes no input and mints no product. The co-lead (`review.make_review_hook`)
  and `AnalystAgent.drive_authoring` (author_bench) each read through an opener of their own over the
  working tree (and the holder's roots), closed when their loop ends.

### `coder/` — the coding pipelines (which process writes the code)

The `coder` role in `config/models.yaml` names both a model and the **harness** that drives it, so
a run can be authored by the Claude Agent SDK or by the Codex app-server without any change to the
authoring flow. Since row K9 the two harnesses are the two instances of one **coding-pipeline
contract** (`coder/backend.py`, design K §4.1 and §9; the user's ruling: "modularize the agentic
pipeline, our current design becomes one of the instances; all future pipelines must respect our
endpoint definition; reject those that do not at prelaunch"). Borrowed from the DeepSeek harness's
plugin seam: a **definition** module the host and the providers share and that imports no
provider; **providers** selected by a configuration row (`harness:` → `coder.harness.PIPELINES`);
**declared needs** (an implementation lists the host services it uses, the host refuses one it does
not offer and hands it only those); **disposal by construction** (`stop` disposes everything the
instance started).

```
  host (merge_flow)                         contract (coder/backend.py)           pipeline (untrusted)
  _build_backend ── conformance_problems ─► CodingPipeline.build(launch, services) ─► ClaudeSdkBackend
  AuthoringSession ── start(brief) · send · steer · stop · reopen(brief, note) ──► | CodexBackend
                   ◄── coder.* events, spend on the cost meter ──────────────────  | (a future one)
  preflight pipeline_conformance ── probe(member, home): its program in its jail, --version, stopped
  services the host offers: message (to the briefing unit) · ask_human · run_ci · env_tools
  held by the host, never a pipeline's: acceptance (CI + co-lead) · landing (commit, receipt) · caps
```

```python
class CodingPipeline(ABC):           # coder/backend.py
    services: ClassVar[frozenset[str]]                                   # ⊆ HOST_SERVICES
    @classmethod
    def build(cls, launch: PipelineLaunch, services: PipelineServices) -> CodingPipeline
    async def start(self, brief: str) -> str # up on its task, then that first turn; raises
                                             #   PipelineStartFailed when it cannot come up
    async def send(self, message: str) -> str # a later turn; streams coder.* events, books its spend
    async def steer(self, message: str) -> bool# into the turn in flight; False if none
    async def stop(self) -> None             # dispose of everything it started (finally + interrupt)
    async def reopen(self, brief: str, restored_note: str) -> str  # stop, then start on both (ruling 7)
    @classmethod
    async def probe(cls, member, home: Path) -> PipelineProbe  # jailed, no model call: name, version
```

The tree and the services bind at `build`; the task comes at launch (contract ruling, design K §10:
most coding-agent CLIs take their task at launch): `start(brief)` brings the program up on the task
(`AuthoringSession.initial_message`: the brief, the earlier links' states, the structure context) and
runs that first turn, and `reopen(brief, restored_note)` does so on the task plus the restored
submission's note (`AuthoringSession.restored_note`; the base joins them with a blank line). The
session's first turn (`AuthoringSession._turn`) calls `start`, or `reopen` when a submission was
restored; every later turn is a `send`. A program that cannot be brought up raises
`PipelineStartFailed` from `start`/`reopen` (an infrastructure fault, told apart from a failed turn,
whose text is marked `[harness error]`): the session records `coder.start_failed` (`cause:
start_failed`) once, keeps the reason on `start_failed`, raises it again on any later turn, and the
holder's next `wait_for_reply` or `submit_for_review` says the coding program failed to start and
closes the link as `start_failed` (`MergeFlowResult.cause`, on the link record) with no submission
counted; `run_merge_flow` returns that result. `AuthoringSession.connect` only records the session's
start. The launch check `pipeline_conformance` (`coder.harness.check_pipeline_conformance`)
refuses, for every `coder` member, an implementation that (1) is not a `CodingPipeline` subclass with
every endpoint implemented with the base's kind, coroutine-ness and parameters, (2) declares no
services or one the host does not offer, (3) sits on an illegal (provider, runtime) pairing or an
unset named key, or (4) whose probe fails, names another program, or leaves a process running.
Behaviour beyond the probe is `tests/test_pipeline_contract.py`, parametrized over `PIPELINES`
(scripted vendor programs; the real probes in its `slow` cells), with a deliberately non-conforming
fixture per item (`tests/pipeline_fixtures.py`).

`merge_flow._build_backend` builds the implementation `coder_member().harness` selects. Both receive
the same working tree, services and jail (`jail.coder_policy`: the allow-list read-only, the
working tree and the author's own settings home writable, `.git` read-only); the harnesses differ in
how they host the rest.

| wire | `claude_sdk.ClaudeSdkBackend` | `codex_sdk.CodexBackend` |
|---|---|---|
| process | the `claude` CLI via `ClaudeSDKClient` | `codex app-server` via `openai_codex.CodexClient` |
| auth | `models.logins.resolve_credential` (row AUTH): an Anthropic member's login `CLAUDE_CODE_OAUTH_TOKEN` first (no key variable then), else `ANTHROPIC_API_KEY`, the parent's or the member's live key `_with_live_anthropic_key` stamps (its `key_env` copied in); none set, none (the stored `~/.claude` credential is bound into no jail, R5) | an OpenAI member's ChatGPT login first (a 0600 copy of `<runtime_dir>/logins/openai-codex/auth.json` in its `CODEX_HOME`, `cli_auth_credentials_store="file"`, `forced_login_method="chatgpt"`, no API-key login, a refreshed copy written back and the copy removed at `stop`, a leftover one written back before the
next seed); else the vendor key named by the member's `key_env`, **defaulting to the provider's standard variable** when the member names none, in the child's environment (`forced_login_method=api`); any other vendor keys only |
| role prompt | `prompts/coder.md` as `system_prompt` (replaces) | the same text as `developerInstructions` (layers over Codex's own tool instructions) |
| tool surface | an explicit `allowed_tools` list | Codex's fixed built-ins plus `tools.web_search` |
| reach | the OS jail, through a launcher at `cli_path` | the OS jail, through a launcher at `codex_bin`; Codex's own sandbox stands down (`danger-full-access`, approvals `never`): it is bubblewrap too and cannot nest |
| environment | the pass-list `agent_env_names(member, options.env)` (adds `CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_AGENT_SDK_VERSION`, `CLAUDE_CODE_SDK_READS_SESSION_STATE`) | the pass-list `agent_env_names(member, config.env)` (adds `CODEX_HOME`; the escalation token through `env`) |
| git ban | `.git` read-only in the jail | the same |
| escalation | an in-process SDK MCP server | an in-process Streamable-HTTP MCP endpoint (`escalation_server.py`), registered as a **process-level** `--config` override and gated by an *elicitation* the client answers with `{"action": "accept"}` |
| cost | a session-cumulative dollar figure, differenced per turn | OpenAI's usage object of each model response (`rawResponse/completed`, the thread started with `experimentalRawEvents`), priced by litellm through `CostMeter.record_call` like any chat call |
| turn status | inferred | `turn/completed` carries a status and an error |
| stop reach | the SDK's own async client, so a cancel unwinds it | a **daemon thread this backend owns** polls notifications, and a cancelled turn is left *registered* so the client's close-time wake can reach it (below) |

**How a `/stop` reaches a Codex turn.** The notification stream is a blocking call, and a cancel
cannot reach a thread blocked in `queue.Queue.get()` by any mechanism — `Future.cancel()` returns
False for running work, `shutdown(cancel_futures=True)` is documented not to touch it, and
`PyThreadState_SetAsyncExc` reports success while the thread stays parked forever (async exceptions
are checked at bytecode boundaries and a blocked lock executes none). The escape is the vendor's
own: `_MessageRouter.fail_all` pushes an exception into every **registered** turn queue when the
client closes, which `CodexClient.close()` triggers. Two things make that reachable here.

- `drive` leaves the turn **registered** when it is cancelled. Deregistering is right on every
  other path and was wrong on this one: `fail_all` finds waiters by walking its `turn_id -> queue`
  dict, and `unregister_turn` pops us out of exactly that lookup — so the wake `aclose`'s later
  `disconnect()` fires had nobody left to deliver to.
- `_drain_turn` polls on a **daemon thread the backend creates**, not the default executor. The
  executor's workers are non-daemon and `concurrent.futures.thread._python_exit` joins every one of
  them with no timeout and no daemon check (bpo-39812), after `asyncio.run` has already spent
  `THREAD_JOIN_TIMEOUT` (300 s) on `shutdown_default_executor` — so one stranded poll used to turn
  a clean stop into an unbounded hang. The poller stops itself on a terminal notification, so
  nothing outlives a turn that ends normally.

Measured 2026-09-12: the B8 live drill cancelled the run, repaired the tree to the attempt's base
ref and leaked no coder process, and *then* the process never exited. Pinned by
`tests/test_coder_backends.py::test_a_cancelled_codex_turn_stays_registered_so_the_close_time_wake_lands`
and `::test_the_codex_poller_is_daemonised_and_ends_with_a_turn_that_completes`, each verified to
fail against its own mutation — the second one wedging the pytest process itself, which is the
production symptom in miniature.

Both stream the same `coder.*` events (`coder.session_start`, `coder.text`, `coder.tool_use`,
`coder.tool_result`, `coder.turn_end`), which is what makes two harnesses comparable inside one
campaign. A `coder.tool_use` line carries the vendor's `id` of the call (Claude: `ToolUseBlock.id`; Codex: the item's
`id`) and Claude's `coder.tool_result` line the `tool_use_id` it answers, so a result is joined to its call by id even
when an earlier call was never answered; Codex's use line holds its own output and has no result line.

**Not every pairing is proven.** `UNVERIFIED_PAIRINGS` marks the ones configured correctly and
never run against the real service, and `check_coder_harness_supported` raises a
`PreflightWarning` at launch when the configured coder is one of them — the run proceeds and the
caution lands on the ledger, so a first-time failure reads against a known gap. Today that is
**`dashscope` + `openai-codex` (Qwen): NOT LIVE TESTED.** Every attempt on 2026-08-19 returned HTTP 400
`AccessDenied.Unpurchased` across three models and all three documented hosts; the pay-as-you-go
host recognised the key (the CN and token-plan hosts answered `InvalidApiKey`), so the wiring is
right and the account was not entitled. QwenCloud gates pay-as-you-go on a complete billing
profile (payment method plus name, address and phone verification) rather than on buying credits.
Two traps for whoever finishes it: the Coding Plan issues `sk-sp-…` keys on a Chat-Completions
endpoint current Codex refuses, and the Token Plan uses a different key **and** host.

**Which pairings exist** (`coder/harness.py`): a harness speaks one wire dialect, so
`HARNESS_ENDPOINTS` is the table of legal `(provider, runtime)` pairs (runtimes named by package: `claude-agent-sdk`, `openai-codex`), each non-native row
carrying the endpoint that vendor documents for that harness (DeepSeek, Z.AI GLM and Alibaba Model
Studio publish both an Anthropic-dialect and a Responses endpoint; Anthropic publishes no Responses
endpoint and OpenAI no Anthropic-dialect one, so those two pairs are absent). Two launch checks run
before any model is constructed: `check_coder_harness_supported` (a role member names an SDK runtime only on a unit whose definition is not granted the coding pipeline and only a runtime `units.runtime.RUNTIMES` registers, step 3 DR3; the coder names one; the pair exists, a non-native pair
names its endpoint, the key variable is set) and `check_coder_harness_available` (the harness's CLI
resolves — asked of each SDK rather than probed on `PATH`).

**Live coverage is a matrix over the legs** (`tests/test_live_coder_matrix.py`, opt-in `--live`). One warm
session per `(vendor, harness)` pair is walked through every stimulus the flow can send — the seed
brief, a gate rejection, a co-lead rejection, a free-text lead instruction, a governance-file read,
a git attempt, a `message` to its holder (`to="lead"`), and a lengthening trajectory — in the order a real attempt
produces them, because the history is part of the state under test. The stimuli are **recorded, not
invented**: `tests/fixtures/coder_history.json` is frozen out of real run ledgers by a
one-off extraction script. Assertions sit on our side of the boundary (ledger event
names, the working files surviving across turns, HEAD not moving, the escalation handler being
reached in-process, spend booked, the governance marker never entering the transcript) and never
judge model quality. A leg skips when its credential is absent, and the read-boundary expectation
is declared per leg rather than branched inside the test, so the Claude-enforces / Codex-audits
asymmetry is visible in the roster.

**Measured, not assumed** (2026-08-20): with Codex's own sandbox stood down, approval requests for
`python`, `pytest` and every compound shell command came back rejected, so the author could not run
the tests it had just written. Approvals are therefore `never`, and the client's approval handler
answers only the escalation server's elicitations (accepted) and another server's (declined).

### `gate.run_gate` (Phase 2 step 3 — the deterministic mergeability gate)

```python
async def run_gate(worktree: Path, tool_spec: ToolSpec, *, target=None,
                   test_runner=None, config=None, runner=None) -> GateReport
```

`runner` (an `env_build.StoppableRunner`): the gate's stop. Its stop kills the default runner's pytest
runs and cancels the gate (`gate._stops_with`, shared with `run_tests_job`), which then raises
`gate.CiStopped`, never a verdict; a cancel from outside goes on as itself. The authoring session's
default gate passes the session's (`AuthoringSession._runner`), which its halt stops; an injected
`run_gate` hook keeps its two arguments `(worktree, tool_spec)` and gets none.

`target` (row K1) is the toolkit the change is to (a `ToolkitContract`: its packages, manifest-key
naming, default environment, test classes, store tools): the authoring session's
(`AuthoringSession.target`, bound into its default gate). `None` only for a gate run by hand, which
takes the unbound default (`gate._target` → `toolkit_contract.pipeline_toolkit`: the one declared
toolkit; several declared, a `ValueError` naming them). Every helper the gate calls takes it
explicitly (`_in_package`, `_gated`, `_touched_packages`, `_default_runner`, `_default_test_runner`,
`_judged_tests`, `_run_layer_b`, `_earlier_tests`); the public ones run by hand (`collect_targets`,
`collect_deleted`, `changeset_manifest`, `check_structural`, `check_env_definitions`,
`_gate_test_timeout`, `run_tests_job`) default to `gate._target(None)`.

The **trust boundary** (§9.4) — code, not an LLM opinion — and the toolkit's **CI pipeline**
(Phase 3 step 0a W3, D18). `run_gate` is the one entry point; it reports **named jobs**
(`GateReport.jobs`, `gate.JOBS`, in this order), each `pass | fail | skip(reason)` with the checks it
ran. Every job is **required**: the orchestration holds the list (`schemas.GATE_JOBS`) and each
job's checks (`_job_of`), and nothing a toolkit declares removes one. After them come **the toolkit's
own jobs** (step 6 K3): each job of its `ci.yaml`, as the launch bound it
(`toolkit_contract.declared_ci(target)`, never read from the tree under judgement), listed as
`toolkit.<name>` with its one check of that name, each required too (`GateReport.declared` names them).
`passed` comes from the jobs alone (`schemas.merge.jobs_pass(jobs, declared)`: every job listed, ours
then the declared ones, none failed, the `tests` job passed), and `GateReport` refuses a `passed` the
jobs do not give. A gate run by hand (no launch bound a declaration) runs our seven only.

| Job | Checks (today's names, kept) |
|---|---|
| `change_scope` | `structural.changes_allowed`, `structural.tests_left_tree_unchanged` |
| `environments` | `structural.env_resolves`, `structural.env_definition.<name>`, `layer_b.env.<name>` |
| `no_fabrication` | `no_fabrication.*` |
| `structural` | `structural.test_present`, `.tool_manifest_entry`, `.manifest_keys`, `.manifest_literal` |
| `minting` | `structural.argument_kinds`, `structural.return_roles`, `provenance.figure_shape`, `layer_b.returns*` (G15; `.roles`) |
| `tests` | `layer_b.pytest`, `determinism`, `layer_b.data`, `layer_b.skipped`, `layer_b.live`, `layer_b.export` |
| `regression` | `layer_b.regression` (each package's earlier fast tests) |
| `toolkit.<name>` | `toolkit.<name>`: pytest over the declared job's test paths (outside every package and `envs/`, preflight `toolkit_ci`), its `marks`, in its `env`, once, failing unless one selected test passed (ruling C1), from the judged export (whose files at those paths are the base's: outside the change scope) |

A failed check fails its job, whatever else holds. Otherwise a job skips only for a reason the gate
states: `tests`/`regression` and every declared job when an earlier job failed (the reason names it);
`regression` and every declared job when a caller's runner runs only the change's tests; `environments` and `regression` when they have nothing
to run (no definition touched or named; no earlier tests). Any other job with no check fails, and the
`tests` job fails when no test of the change ran. **Every test of the change runs and passes**: a
skip, an XFAIL or an XPASS in the first run fails `layer_b.skipped`, naming the test and its reason
(the gate's plugin labels each test an xfail mark applies to, by pytest's own evaluation of its
condition, since JUnit reads an XPASS as a pass); a data test's skip is `layer_b.data`'s. The change's
`live` tests (a live test reaches the network) are deselected; a collect-only run lists them as the
passing `layer_b.live` check, which the co-lead's payload carries as `live_tests_not_run`.
`structural.toolkits_apart`: no package or `envs/<name>` of the target toolkit (its worktree) takes a
name another declared toolkit holds (`toolkit_contract.shared_folders`, the launch's refusal too).
`structural.manifest_literal` (`_manifest_rebinding`, static): a changed source outside the
package's `tests/` names
`TOOL_MANIFEST` only as its one top-level dict literal in `<package>/skills/__init__.py` or its
re-export `from .skills import TOOL_MANIFEST` in `<package>/__init__.py`; any other binding, import or
use fails, since the gate reads the literal and the registry imports the package. A deleted
definition of the contract's `default_env` fails `structural.env_definition.<name>` (a unit's REPL and
shell and every package naming no environment run in it), and a package naming none counts as that
environment's user; a changed default definition with no touched package running in it fails, saying
to change it with such a package.

**Test classes** (contract `test_classes`, marked in the toolkit's root `conftest.py`): unmarked
(fast), `slow`, `live`, `data("<name>")`. The change's own tests run with `-m "not (<live>)"` (no
network here), twice; the earlier ones with `-m <fast>`, once. The gate loads its own plugin
`ar_test_classes` into every run, which labels each test carrying the `data` marker with a JUnit
`data` property per data set; the gate reads the skips of those tests from the JUnit report
(`_junit_data_tests`). The data sets a run provides are the launch's pins of the target toolkit's
`ci.yaml` `data_sets` (`toolkit_contract.declared_data_sets(target)`, `_gate_data(target)`; none outside a
launch; module data_sets, user ruling 2026-12-08: no host folder is bound): a run whose packages name a
data set (`toolkit_contract.data_needs(target, root=<the tree under test>)`: its packages' sources and
its declared jobs' test paths, so a declared job naming one gets a store too, main's ruling M2) gets a
throwaway store (main's ruling Q6) whose `TOOLKIT_DATA_SETS` names the sets, and a test takes the toolkit's `seed`
fixture and asks `seed(data="<name>")` for the whole product or `seed(data=, paths=[...])` for some of its
files, reading them by record (`store/DOCS.md` "CI", seeding); the conftest skips a data test whose set
`TOOLKIT_DATA_SETS` lacks, with the reason. A seed the run's store could not serve (botocore's signal: it
refused the read, naming its error code, or did not answer; `store/DOCS.md` "CI") stops the run as
`infrastructure.real_store` (no credit). **One cache per gate run, filled before any test** (main's
ruling M1): `_gate_run_cache()` makes one copy folder for the whole gate run (`run_gate`, `run_tests_job`,
the launch's `check_toolkit_ci_base`), shared by every environment group (`_default_test_runner(cache=)`;
a runner called by hand keeps its own). **Each run fetches only the sets its own files name** (the
re-review's H1): before its pytest starts, outside its timeout, a run with a store keeps in the cache the
pinned products of the data sets named on the tests it selects in the files it executes
(`toolkit_contract.data_needs(paths=, marks=)`: the change's test paths for the change's runs, a declared
job's paths for its run, the package folders for the regression run less the change's files, where a slow
data test is not the fast selection's; at `check_toolkit_ci_base` only the declared jobs'), through
`store.ci.prefetch`, bounded by the gate's test timeout (`gate_test_timeout_s`; one attempt per request,
the runner's stop ending it), so a test's seed is a local copy into its throwaway store and a run whose
files name no set fetches nothing. A prefetch the run's store did not serve (it refused, did not answer
or not within the bound) stops the run before its pytest starts as `infrastructure.real_store`; an `OSError`
of the pipeline's own while it caches (a full disk), at the prefetch, a seed or the validation copy, as
`infrastructure.ci_copy` (`INFRA_CI_COPY`, its own words; review L1's follow-up). **A data
test skipped in the gate fails the change**: `layer_b.data` (the change's own) or `layer_b.regression` (an earlier one), naming the
test, the data set, the reason and the data sets the gate provides.

The checks keep their two historical layers (`layer_a`/`layer_b`):

- **Layer A (generic, domain-blind):** the **no-fabrication scan**, **structural** checks,
  **determinism**, **provenance** — all over the worktree's added/new files under a `*_utils`
  package (enumerated by `collect_targets` via `git status -uall` + per-file `git diff`).
  `collect_targets` tracks **every** changed file under a `*_utils` package, not only `.py`
  (shell reduction scripts and other text artifacts are part of the tool and must be gated
  and staged too, §9.2). Each target is dispatched by type: `.py` → the full AST scan
  (`scan_python_source`) + provenance; other **text** (e.g. `.sh`) → `scan_text_source` (the
  banned-vocabulary scan only — code patterns/placeholder/provenance are Python-AST concepts);
  **binary / undecodable** → a `no_fabrication.binary` hard-fail (data never belongs in the
  toolkit, §9.5) that is fed back to the author through the rework loop, never an exception.
  The **structural** checks (`check_structural`) assert: only `*_utils` paths were touched; a
  `test_*`/`*_test` file is among them; and a `TOOL_MANIFEST` entry for `proposed_tool_name`
  exists in the `skills/__init__.py` of one of the packages the **changeset actually touched**
  (`_touched_packages`, derived from the diff) — **never** at a path built from the brief's
  advisory `target_domain`. A descriptive `target_domain` label there once built a nonexistent
  manifest path and rejected forever with a misleading "no entry" message, un-fixable in-run
  ([A12]); deriving the search from the diff removes that whole failure class, and the rejection
  now lists the manifest keys actually present per touched package so a name mismatch is
  diagnosable in round 1. `fix_existing` (a lib-only edit) still passes — its package is touched,
  so its existing entry is found — while a name colliding with an *untouched* package cannot
  false-pass.
- **Layer B (the tool's own tests):** `pytest` in the worktree (via the injectable
  `test_runner`; the default runs the analyst interpreter twice for determinism). **Layer B
  passes only if pytest exits 0 AND ≥1 test PASSED** (`_layer_b_verdict`): `rc==0` alone also
  holds when every test is SKIPPED (validation data absent / hardcoded / off-host path), which
  would merge a tool that never ran — an all-SKIPPED/empty outcome map fails with a specific
  "not verified (§9.4)" reason, not a silent pass. **Determinism is a per-test-outcome compare,
  not a byte compare:** each run writes a JUnit XML report (`--junitxml`), parsed into a
  `{test_id: PASSED/FAILED/ERROR/SKIPPED}` map; the run is deterministic ⇔ the two maps are equal. This ignores log/timing/stdout volatility (chatty
  science tooling — growing INFO filelists, banners) that the old `_strip_volatile` byte compare
  false-flagged, and catches a test *outcome* that flips run-to-run. Each pytest invocation is
  bounded by `_gate_test_timeout` — `max` of `orchestration.yaml: gate_test_timeout_s` (default
  900; no clamp) and every `tool_config.yaml: gate_test_timeout_s` declared by a package the
  **changeset touched** (derived from the diff, not the brief's advisory `target_domain` — [A12]),
  so one pytest run over an authored chain honours the slowest package's ceiling. **Reproducibility is not gate-
  enforced:** for a science tool the holder plans a `test_repro…` test (`proposed_checks`), the
  coder writes it, and the co-lead reviews it — it runs as a normal Layer-B test, so a result
  that wobbles outside tolerance flips its verdict and the determinism map catches it.

The **no-fabrication scan** (`scan_python_source`, pure over source text) is split into
precision tiers so it stays clean on real toolkit code (full of legitimate hardcoded
numeric arrays — XSPEC param vectors, energy bins):

- **Tier 1 HARD-FAIL** — banned **vocabulary** in comments/docstrings/strings: explicit
  fabrication phrases (`example data`, `fake data`, `in operational mode this would`,
  `placeholder`, `TODO`, … whole-word/phrase matched); dotted **code patterns** listed in
  `hard_fail_code_patterns` (matched against attribute/name AST nodes, one report per
  line); **placeholder function bodies** (`pass`/`...`/`raise NotImplementedError`).
- **Tier 3 FINDING** — recorded on `GateReport.findings` (does **not** flip `passed`); the
  step-4 co-lead judges intent: numeric-literal arrays `return`ed / plotted / framed;
  **bare ambiguous descriptors** (`synthetic`, `synthesized`, `illustrative`, `stub`, `not
  implemented`) that recur in honest §9.5 disclosures — soft-flagged, not blocked (C1);
  and dotted **code patterns** listed in `finding_code_patterns` — that list is
  dual-purpose: an entry naming a built-in literal-array detector switches it on, any
  other entry is matched like the hard tier but recorded as a finding. **Which list a
  pattern sits in decides its severity.** Policy since 2026-07-16: the RNG patterns
  (`np.random`, `default_rng`, `.rvs`, …) live in the finding tier — Monte-Carlo tools
  need randomness inside them, so RNG is co-lead-judged, not auto-rejected. A hard match
  suppresses a duplicate finding on the same line; an emptied YAML section reads as
  "nothing to flag in that category" (never a crash).

All scan lists live in **`config/code_gate.yaml`** (tunable without a code edit). Every added line
is scanned, a package's `tests/` included (the ObsID-token exemption retired with the obs-db, step 0b:
synthetic data lives in a store's `synthetic_buckets`).
`GateReport.passed ⇔ no job fails ∧ the tests job passed` (every check passes and a test of the change
ran: an untested tool is never mergeable). `report_hash` seeds the §9.9 commit message.
Provenance (`provenance.figure_shape`, Layer A, `scan_figure_shape`): every figure dict a tool returns
that the source shows — a `"figures"` value within one function, inline, through a list/comprehension,
a name built with `append`/`extend`/`+=`, or a name bound to a dict — must be one `FigureRef` accepts:
`figures` a list, each entry a dict, exactly the schema's required keys (`path caption mime_type
produced_by created_at sha256`, optional `thumbnail_b64`), literal values the schema validates. The key
set and validators are read from `FigureRef` itself. Test files are exempt (fixtures, not returns).
Limit: a figure assembled in a helper, via `update` or `**`, is unchecked; the runtime still drops it
with a note.
Deterministic coverage in `tests/test_gate.py` (pure scanners + a throwaway git worktree
with an injected Layer-B runner — no live science stack).

### `returns.py` — the gate's dynamic return check (G15)

During the gate's Layer-B pytest run a recorder plugin (`-p ar_returns`, written into the JUnit temp
dir, loaded in both runs) wraps every **new or changed** `TOOL_MANIFEST` tool (new = a key absent from
HEAD's manifest; changed = its manifest entry differs from HEAD's, or its function body holds an added
line; legacy tools are not judged). Per call it records the REPL payload, the call's arguments as run
(signature defaults filled, output arguments left out, JSON-safe: `_json_safe`), stats for every argument-named path and every declared figure
and product, files written during the call (a Python `open` audit hook) and copies of them. The gate process judges each record
with the runtime's own functions, as Layer-B checks:
- `layer_b.returns.transmit` — `persistent.repl_payload` + `json.dumps`;
- `.figure` — `runner.parse_tool_figures` + the file exists;
- `.receipted` — every declared product survives `capture.parse_products` and its file exists (a
  file the call writes and does not declare is its scratch, never judged: user ruling 2026-11-04);
- `.table` — every declared `.csv`/`.tsv` parses with `render.parse_delimited`;
- `.number` — every number in non-protocol keys appears in the result text or a declared product
  (`bindings.ungrounded_numbers`);
- `.placed` (opt-in, B3) — every declared product and figure lies inside one of the call's output
  arguments (each `output` argument's folder, a file's or prefix's own folder; a legacy figure name
  counts as a file): the recorder runs the runtime's own decision, `capture.admit_artifacts` (with
  `_product_problem`, assembled from source), in the test process, so placement, links,
  de-duplication and the cap are judged by the code that mints (E1g); a file inside an output that
  the call returns under another key is declared. The recorder takes each placed argument's value,
  defaults applied, from `manifest_placed` (the manifest literal);
- `.store` (step 0b, S7) — a store's products, judged from the store's own records. When the tree
  under test declares a store tool (a manifest `writes`, or a `record` argument; `store.ci.store_tools`)
  and the configuration declares a store, each pytest run gets a fresh throwaway store mirroring it
  (`store.ci.throwaway`: name, buckets, synthetic buckets). The recorder opens the runtime's bracket
  (`StoreRecords.bracket`, the run's producer key) before each watched call and closes it after,
  over a unix socket (`AR_STORE_CALLS`); the runtime then reads what the call wrote, its metadata
  and recipe files. Each version written must lie in a store the manifest names in `writes`
  (`StoreObject.declared`), create its key (no `overwrote`, no delete marker, no removed version),
  carry the helper's five `x-amz-meta-*` entries (`reconcile.META_*`, `sha256` the bytes' own), and,
  for a call that returned and did not fail, every recipe hash it wrote under (per bucket) ends with
  exactly one `recipe.json` that `reconcile.RecipeFile` reads, whose `recipe_hash` is the objects'
  and the catalog's hash of its recipe (`catalog.recipe_hash`), listing every other object of the
  hash (key, version, sha256, size) and nothing the call did not store, and naming the tool by its
  manifest key; and (ruling A) each product the call stored is claimed and committed in the catalog
  by the call's own producer login, and (main's ruling 1, per call) the union of its products' recipe
  inputs names every version the call read from outside itself (the version itself, or the product it
  belongs to; the call's own products, read back or chained, are no outside reads). A toolkit tool
  calls library code, never another manifest tool: every product names the tool the agent called
  (the recipe-tool check enforces it). After each run the store is swept (ruling E): a
  version no bracketed call wrote, and the pipeline did not seed or copy in, fails the run ("written
  outside a call"); every call of every store tool is bracketed, watched or not. A bracket that could not open, a call in a run with a store that the recorder did not
  bracket, records the store marks `unverified`, or a write it could not read back fail too.
  `layer_b.validation_data` (tests job): the brief's validation records, copied from the real store into
  each run's store (`store.ci`), must exist there; checked before any test runs.
  **Faults outside the change** (ruling B): `infrastructure.store_start` (the run's throwaway store did
  not start, or could not be swept), `infrastructure.store_unanswered` (`INFRA_STORE_UNANSWERED`: it did
  not answer a watched call's opening read, a `CIStore.calls` entry marked `unreachable`; checked after
  pytest, before the sweep, row G1), `infrastructure.real_store` (the real store did not answer the
  validation precheck, or did not serve a pinned data set) and `infrastructure.ci_copy` (`INFRA_CI_COPY`:
  the pipeline could not keep its own copy, a full disk while caching) fail the tests job and set
  `GateReport.infrastructure` — only when every failing check is one. Both `infrastructure.real_store`
  and `infrastructure.ci_copy` are `recurring` (`_INFRA_RECURRING`; main's ruling 2026-12-15), the rest
  `passing`: a `passing` failure is run again on the same tree within the holder's call by the gate stage
  (`AuthoringSession.gate_stage`, `tool_author_stage_retries`), its retries spent counting the submission; a
  `recurring` one counts at once (likely to recur until a human acts, so the link's caps bound the
  submissions; `react._gate_infrastructure_failure` words either); neither is judged against the change. A run
  that cannot be judged (its store, or the brief's data) ends Layer B with that one check. A run gets a store only when its packages include
  one declaring a store tool (ruling C) or one whose tests name a data set (main's ruling Q6), or it is a
  declared `ci.yaml` job's whose tests take the toolkit's `store` or `seed` fixture
  (`toolkit_contract.store_needs`, read statically; R8-8, main's ruling 2026-12-15), so storelib's store
  tests run in their declared job. **A declared job's runs are not swept** (main's ruling A): they are the
  toolkit's own frozen checks, and storelib's tests write through `produce` by design; the change's own
  tests and the regression runs keep the sweep (ruling E). Residual: a changed tool that leaks a write
  outside its call only during a declared job's run is not caught there. The test
  run reaches the store as the toolkit's tools do (`AWS_*`, `PG*`, `TOOLKIT_STORE`; `store/DOCS.md`
  "CI"), and a test asks for a pinned data set, or stages synthetic bytes, through `TOOLKIT_STORE_SEED`;
  no data folder is bound into the jail. Limits: only what the watched calls write is judged (a test's own
  fixture writes and an unwatched tool's are not); a write by a process that outlives its call lands
  in the next call's bracket; one call at a time (a watched call made while another is bracketed
  waits for it);
- `.unclassified` (E1h, user rule 2026-11-04) — every file a call writes (Python writes seen by the
  audit hook, plus a before/after walk of each output folder) that exists after the call is in
  exactly one class, else the tool is rejected: **output** — inside an output folder, and declared
  (an undeclared one fails `.placed`); **scratch**
  — anything under a `__pycache__` (bytecode, JIT caches), the jail home's caches (`~/.cache`,
  `~/.astropy`, `~/.xspec`, `~/.matplotlib`, `~/.config/{matplotlib,astropy}`,
  each declared private variable's first part (`AR_PRIVATE_FOLDERS`; a tool's home default for an
  undeclared variable is no root, so a write there is unclassified and shows the declaration missing), `$MPLCONFIGDIR`, `$XDG_CACHE_HOME`, `$PYTHONPYCACHEPREFIX`),
  `/dev/shm`, and the temp area (`tempfile.gettempdir()`) outside pytest's `--basetemp` (the
  tests' `tmp_path`) and outside the tree under test (pytest's cwd). The scratch roots are read
  once from the gate's environment at configure time, and any that would hold `tmp_path`, the tree
  or the home is dropped, so a test or tool setting a variable widens nothing. Anything else — in
  `tmp_path` outside an output folder, in the toolkit tree, in the home outside
  its caches, at a `path` argument's value (named apart and told to become an `output`) — fails. A
  link the call makes is staging and is not judged; a file changed through a link in a walked
  folder is judged at the target (a target in a folder walked before the call when its stat changed, any other when its mtime is at or after the call's start). Each output folder and the running test's `tmp_path` are walked before and
  after the call (cap 5000 files; past it only Python writes are judged there, noted as
  `finding.returns_unwalked`), so a subprocess's, a thread's or a rename's file there is seen; a
  file the call also returns undeclared is named once. A raised call is judged too. Limit: a
  subprocess or C-code write outside the walked folders is not seen;
- `.roles` (value boxes row 8) — each watched tool's successful calls against the roles its
  manifest's `returns` declares (`watch_entries`' roles: `provenance.inputs.flat_returns`; a listing,
  `"navigation"`, is not judged): every returned leaf (protocol keys aside; an empty list or object is
  a leaf, covered with a null when a deeper pattern begins there) lies under a declared pattern
  (`_role_at`: the deepest covering pattern wins, a literal beating `*` at the first segment where
  equal-depth ones differ); a leaf declared `measured` that equals one place of an argument (not a
  `data` one, whose many values a count or a maximum meets by coincidence; `_comparable`: numbers by
  value with their sign, text whole once trimmed, never a flag or null) at the same place in every
  call, and takes two values or more across the calls, fails ("declare it an echo of <argument>");
  one that never varies is `finding.returns_roles` for the co-lead; a leaf declared `constant` with
  two values or more fails; a leaf declared `measured`, identical across calls whose `data`, `record`
  or `path` arguments differ, is `finding.returns_roles` (a constant, perhaps). Each message names a
  column once (list indices as `*`) with the number of places. The static half,
  `structural.return_roles`, is the gate's (below);
- `.recorder` — the plugin never loaded, or a watched tool failed to import.

A watched tool no test calls is `finding.returns_unobserved` (for the co-lead), not a failure.
Undeclared writes are not judged at all (the housekeeping list that exempted caches, locks and
catalog backups went with the rule that judged them, 2026-11-04). The
recorder is assembled from runtime source via `inspect.getsource` (`repl_payload`,
`normalize_tool_raw`, `_named_paths`, `call_started_ns`), so gate and runtime cannot drift. Limits:
only what the tests call; C-level writes (cfitsio/XSPEC) are invisible; it shares a process with the
coder's tests. Public: `recorder_source`, `install`, `judge(out_dir, tools, store_calls=None)`
(`store_calls`: the run's `CIStore.calls`, joined to each record by its call id), `judge_record(rec,
out_dir, calls=None)`, `watched_tools` (`{key: (module, fn, placed, paths, roles, kinds)}`, built by
`watch_entries(source, keys)`), `manifest_entries`, `manifest_placed(source) -> {key: {argument:
shape}}`, `manifest_paths(source)`, `manifest_roles(source) -> {key: (roles, kinds)}` (the flat
`returns`, `{}` when none or malformed; each argument's kind).

### `review.make_review_hook` (Phase 2 step 4 — provider-decorrelated co-lead review)

```python
def make_review_hook(colead=None, *, author_provider: str, web_source=None,
                     monitor=None, allow_correlated: bool = False, target=None) -> ReviewHook
def select_decorrelated_member(group, author_provider: str) -> ModelHandle
def build_diff_bundle(worktree: Path, target=None) -> str
def bind_review(worktree: Path, base: str | None, target=None) -> ReviewBinding  # (manifest, patch_id)
```

**The verdict's binding** (row K2, CrossAudit's I7): `AuthoringSession.run_review_step` binds each
verdict to `bind_review`'s `ReviewBinding`: the changeset manifest (`gate.changeset_manifest`; a real
repository that cannot be read binds `UNREADABLE_AT_REVIEW`, which no commit matches; `None` for a
tree that is no repository) and the change's patch id against its base (`merge_queue.patch_id`), read before the co-lead sees the tree and bound
only once its verdict is in (a review that raises binds nothing). The commit holds exactly the
manifest; a landing onto a moved base keeps the verdict only for the same
patch id. Each review records its member on `run_review.reviewer` (`<provider>/<model>`), read into
the landed commit's `AR-Colead` trailer.

The **second, independent** check on a merge candidate (§9.3 step 4): the gate is the door,
the co-lead review is the pre-filter the door also requires (`committed ⇔ gate-pass ∧
review-pass`). `make_review_hook` returns the default `run_review` hook (signature
`(worktree, tool_spec, gate, *, prior_review=None, lead_rebuttal=None, dependencies=()) ->
ToolReviewVerdict`; `dependencies` is passed only for a link that builds on earlier links, each with
its state, `spec1: not committed`, shown to the co-lead as a fact, user ruling 6, 2026-11-23):

- **Decorrelation** (`select_decorrelated_member`): routes to an `analyst_colead` member whose
  `provider != author_provider` (the author is the Claude SDK, so the reviewer is GPT). Raises
  `ValueError` when no eligible member exists — a co-lead sharing the author's provider is a
  broken trust boundary and fails loudly. An injected `colead` is asserted decorrelated too.
- **`allow_correlated`** is the one way past that boundary and it is opt-in, off by default, and
  set by no production caller. It exists to *measure* what decorrelation is worth: the sweep runs
  the same brief with a same-provider reviewer and compares. With it set, a `None` colead takes the
  role's first member instead of a decorrelated one, and an injected same-provider colead is
  permitted. Every review under it records a **`review.correlated`** event (level 3, actor
  `analyst_colead`, naming the author provider and the reviewer model) rather than passing silently,
  because a verdict reached that way does not carry the guarantee the same verdict carries in
  production. The launch preflight still asserts the configured roles are decorrelated, so enabling
  it cannot change how a research run behaves.
- **`monitor` is forwarded by `build_authoring_session`**, so the co-lead built from config
  records its ReAct actions (tool calls, `web_search`, reasoning steps) onto the run ledger.
  Until 2026-07-29 that kwarg was dropped at the call site: the co-lead got `monitor=None` and
  only the `AuthoringSession`'s own `review.result` verdict was visible, making the single
  provider-decorrelated check in `commit ⇔ gate ∧ review` the one actor whose work left no
  trace. Regression-locked by
  `test_merge_flow.py::test_build_authoring_session_forwards_monitor_to_the_review_hook`.
- **Diff bundle** (`build_diff_bundle`): reuses `gate.collect_targets` for the file set — new
  files in full, modified files as unified `git diff` (per-file capped, `_DIFF_FILE_CAP`).
- **The call** (row C1: now a keyed review turn of the co-lead unit, `units.colead.LinkReviews`, its shell
  over the submitted tree, no network; the text below is the review as it stood before):
  `AnalystColeadAgent.review_tool(tool_spec, diff=…, gate=…, tools=…)`, with a
  `ReadOnlyToolProvider` scoped to the **worktree** (`include_text_search=False`) +
  `web_search` (a default `WebSource()` when `web_source` is `None`), so the co-lead
  investigates surrounding code/conventions, then files its verdict as its report through its own
  `turn_end` (RC3; `agents/DOCS.md`, `verdict_problems`). An unfiled review raises
  `roles.VerdictUnfiled`, which `submit_for_review`/`respond_to_review` answer as a co-lead
  failure (`review_failure` classifies it; a passing one is retried with a fresh review turn by
  `AuthoringSession.review_stage`; what reaches the holder, `react._colead_failure`, counts), never a commit.

**`review_failure(exc) -> ReviewFailure | None`** (module stage_retry, row SR1): a co-lead review's failure
classified, `ReviewFailure(what, passing, unfiled, cause)` (a NamedTuple): `what` how it failed as the holder
reads it after "The co-lead review ", `passing` whether a retry may pass (a `VerdictUnfiled` whose stop is
`transient` or `infrastructure`; a `ModelCallFailed` whose cause `models.retry.is_transient_provider_error` and is
no `AttemptTimeout`), `unfiled` (a `VerdictUnfiled`), `cause` (`<type>: <message>`, 300 characters). `None` for
anything but a `ModelCallFailed` and for an account-wide one (raised as it is).

Heavy agent/source imports are deferred into the functions (mirroring `merge_flow`), so
importing the sandbox package never pulls the agent stack. Deterministic coverage in
`tests/test_review.py` (decorrelation routing, the diff bundle over a throwaway git repo, and
the hook mapping a fake-model verdict — no live LLM).

### Stage retries — `AuthoringSession.gate_stage` / `review_stage` (module stage_retry)

User ruling 2026-12-17: "each stage's failure should retry within the stage". A submission is a chain of stages;
each retries its own infrastructure failure, keeping everything upstream, and the holder's call is counted once:

```
holder ─ submit_for_review ─► [gate] ─pass─► [review] ─approve─► [commit/landing] ─► COMMITTED
  gate infrastructure "passing"  ─► gate_stage runs the CI pipeline again on the same tree
  co-lead fails, passing cause   ─► review_stage: a fresh keyed review turn, same tree, same gate report
                                    (and the same rebuttal and prior verdict on respond_to_review)
  retries spent                  ─► one failure to the holder naming the stage, its cause, its attempts; counted
  a cause likely to recur        ─► no retry; counted
```

- `gate_stage()` — `run_gate_step` retried while the report's `infrastructure` is `"passing"`; returns the last
  report (passed, failing, `"recurring"`, or `"passing"` with the retries spent).
- `review_stage(gate, *, lead_rebuttal=None)` — `run_review_step` retried while `review_failure(exc).passing`;
  re-raises the last failure when spent and anything else at once (an account-wide failure, an unreadable tree, a
  fault of ours). A session the run's stop halted starts no further review attempt (it holds at the stop and its
  call ends as the stop's cancel ends it).
- Both run under tenacity's `AsyncRetrying` (`_stage`: `stop_after_attempt(retries + 1)`,
  `wait_exponential(multiplier=wait_s)`, `retry_if_result` / `retry_if_exception`, `reraise`,
  `retry_error_callback`), the setting `tool_author_stage_retries: {retries, wait_s}` read at the call
  (`merge_flow.stage_retries()`, defaults 2 and 10). The wait between attempts is tenacity's own sleep: every path
  that halts a session also cancels the holder's task (the run's `/stop` after its stop steps, a parent's stop the
  subtree's tasks), so that cancel ends a wait under way and a stop never sits a wait out; a `CancelledError` passes
  untouched. Before each wait one ledger line `pipeline.stage.retry` (`STAGE_RETRY_EVENT`, level 4) records
  `{toolkit, link, stage: "gate"|"review", attempt, cause, wait_s}`; `cause` is the gate's failing
  `infrastructure.*` details (`merge_flow.infrastructure_cause`) or the review failure's `what`.
- Residual: the commit stage does not retry: it needs an idempotent landing (detect a commit already on the branch) and a transient class for git errors first.
- Residual: a landing at a moved base retries its re-review whatever the chain, so `drive_authoring` (author_bench) would retry there too; unreached, since each bench trial lands alone on its own branch and its base never moves.
- Residual: each gate attempt checkpoints the tree (`authoring.snapshot.saved`), so a retried gate writes one snapshot per attempt of the same tree; restore takes the latest, so no state is wrong.

### The coding pipeline as built (the Phase 2 spec, moved here from `CLAUDE_p2.md` §9)

CLAUDE.md's header names `CLAUDE_p2.md` §9 the authoritative description of the coding pipeline as
built until Phase 3 moves it here; row K9 moves it. What follows is that section brought to the code
as it stands (2026-11-28); where Phase 3 changed a part, the current form is written and the change
named. Kind B in CLAUDE.md §9.7 and design K govern what changes next.

**The trust thesis and its limit (P2 §9.1).** Tools are not trusted; they are made **verifiable**:
real data in, real product out, reproducible by a human, checked against properties that must hold,
carrying a provenance chain. Tool-level trust is necessary but not sufficient: a correct tool can be
called with wrong arguments, on the wrong data, in an invalid order, or have its output misread. So
the pipeline verifies the *tool*, and the receipts carry provenance through the *composition*
(CLAUDE.md §7).

**The uniform package (P2 §9.2; now the toolkit contract, CLAUDE.md §9.5).** Every capability lives in
a declared toolkit as a uniform package, the contract's `template_package` the shape every new one
mirrors: `lib/` the human half (importable, runnable domain code whose high-level entry points hide
the failure-prone decisions inside tested code, so neither a person nor a model can get them wrong:
pushing error-prone choices out of per-call arguments and into the toolkit *is* the correctness
strategy), `skills/__init__.py` the AI half (`TOOL_MANIFEST`, a pure-data dict read without the
science stack, each entry pointing at a `lib/` function, with argument kinds and return roles),
science-stack code imported only inside the unit's REPL, tests beside the package. A tool is mergeable
by a human only when the human, importing `lib/`, reproduces the AI half's result on the same named
input (the human's merge scope, below). Librarians use tools and never author them; whoever holds the
grant authors (CLAUDE.md §9.7).

**Actors and the flow (P2 §9.3).**
1. A unit that lacks a capability and holds no pipeline files a `tool_request` brief to its parent
   (in the default topology an executing analyst to the coordinating analyst). A brief, never a frozen contract: the science context, the expected behaviour
   (signature, arguments, returns, as typed blocks), real validation records in the store, a
   disposition (`extend_existing` or `new_package`, the holder's call, never the coder's: the
   architectural choice stays with the unit reading the full `lib/` source), and proposed checks,
   advisory and revisable; the committed tests are authoritative.
2. The holder (any unit whose grant lists the toolkit; the default topology's coordinating analyst)
   runs one loop per turn whose **report is its decision**. Filing
   `author_chain` (one `ToolSpec` brief per link, `spec<n>`) opens the first coding session and the
   turn goes on; a finished link (committed, or its submissions spent) advances the chain on a tool
   result, so a dead link is a sentence in the conversation, never the end of the turn. The declared
   tool set never shrinks mid-conversation; the caps stay in Python (`tool_author_cap`,
   `tool_author_submit_cap`, `tool_author_debate_cap`), so the loop chooses *what* and the harness
   *how many times*. The holder stays beside the coder on the channel (`message(to="coder")`, queued
   for its next turn unless delivered mid-turn; `wait_for_reply` wakes on the coder's turn end or any
   text reaching the holder). Between links a **committed** link's coding transcript is cut at its own
   boundary (the brief and the submit call with the real commit SHA kept); a rejected or spent link
   stays, since the next brief is written against it. `turn_end` is refused while a session is open.
3. The **author** is a coding pipeline (`coder/`, the contract above): the `coder` member's harness,
   seeded with `prompts/coder.md`, the brief and a structure context from runtime-safe sources only
   (toolkit source, `prompts/coder.md`, configuration; never a `DOCS.md` or `CLAUDE.md`). It edits the
   toolkit on its authoring branch (direct-branch mode: the root checkout; a worktree per link after
   design K row K2), reading the full `lib/`, building on existing code or scaffolding a package as
   the disposition says, and runs our CI on its tree (`run_ci`, at no cost to its submissions).
4. The **CI pipeline** (formerly the gate; `gate.run_gate`, below) judges the submission. It, not a
   model's opinion, is the arbiter.
5. The **co-lead**, a model whose vendor differs from the author's (`check_author_reviewer_
   decorrelation`; the rule reads the author's actual vendor), reviews the brief, the diff bundle and
   the CI report, never the coder's transcript: does the code match the brief, are the tests the right
   ones and strict enough, is there a subtle bug, does anything fabricate. It files its verdict
   through its own `turn_end` (row RC3); an approval needs `checks_adequate: true`.
6. On CI pass and review pass, `approve_edit` lands **one commit per tool** on the authoring branch
   and the runtime mints the `commit` receipt. A human merges to master, out of band.

**The CI pipeline (P2 §9.4).** No known answer exists at the frontier, so the pipeline verifies
without ground truth. Its required jobs are ours (`schemas.merge.GATE_JOBS`, in order): `change_scope`
(only package files and environment definitions; the change stays as judged while the tests run),
`environments`, `no_fabrication` (the banned vocabulary and data-fabricating code, scanned here and
judged again by the co-lead), `structural` (a manifest entry, a test, the toolkits kept apart),
`minting` (argument kinds, return roles, products and figure shape, the dynamic return check G15),
`tests` (the change's own tests **twice**, their per-test outcome maps equal: a skip or xfail fails, a
data test skipped in CI fails) and `regression` (the toolkit's earlier fast tests and its root-level
checks). The tests are the tool's own (**Layer B**), authored with it and committed beside it; there
is no central per-tool framework and no universal invariant list: the author picks from an open menu
(known input → known output; differential against trusted code; metamorphic invariants; injection
and recovery; cross-computation agreement; declared sanity bounds) and may invent check families
nobody listed. The co-lead's most leveraged job is judging whether those checks are the right ones
and strict enough, an easier call than judging a novel result. Replicability within tolerance is a
science tool's own test; rigorous replicability and golden regression stay the human's at merge.
Tests ship with the tool; an untested tool is not mergeable.

**No fabrication, ever (P2 §9.5).** No data-fabricating code in a toolkit, for any purpose: any
synthesis-writing code in a diff is an automatic reject. Synthetic data is **data, not code**:
generated with existing tools, written to the store by a toolkit tool, its products carrying the
`synthetic` flag, which every descendant receipt inherits, so a result computed on it describes and
never grounds (CLAUDE.md §7). Validating a tool on synthetic data is allowed; presenting synthetic
output as a finding is caught by construction.

**Honest failure (P2 §9.6).** No result is owed. A unit classifies a failure before reacting (its own
bug: correct and retry within the caps; environment, data or a human fault: say so, raise to the
human, never fabricate). Every report's `status` defaults to `failed`, and a filed failure carries no
quality penalty. A chain that commits nothing is an honest outcome of the holder's turn; its report,
like every result, reaches its parent and so up to the root, the reviewer, which decides between
reporting to the human and re-briefing its children. A report to the human is always published.

**Raise to the human (P2 §9.7, E12).** Clarification only, never a merge gate: every unit and
the coder hold `message(to, text)`; it never blocks, and the human's answer arrives later in the
sender's inbox as a nudge, minting no receipt. The coder's `message` reaches its holder (`to="lead"`)
or the human (`to="human"`); a run without a handler answers the coder what to do instead of
hanging.

**Human channels (P2 §9.8).** `run_research` never calls `input()`: the contract is handler injection
(`human_handler`), connectors behind it (CLI stdin; Telegram is the channel, 2026-09-25; Slack kept,
WhatsApp deprecated). No handler and headless raises `HumanInputRequired`. Durable suspend at
`interrupt()` is deferred (CLAUDE.md §12).

**Git discipline: the runtime is master-blind (P2 §9.9).**
- `approve_edit` is where the runtime's git lives: it asserts the CI and the review passed, then makes
  one commit on the authoring branch, staging explicit paths (the judged manifest, which must equal
  the one the co-lead reviewed, as must the brief's version; never `git add -A`). No model issues
  git. **Commit ⇔ CI pass ∧ co-lead pass**; a reject is no commit and feedback to the coder.
- The coder never issues git, and the kernel enforces it on every pipeline: `jail.coder_policy` binds
  `.git` read-only inside every writable root, so a write fails however it is spelled while `status`,
  `diff`, `log` and `show` work. The runtime's own git runs outside the jail.
- At the CI pipeline's entry the runtime compares HEAD with the attempt's base ref; a coder commit that
  slipped through is undone with `git reset --mixed <base_ref>`, keeping the work in the tree, and
  recorded (`coder.committed`), so the only real commit stays `approve_edit`'s.
- A terminal attempt resets whatever the tree still holds unbanked back to the attempt's **base ref**
  (recorded per attempt, advanced by each `approve_edit`), after saving the discarded diff as a
  `tool_author_failed_*.patch` under the run's `authoring/`. The guard is a tree query
  (`pending_changes()`), never a "did this session commit?" latch (a session that committed one tool
  and kept working on a rejected second left the rejected tool callable, 2026-09-08). Launch asserts a
  clean branch.
- The runtime has no concept of master: it never merges, never asks to merge, holds no reference to
  the trusted branch. A human reviews the branch and merges out of band; that review is where
  replicability and golden regression are performed. One tool, one commit, one clean revert.
- The runtime never writes to `auto_research` (CLAUDE.md §2).

## Dependencies

- External: stdlib (`asyncio`, `subprocess`, `ast`, `sys`, `json`);
  `mcp` (FastMCP server + ClientSession for `builtin_server.py` and `mcp_client.py`).
- Internal: `auto_research.schemas` (`ToolCallRequest`, `ToolResult`, `FigureRef`;
  `ToolSpec`, `GateReport`, `ToolReviewVerdict`, `MergeFlowResult` for `merge_flow`);
  `auto_research.agents.prompts.load_prompt` (the `coder` prompt); `claude_agent_sdk`
  (the author harness); for `review.py` (deferred imports): `auto_research.agents`
  (`AnalystColeadAgent`, `ReadOnlyToolProvider`), `auto_research.models.resolve`,
  `auto_research.sources.WebSource`, and `gate.collect_targets`.
- Depended on by: `auto_research.agents.react` / `auto_research.agents.roles`
  (`SandboxToolProvider` and `AnalystAgent.run_brief()`); `auto_research.units.wiring`
  (each executing unit's REPL and shell, `wire_unit`); `auto_research.graph.runtime` (sandbox lifecycle).

## Dictionary-level reference

- `ToolSpec` — TypedDict with `module`, `fn`, `description`, `args_schema`.
- `ToolkitRegistry(toolkits, *, disabled_tools=None)` — registry over `toolkits` (a `ToolkitContract`,
  a sequence of them, or a checkout `Path` read as the first declared toolkit). `.contracts()`,
  `.root_of(name)` (the serving toolkit's checkout; for an MCP tool, the first toolkit's).
  - `.load()` — read `TOOL_MANIFEST` from each known package, statically. Idempotent.
- `manifest_literal(source)` → `dict | None` — the one top-level `TOOL_MANIFEST` dict literal of a
  `skills/__init__.py` evaluated as data (no code runs); `None` when anything else binds, assigns,
  imports or touches `TOOL_MANIFEST` there (`manifest_rebinding`, the gate's
  `structural.manifest_literal` rule, one function shared). The registry and the gate read it.
  - `.is_known(name)` → `bool` — True if name is in any loaded manifest.
  - `.list_tools()` → `list[str]` — names of all registered tools.
  - `.describe_tool(name)` → `str` — `"<name>: <description>"` for prompts.
  - `.spec(name)` → `ToolSpec` — raises `KeyError` if unknown.
  - `.tool_catalogue()` → `str` — multi-line text listing of all tools.
  - `.tool_definitions()` → `list[dict]` — provider-neutral function definitions
    (`{name, description, input_schema}`) for native function calling. Every toolkit tool's
    description ends with `REF_NOTE` (how a value arrives: a reference to one's own result, or a
    typed parameter with its reason), and its schema is `provider_schema(args_schema)`.
  - `.manifest_errors` → `list[str]` — why loaded tool entries cannot be validated (`provenance.inputs.spec_problems`).
  - `.writes(name)` → `list[str]` — the stores the tool creates products in (`[]` for none).
  - `.algorithm_version(name)` → `str | None` — the tool's declared algorithm version.
  - `.returns(name)` → `dict | str | None` — the tool's manifest `returns` as written (roles by
    pointer pattern, `$stdout`, `$products`; or `"navigation"`); `None` when it declares none. Its shape
    is checked by `provenance.inputs.returns_problems` inside `spec_problems`, so a malformed one is in
    `manifest_errors` and refused at launch.
- `provider_schema(schema)` → `dict`; `REF_NOTE`, `_KIND_NOTES`,
  `_OUTPUT_NOTES` (by output shape), `_RECORD_NOTE`.
- `gate.check_structural` check (d) `structural.argument_kinds` — every tool in a touched package
  declares its kinds (`registry.manifest_literal`: the `TOOL_MANIFEST` literal read as data, no code run;
  a manifest that is not a pure literal fails). Accepted limit: a manifest changed after its
  literal (`TOOL_MANIFEST[...] = …`, `.update`) passes the gate; the registry's `manifest_errors`
  and the call-time refusal still stop the tool, so it commits a tool that never runs.
- `gate._return_roles(worktree, targets, packages)` → `CheckResult` `structural.return_roles` (minting
  job; value boxes row 8): every new or changed tool (`returns.watched_tools`) declares `returns`, with
  `$stdout` and, when it has an output argument, `$products`; `"navigation"` for a listing. The form
  of every tool's `returns` stays `structural.argument_kinds`' (`spec_problems`). A legacy tool the
  change leaves alone is not asked (launch requires roles from row 10).
  - `.kind_for_function(name)` → `str` — map a sanitized tool-call name back to
    the canonical dotted `kind`.
- `PersistentSandbox(toolkit_root, workdir, *, environment, environments=None, label="repl", default_timeout_s=300, mcp_client=None, store_env=None, reach=None, tmp=None)` —
  `reach`/`tmp`: the unit's reach and private `/tmp` (see `PersistentSandbox` above; step 3, L1c).
  Step 5: the REPL's jail takes the reach's `network`; `environments` (what `list_env`, `use_env` and a
  routed toolkit call choose from) is the catalogue filtered to the reach's environments
  (`Reach.allows_environment`; `"all"` leaves it as given; the REPL's own environment stays its own).
  `store_env`: the unit's store keys (`store.keys.Credentials.env`, S4), written at each start as a
  mode-0600 file in the REPL's own home (`runner.write_store_env`; its path in
  `AR_STORE_ENV`, kept through the launcher's clean start), which the REPL script reads into its
  environment and removes before the boot file runs; handed to its pool REPLs too. Never a command line.
 
  long-lived REPL subprocess per executing unit, in `environment` (an `envs.Environment`, required;
  the run path passes the toolkit's default one). The environment's `boot` file is exec'd once at
  REPL boot for domain **session** setup, passed via `AR_BOOT_PY`, with fd 1 on stderr while it
  runs; a failure is swallowed by the REPL, so a boot file reports its own on stderr. A pipeline
  environment's boot file is the toolkit's `envs/<id>/boot.py` (copied under the agent conda dir and
  bound read-only), so `ar-xspec` calls get the XSPEC session and relxill; the default environment
  has none. A call with
  `environment=` another environment runs in a pool REPL of its own (`label`).
  - `.start()` — spawn and wait for the ready line (a process that ends or stays silent past the call timeout is
    killed and raises `RuntimeError`); idempotent.
  - `.start_for_unit()` — its unit's start (above): `ReplStartFailed` for a REPL that never ran and
    could not start, kept in `start_failure` and raised again; a REPL that ran and died starts again.
    `call_tool(toolkit=)` calls it for that toolkit's REPL only when the call runs in its default
    environment (a call routed elsewhere runs in that toolkit's pool alone). It catches a start that
    raises (no activation, a commit that does not read, a view export); a REPL launched that dies while
    booting is the call's error, as before (review O1-fix F1, awaiting a ruling).
  - `.holds_session` → `bool` — this REPL or a REPL of its pool is running (a commit move clears them).
  - `.restart()` — kill the current subprocess, if any, and spawn a fresh REPL.
  - `.call_tool(module, fn, args, *, timeout_s)` → `dict` — one tool call.
  - `.shutdown()` — graceful stop.
  - `.is_alive` → `bool` — True while the current subprocess is running.
- `opener.Opener(policy, *, label="opener")` — a unit's opener (`opener.py` above); `policy` must be an
  opener policy (no writable root, no network, no home, `/tmp` read-only), else `ValueError`.
  `Opener.for_unit(*, read, write=(), tmp, label)` builds one over a reach (both bound read-only);
  `tmp=None`: an empty `/tmp` of its own (`owns_tmp`), made at its start and removed at `close`.
  `.roots` (each bound root resolved, and `/tmp`); `.start()`, `.close()` (kills a call in flight
  rather than waiting), `.is_alive`.
  - `.open(path)` → `Opened(file, path)` — a binary file object over the passed descriptor (close it,
    or `with opened as handle`), `path` as the unit's view spells it.
  - `.stat(path)` → `Stat(path, kind, link, size, mtime_ns)` — `kind` `file | dir | other`; `link`:
    the path named is itself a symlink.
  - `.list(path)` → `list[str]` — names, sorted. `.listing(path)` → `bytes` — `_listing`'s rows.
  - Each raises `OSError` with its errno (`FileNotFoundError` outside the reach, `IsADirectoryError`,
    `NotADirectoryError`, `EINVAL` "a path must be absolute" / "not a regular file"), `TimeoutError`
    past `OPENER_TIMEOUT_S`.
- `opener.check_opener_available()` — launch check `opener_available`: an opener starts in a jail
  here, opens a file whose descriptor is read back here, and lists a folder; raises `RuntimeError`
  with the reason. `OPENER_PYTHON`
  (`/usr/bin/python3`), `OPENER_TIMEOUT_S` (60), `MAX_LISTED_FILES` (20,000).
- `create_run_workspace(run_id, agent_keys)` → `dict[str, Path]` — create workspace folders.
- `run_dir(run_id)` → `Path` — path to run's root dir.
- `runner.builtin_function_source(name) -> str` — one function's source from `builtin_server.py`, read with `ast` without importing the server (G4).
- `normalize_tool_raw(raw)`, `PROTOCOL_KEYS` (with `products`, 2026-11-04), `tool_text(raw) -> (text, exit_code)` (runner.py) — the
  result-text rule shared by runtime and gate (moved from agents/react.py).
- `repl_payload(result)` (persistent.py) — defined once and spliced into the REPL; a return
  `json.dumps` cannot serialise fails that one call with exit 1 and a stderr naming the fix.
- `_default_test_runner(..., returns_tools=)`, `_head_file` (gate.py) — `run_gate` binds
  `returns.watched_tools(...)` and extends its findings from the runner.
- `parse_tool_figures(raw) -> (figures, drop_notes)` — the one reading of the figure contract: validates
  each entry into a `FigureRef`, drops a bad one with a reason, ignores a non-list with a note. Used by
  `SandboxToolProvider` (react.py).
- `_source_ini_env(ini_sh)` → `dict` — sources a bash init script in a clean environment
  (`_INI_BASE_VARS` + a system `PATH`, cwd `/`; bash's `PWD`/`OLDPWD`/`SHLVL`/`_` dropped from the
  result), caches result. Raises `RuntimeError` on any failure (non-zero exit, empty env, or subprocess exception) — no fallback to `os.environ`.
- `runner.run_in_environment(environment, command, *, toolkit_root, label, timeout=300, toolkit_on_path=True, store_env=None, readonly=())`
  → `CompletedProcess` — one shell command in an environment as a unit's REPL starts: the shared
  launcher, inside the probe policy (`jail.unit_policy(kind="shell")` reading every root of
  `jail.configured_roots`, the software, the toolkit and the runs folder, so a producer job can read a
  unit's output; writing nothing but the label's own home and `/tmp`; step 3, L1c dropped the
  writable runs root; the environment's prefix, activation and boot file read-only). `store_env` (the calling unit's store keys, S4) is exported to
  `command` after the activation from a mode-0600 file in the jail's private `/tmp`, removed by the
  command and again here. `readonly`: further folders bound read-only (the human's producer job,
  `python -m auto_research.store produce`, reads its sources there).
- `runner.write_store_env(store_env, private_dir, *, shell=False)` → the file's path, or None for no
  keys — a fresh mode-0600 file (JSON, or `NAME='value'` lines for a shell) in a jail's private `/tmp`:
  how a unit's keys reach a jailed process without a command line (world-readable in `/proc`) or the
  launcher's clean start. `runner.STORE_ENV_VARIABLE = "AR_STORE_ENV"` names it to the REPL.
- `runner.keyed_env(store_env, *, commit, fingerprint)` — the keys with `AR_TOOLKIT_COMMIT`
  (`runner.TOOLKIT_COMMIT_VARIABLE`) and `AR_ENV_FINGERPRINT` (`runner.ENV_FINGERPRINT_VARIABLE`) beside
  them, each left out when unknown: what every keyed tool process receives, the values its receipt is
  stamped with (the toolkit's store helper writes them onto its products and produces nothing without
  them). The REPL takes the commit (`provenance.capture.toolkit_commit`) and its booted, locked
  fingerprint (its `call_stamp`) at each start, so a restart after a commit hands the new commit on, and
  each pool REPL its own environment's; a one-shot call takes `envs.fingerprint_and_lock` of its
  environment.
- `runner.analysis_activation_env(orch, *, home=None)` → `dict` — the variables the default
  environment's activation produces, read back from `run_in_environment` (`env -0`, inside the
  analysis jail), without the launcher's own (`HOME`, `TMPDIR`, `AR_*`, the toolkit on
  `PYTHONPATH`). A value derived from that jail's home (`/home/ar`) is rewritten onto `home`, the
  home of the jail the values are handed to; `None` leaves the values as the activation set them.
  Consumers: `preflight.check_private_variables` (reads separators: `None`) and
  `merge_flow._author_env` (the one host-side consumer: the author harness's parent process builds
  the environment its CLI starts with, so it passes the author's own jail home,
  `jail.coder_home(<harness>.jail_label(...))`).
- `runner.check_analysis_probe()` — launch **failure** when a declared toolkit's default environment's
  `env.yaml` `probe` exits non-zero (each toolkit's, on its checkout), run through `run_in_environment` (so inside the jail; the
  message then names the allow-list as the usual fix). No probe: nothing runs. Registered in
  `auto_research.preflight` as `analysis_probe`.
- `MCPToolClient(servers)` — manages stdio MCP server sessions.
  - `.start()` — spawn servers and establish sessions.
  - `.list_kinds()` → `list[str]` — all `mcp.<name>.<tool>` kind strings.
  - `.describe(kind)` → `str` — description for a kind.
  - `.schema(kind)` → `dict` — input JSON schema (from the server's `inputSchema`).
  - `.call_tool(kind, arguments)` → `dict` — call one MCP tool.
  - `.shutdown()` — close sessions and terminate servers.
- `builtin_server.py` — MCP stdio server with the unit's shell.
  - `bash_exec(command, cwd=None, timeout_s=60)` → `{stdout, stderr, exit_code}`.
  Kind prefix: `mcp.builtin.*`.
- `PersistentSandbox.call_mcp_tool(kind, args, *, timeout_s)` → `dict` —
  forward one MCP call; returns error dict if no client attached.
- `ToolkitRegistry.load_mcp(client)` — index MCP tools from a started client.
- `ToolkitRegistry.is_mcp(kind)` → `bool` — True if kind is an MCP tool.
- `propose_and_pr(tool_spec, *, lead, toolkit_root, worktree_base, colead=None,
  human_handler=None, coder=None, allow_correlated_review=False, run_gate=None, run_review=None,
  approve_edit=None, …)`
  → `MergeFlowResult` — the author harness: spawns the Sonnet Claude-SDK author in an
  isolated worktree and drives the L0–L4 bounded rework loop. `run_gate` defaults to the real
  `gate.run_gate`; `run_review` to the real `review.make_review_hook`; `approve_edit` to the
  real atomic commit. On gate-pass ∧ review-pass it sets the commit subject to
  `review.commit_summary` (falling back to `tool_spec.proposed_tool_name`), calls
  `approve_edit`, and returns `status="committed"` with the real `commit_sha`. All hooks stay
  injectable for deterministic tests. **Now a thin driver over `AuthoringSession`** (below): it
  builds the session, then runs the L2/L3 auto-loop calling `drive`/`run_gate_step`/
  `run_review_step`/`commit`. Behaviour is byte-identical to the pre-refactor inline loop.
- `AuthoringSession` — a live authoring session over one `ToolSpec`: a connected Sonnet
  (Claude-SDK) coder on a toolkit branch, with the gate and co-lead review exposed as
  **discrete, separately-callable steps** so a caller can drive them à la carte. **Bound to a
  brief (C3):** the holder's chain sets `brief` (a `BriefReport` of the holder's turn) before
  `connect`; `tool_spec` (a property; settable for a session without one) then reads the brief's
  current version. The coder reads it at its seed and before each turn — `start_drive` records
  the version its instruction was composed with, and a revision since the coder's last read leads
  the turn as a unified diff (`_coder_instruction`); the gate and the co-lead read it at each
  submission; each read is in `spec_reads` (by, sha256) and the ledger (`coder.toolspec.read`).
  `reviewed_spec_sha` is the version the latest review read; `commit` refuses a brief changed
  since ("the brief changed after the co-lead reviewed it; submit again") and locks it
  (`brief.lock("commit")`). Without a brief (`drive_authoring`, `propose_and_pr`, the benchmarks)
  every message and spec is as before. Methods:
  `initial_message` (property — the ToolSpec-brief seed turn), `connect()`, `drive(message)`
  (one warm-session coder turn → response text; L0 self-correction inside), `run_gate_step()` →
  `GateReport` (applies the §9.9 commit-backstop, then the deterministic gate — mechanical, only
  *satisfiable*), `run_review_step(gate)` → `ToolReviewVerdict` (the provider-decorrelated
  co-lead — *debatable*), `gate_stage()` → `GateReport` and `review_stage(gate, *, lead_rebuttal=None)` →
  `ToolReviewVerdict` (the two steps as stages that retry their own passing infrastructure failure, below),
  `commit(message)` → sha (the only commit path; records `last_commit_sha`, appends to
  `commits` — every SHA the session landed, oldest first — and advances the per-attempt base ref,
  in memory and on disk), `pending_changes()` → bool
  (whether the tree holds unlanded work — False right after a commit, True again on the next
  edit; `execute_submit` reads it so a no-op submit is answered, never executed),
  `aclose()` (disconnect, then, on a session landing through the merge queue, the reset of any
  **unbanked** work in the session's own tree, gated on `pending_changes()` rather than on
  `committed` — see the 2026-09-09 F1 entry — and the removal of that worktree and its branch,
  landed or not (row K2); the saved patch's path is kept on `reset_patch`, None when nothing was
  saved, `reset_failed` is True only when the reset failed and the worktree could not be removed
  either, and `reset_save_failed` when the tree was reset but its patch could not be saved; a coder
  disconnect that raises is recorded as `coder.disconnect.error` and raised only after the tree is
  settled, leaving the session open so a later `aclose` (the run's teardown) retries the
  disconnect and nothing else).
  Row K2 also gives the session `link`, `link_branch` (`ar/<run>/<link>`; None built by hand),
  `run_id`, `reviewed_patch_id` and `reviewed_by` (the verdict's binding, `review.bind_review`, and
  the member that gave it), `declared_ci_sha256` (None until row K3), and the merge queue's steps:
  `commit_on_branch(message, *, trailers=None)` (the bound commit on the worktree's branch),
  `uncommit()`, `current_patch_id()`, `moved_to(head)`, `carry_review(gate)`, `_returned(exc)`
  (a `LandingReturned`: the submission refunded, a verdict over the old tree dropped, the coder
  handed `exc.coder_text` as its next turn, `pipeline.land.returned`).
  `CodexBackend.disconnect` drops its app-server client only once it closed, so that retry
  closes it again. A failed patch save before a reset that worked is recorded as
  `coder.tree_reset` with `save_error`, never as `coder.tree_reset.error`. `propose_and_pr` drives
  these in the auto-loop; a holder's authoring ReAct tools drive the *same* primitives
  directly (so the holder diagnoses each verdict rather than the run terminating).
  **The holder<->coder channel** (the holder's `message` to `coder` / `wait_for_reply` / `submit_for_review`):
  `start_drive(message)` runs one instruction in a background task and returns at once (a second
  one while it runs raises; a halted session starts none and records nothing); `send(message, *,
  mid_turn=False)` → `"started"` | `"queued"` | `"steered"` | `"answered"`, or `"not_run"` once halted
  (`execute_coder_message` answers the holder `NOT_RUN`); a coder turn of a halted session (`_turn`)
  raises `CancelledError("the run is stopping")` — an idle coder gets a new turn; a working one has the message
  **queued** and run as its next turn in the same task (`coder.queued` / `coder.queued.delivered`),
  unless `mid_turn` is set or the coder has an open question, in which case it is steered into the
  running turn (`CodingPipeline.steer`); `mark_question_open()` (the coder's `message(to="lead")`,
  the coder's literal address for its holder, whose text is in the holder's inbox, E12);
  `wait_for_event(timeout_s)` → `"turn_ended"` |
  `"failed"` | `"steer"` (a message reached the holder's inbox, the coder's question among them) |
  `"idle"` | `"timeout"` — parks on the session's wake event (set by a finished turn, a failure or
  an opened question) and on the holder's `RunControl.steer_event` (`watch_steers(event)`),
  returns at once when something is already waiting, consumes nothing, and records `coder.wait`;
  `drive_status` (`idle` | `working` | `stopped` | `cancelled`), `take_drive_result()` →
  `(text, error)` consumed once (narrations of consecutive queued turns are joined),
  `has_unread_result()`, `drive_failed` (read-only: the unread result is the drive's failure),
  `current_instruction_elapsed_s()`, `link_tags` (the link's `link` and `brief_id`, filled by the
  holder's chain when the link opens).
- `LinkTagged(monitor, tags)` — a monitor wrapper whose every row carries one coding link's tags
  (B5c): every row an authoring session records — its own, the author harness's, the CI pipeline's,
  the co-lead's — names its link, so a compaction can fold the coding pipeline into one record per
  link.
- `build_authoring_session(tool_spec, *, target=None, lead, toolkit_root, worktree_base, colead=None,
  human_handler=None, coder=None, allow_correlated_review=False, run_gate=None, run_review=None,
  max_turns=None, direct_branch=None, worktree_factory=None, sdk_client_factory=None,
  approve_edit=None, monitor=None, link=None)` → `AuthoringSession` — resolves config/hooks, makes
  the session's worktree (row K2: with `direct_branch`, the authoring branch, the link's own worktree
  `<worktree_base>/<toolkit>/<link>/tree` on `ar/<run>/<link>` off the branch's tip; without it,
  `worktree_factory`'s), builds the seeded author harness (its artifacts dir the link folder, its
  shell importing the tree it edits), returns a **not-yet-connected** session (`await connect()`
  before use). Setup only — the git touches are the root checkout's clean-tree precondition, the
  session's worktree and branch, and the per-attempt base-ref record; a build that fails after
  the worktree was made removes it.
  `target` (row K1) is the toolkit the session authors into, kind B's target (the holder's grant;
  the holder's chain passes its seat's, `units.pipeline.Chain._build_session`). The session
  carries it (`AuthoringSession.target`) and hands it to the default gate
  (`partial(gate.run_gate, target=)`), the coder's `run_ci` (`gate.run_tests_job(target=)`), the
  default review (`make_review_hook(target=)`, its diff bundle), the default commit
  (`partial(approve_edit, target=)`), the reviewed manifest, the commit's environments
  (`committed_environments`), the structure context (`_build_structure_context(workdir, target)`,
  `_environment_context`) and the author's environment (`_author_env(..., target=)`). `None` only
  for a session built by hand (a test, a benchmark): `toolkit_contract.pipeline_toolkit()`.
  `toolkit_root` stays the checkout the coder edits (`target.root` in a run, a clone in a test).
  `propose_and_pr(tool_spec, *, target=None, ...)` passes it on.
  `coder` is the author **member** (`RoleModelConfig`), `None` meaning the one `models.yaml` names,
  which is every production caller. It carries all three author facts at once — the model id
  recorded and priced, the provider the review is routed away from, and the harness that spawns the
  author process — so they cannot be resolved separately and disagree; `_resolve_coder_model()` is a thin accessor
  over `coder_member()`. A benchmark passes
  a member directly to sweep the author across vendors with the rest of the flow byte-identical.
  `allow_correlated_review` is a **measurement** switch, off in production and set by no production
  caller: it permits a co-lead sharing the author's provider, which the trust boundary otherwise
  refuses (§9.3), and the launch preflight still guards the configured roles. See
  `review.make_review_hook`.
- `approve_edit(worktree, *, message, manifest=None, base="", target=None, trailers=None)` → `str` — Phase 2 step 6, the **only** place the
  runtime commits (§9.9). `trailers` (row K2): git trailers closing the message, one `Key: value`
  line each after a blank line (`merge_queue.landing_trailers`). Stages **exactly** `gate.collect_targets(worktree, target)`'s paths
  (explicit-path `git add -- …`, never `git add -A`, so scratch outside a `*_utils` package
  can't leak), commits with `message` on the branch the worktree is already on, and returns
  the new commit sha (`git rev-parse HEAD`). Pure git mechanics — it does not re-assert
  gate-/review-pass (the pipeline guarantees it). The runtime never merges/touches master.
- `_reset_direct_tree(toolkit_root, *, base_ref=None, artifact_dir, monitor=None, tool_spec=None)`
  (async) — the failure-path counterpart to `approve_edit`. Called from `AuthoringSession.aclose`
  over the session's own worktree (row K2; any tree it is given) when it holds **unbanked** work: saves the attempt's full diff against
  `base_ref` (tracked edits, new untracked content and any coder commit, via `git add -A` →
  `git diff --cached <base_ref>`) to a `tool_author_failed_*.patch` under `artifact_dir` when that
  dir is outside `toolkit_root`, then resets the live checkout to `base_ref` (`HEAD` when unset)
  with `git reset --hard` + `git clean -ffd` (no `-x`: gitignored caches don't trip the dirty
  check). Returns a `TreeReset(patch, cleared, save_error=None)`: the patch path (None when
  nothing was saved, or the save itself failed), whether the reset ran without error (`cleared`
  is False only for `TreeResetFailed`: a failed save is followed by a reset that still runs), and
  the save's error when saving the patch failed; a reset that fails after the patch was written
  still returns the patch, carried by `TreeResetFailed` out of `_save_diff_and_reset`, which names
  a patch only once it is written. Best-effort — any git failure is emitted as
  `coder.tree_reset.error` (with the patch) and swallowed so cleanup never masks the caller's
  result. (`heal_toolkit_branch_if_dirty` and `BranchHealResult` retired at row K8, main's ruling
  Q2: a dirty root checkout is refused at a resume, never reset.) In `_reset_direct_tree`
  only `PatchSaveFailed` counts as "cleared, patch missing"; any other error counts as a failed
  reset, the tree's state being unknown.
- `TreeResetFailed(message, *, patch)` — raised by `_save_diff_and_reset` when the reset itself
  (`reset --hard`, `clean`, the last bytecode purge) fails; `patch` is the patch already saved.
- `check_toolkit_git_identity()` — launch-time preflight (no LLM): asserts the
  toolkit checkout (the contract's `root`) has both `user.name` and `user.email`
  set, so the runtime's atomic commit can't fail mid-flow on a missing ambient git identity.
  Registered in `auto_research.preflight`.
- `scan_text_source(rel, source, *, added=None, config=None)` → `(hard_fails, findings)` —
  the banned-vocabulary no-fabrication scan for a **non-Python text** file (e.g. a shell
  script); no AST, so code patterns/placeholder/provenance do not apply and `findings` is always empty.
- `HumanInputRequired(RuntimeError)` — typed headless fail-safe raised when the author
  needs a human but no `human_handler` is wired (§9.8). Now defined in `auto_research.hitl`
  and re-exported here for back-compat; the author's `message(to="human")` builds a typed
  `HumanQuery` and routes through `hitl.router.SeatRouter` (the channel every unit uses).

- `gate.run_gate(worktree, tool_spec, *, target=None, test_runner=None, config=None, runner=None)` → `GateReport` —
  the deterministic gate (§9.4), run as the CI pipeline: `GateReport.jobs` lists every job of
  `gate.JOBS` (`change_scope`, `environments`, `no_fabrication`, `structural`, `minting`, `tests`,
  `regression`) with its status, reason and checks; `_job_of(name)` maps a check to its job,
  `_pipeline(layer_a, layer_b, skipped)` builds the jobs, `_passed(jobs)` the verdict.
  `_gate_data(target=None)` → the launch's data-set pins of `target` (`{name: DataPin}`;
  `None` only by hand, `pipeline_toolkit`); `_gate_run_cache()` (context) → the gate run's one copy
  folder; `_default_test_runner`'s `_run(files=, marks=, skip=)` prefetches the sets those files name on
  the selected tests before its pytest (`_prefetch`); `_data_skip_detail(lines,
  target=None)` and `_layer_b_verdict` word how a data test reads its set (`_DATA_HOWTO`: the `seed`
  fixture, by record); `_junit_data_tests(junit)` →
  `{test_id: (data sets, skip reason)}`; `_manifest_rebinding(rel, source)` → where a source binds
  `TOOL_MANIFEST` beyond its literal. Runs the no-fabrication scan + structural + determinism +
  provenance (Layer A) and the tool's tests (Layer B); records Tier-3 findings without
  failing. `scan_python_source(rel, source, *, added=None, config=None)` → `(hard_fails,
  findings)` is the pure, unit-testable `.py` scan core; `scan_text_source` is its non-`.py`
  text counterpart (vocabulary only); binary/undecodable targets hard-fail without scanning.
  `scan_figure_shape`, `check_structural`, `collect_targets` (now extension-agnostic under a
  package of the contract's `package_glob`), `_touched_packages` (the packages the changeset touched,
  derived from `collect_targets`), and `_manifest_keys` are its helpers. Scan lists load from
  `config/code_gate.yaml`. When no `test_runner` is injected, the default is the real
  `_default_test_runner` with the per-package timeout bound via `partial` (so an injected
  runner keeps its `(worktree, test_paths)` signature).
- `gate._default_test_runner(worktree, test_paths, *, runner=None, **kwargs)` → `dict` — the real Layer-B
  runner: `gate._default_test_run(worktree, test_paths, *, timeout_s=900, returns_tools=None, masked=None,
  environment, regression=(), validation=(), runner=None, ...)` (synchronous) in a thread
  (`asyncio.to_thread`), so the run's event loop keeps turning during every gate and CI test run; its
  pytest runs start through `runner` (an `env_build.StoppableRunner`, a fresh one when none is given),
  which a cancel of the awaiting coroutine stops (the pytest under way killed, a queued one never
  started); the cancel propagates once the thread has returned. A timeout's partial output is decoded
  from the runner's bytes. The body: runs pytest twice in `environment` (the one `_gate_environment` built) (`--junitxml` to a throwaway
  temp dir), `timeout_s` per invocation, with `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` (only the plugins named
  with `-p` load; row T2). When `store.ci.store_tools(worktree)` finds a store tool and the
  configuration declares a store (`store.ci.mirror_of`), every pytest run but the live collection gets
  its own `store.ci.throwaway` store: its variables kept through the clean start, its socket folder bound
  read-only, the plugin `ar_store` (the S3 relay) loaded in every run (idle without a store); a store
  that does not start makes that run exit 1 with the reason (the tests job fails). Returns `{results, deterministic, determinism_detail}`;
  `results` carries the `layer_b.pytest` `CheckResult` (`passed ⇔ rc1==0 ∧ ≥1 PASSED`, via
  `_layer_b_verdict`), determinism from the
  two per-test outcome maps. `regression=` (paths, from `_run_layer_b`) adds one run of the
  toolkit's earlier fast tests, one pytest call per package folder (`-m` the contract's
  `test_classes.fast`, the changed
  test files `--ignore`d; per package because two packages' test files may share a name), each
  under `timeout_s`: any test not PASSED/SKIPPED fails `layer_b.regression`, whose detail reads
  "an earlier test that fails with this change: <id>" with what it returned (`_junit_failures`:
  assertion, traceback and captured output, the call run with `-o junit_logging=all`), the first
  `_REGRESSION_SHOWN` (10) texts sharing the output cap, the next 20 named, the rest counted; a
  call past `timeout_s`, or ending with a nonzero exit and no failing test, is reported with its
  pytest output (same share); a package stopped at a collection error says its other tests ran no
  further. Residual: a package-level pytest ini file would become that call's rootdir (the main
  run has the same exposure; none exists today). The return recorder judges the watched calls this run makes when a test reached
  its call (PASSED/FAILED; the recorder loads there), listing only failures the main run did
  not. It is outside the determinism compare. With no changed tests only the regression run
  happens. An environment group holding only earlier tests whose build fails reports
  `layer_b.env.<id>` naming those tests. `declared=` (the toolkit's `CiJob`s whose `env` is this
  group's, from `_run_layer_b`) runs each declared job once the same way (its `marks`, its test paths,
  `-o junit_logging=all`, the recorder's judgement), one check `toolkit.<name>` per job ("a test of the
  toolkit's CI job <name> that fails with this change: <id>"); both go through one local `once`.
- The toolkit's fast tests are the toolkit contract's `test_classes.fast` (default
  `"not slow and not live"`), a pytest `-m` expression (`toolkit_contract`).
- `gate._in_package(rel) -> bool` — a toolkit-relative path is a top-level package (the contract's
  `package_glob`) or inside one; `_gated` and `merge_flow.committed_environments` use it.
- `gate._junit_failures(junit_path)` → `dict[str, str]` — `{test_id: message, report text, captured
  output}` for each failed or erroring test of a JUnit report (a test reported twice keeps both);
  `{}` when absent or unparseable.
- `gate._bounded_text(text, cap)` → `str` — head two thirds and tail third with an elision marker
  (`_bounded_pytest_output` is it at the configured cap).
- `gate._earlier_tests(export, target)` → `list[str]` — every package's `tests/` folder of the judged
  export; `_run_layer_b` groups them by the environment each package names. The checks outside the
  packages (the store helper's `storelib/tests`, whose store-access check judges every tool) run as
  the toolkit's declared jobs (step 6 K3), never found by folder; `_run_layer_b` groups each declared
  job by its `env`.
- `gate._parse_junit_outcomes(junit_path)` → `dict[str,str]` — pure: parse a JUnit XML report
  into `{"<classname>::<name>": PASSED/FAILED/ERROR/SKIPPED}` (read from each `<testcase>`'s
  child element). Returns `{}` on an absent/unparseable report.
- `gate._outcomes_determinism(map1, map2)` → `(bool, str)` — pure: deterministic ⇔ the two maps
  are identical (keys + values); the detail names every diverging test. Catches an outcome flip
  and the same-count/different-tests swap a bare return-code compare misses.
- `gate._gate_test_timeout(worktree, targets)` → `int` — resolve the per-pytest-invocation
  Layer-B timeout: `max` of `orchestration.yaml: gate_test_timeout_s` (default 900) and each
  `<worktree>/<pkg>/tool_config.yaml: gate_test_timeout_s` for every package the changeset
  touched (`_touched_packages`), so one pytest run over an authored chain honours the slowest
  package's ceiling. No clamp (trusted infra), coder-settable; values are read (never imported)
  from the worktree. Derived from the diff, not the brief's advisory `target_domain` ([A12]).
- `jail.command(policy, argv, *, env)` → `(list[str], dict[str, str])` — `argv` prefixed with the
  jail (raises when bwrap is absent: nothing runs unjailed) and `env` as the child's **whole**
  environment, which the caller passes as is (never merged with `os.environ`, which holds every
  model key). A store admin secret (`store.config.admin_env_names`) in `env` raises `ValueError`.
  A child started by `subprocess` gets exactly `env`; the MCP stdio client (the shell server) adds
  its own default variables where `env` lacks them (`LOGNAME`, `SHELL`, `TERM`, `USER`; no secret).
  The one call every insertion point makes; an SDK that takes a binary path gets `jail.launcher`.
  - `jail.unit_policy(*, kind, read, write=(), toolkits=(), tmp, home, extra_ro=(), extra_rw=(), label="", network=True)`
    → `JailPolicy` — the jail for one process a unit starts; `kind` is `opener | repl | shell |
    agent` (`UnitKind`). `read`/`write` are the unit's reach (a resolved `Reach`; for a process
    outside any unit, `configured_roots`), `toolkits` its checkouts, `extra_ro`/`extra_rw` what the process needs beyond its
    reach (an environment's prefix, activation, bytecode cache; an agent's settings home). Rules: a
    toolkit is bound read-only on top of any writable root holding it (a writable toolkit let a shell
    command edit a tool and then call it for evidence); a writable root or home that is a symlink
    raises (an agent could swap its folder for a link to the toolkit); a `read` entry naming the host
    `/tmp` is dropped and `tmp` bound at `/tmp` (the host one held another session's repo copy and an
    author home's credential file); the home is seen at `JAIL_HOME_AT`; network as `network` (step 5:
    the unit's `reach.network` for a REPL or shell, `--unshare-net` when off; an `agent` keeps it, its
    model API, and refuses `network=False`). **`opener`**:
    every root read-only, `tmp` read-only (`JailPolicy.tmp_readonly`), no network, no home
    (`home=None`; a home raises). The REPL and the shell server run `python -P` (`python -c` otherwise
    puts its cwd first on `sys.path`, so a planted package would shadow the toolkit's and its results
    be stamped as evidence).
  - `jail.configured_roots(*, own=(), toolkit=None)` → `(read, write)` — the roots of a process
    outside any unit, from the places that resolve without one (step 3 L1d; `units.reach`): the
    software (`agent_fs_readonly`) read, the toolkit checkouts (the configuration's `toolkits:`) and the
    runs folder (`<runtime_dir>/runs`) written, the host `/tmp` dropped; a written root inside
    `toolkit` or containing one of `own` demoted to read (a process writes its own folder, not every
    unit's, every past run's, or the run's `authoring/` files a resume trusts). What `coder_policy`,
    the gate (its read half: the software) and the probe policy (launch probes, the store's produce
    job) pass. `agent_fs_allow` is read by nothing.
    **Deliberate:** it drops the host `/tmp` (`/tmp` resolved) where the old coder policy dropped
    `tempfile.gettempdir()`; with `TMPDIR` set elsewhere the author jail no longer sees the host `/tmp`
    read-only (tighter).
  - `jail.private_tmp(label, workspace)` → `Path` — a private `/tmp` per process kind and
    workspace, on **local** disk under the host temp root, mode 0700 (NFS breaks
    `TemporaryDirectory` cleanup while a file is open). An existing directory is used only if it is
    a plain directory, owned by this uid, mode 0700 (`_owned_private_dir`); otherwise it raises.
    Removed when its process ends: the REPL's by `PersistentSandbox.shutdown`, the shell server's by
    `MCPToolClient.shutdown` (server config key `private_tmp`), the gate's lives inside the JUnit
    `TemporaryDirectory`. A unit's (label `unit`, workspace its own folder: `units.wiring.unit_tmp`)
    is shared by its processes and removed at the run's end by `units.wiring.UnitProcesses.shutdown`.
  - `JailPolicy.tmp` — a directory bound at `/tmp` before the roots, so a root nested under `/tmp`
    still lands on top. With `tmp_readonly` (an opener) it is bound writable and remounted read-only
    (`--remount-ro /tmp`) after every bind, so bwrap can make a nested root's mount point (L1c; such a
    mount point is an empty folder left in that `/tmp`).
  - `jail.coder_policy(*, label, extra_rw, readonly=())` → `JailPolicy` — the author-harness policy
    (`readonly`: folders bound read-only on top of a writable root, created first — the attempt's
    candidate environments). An author
    writes to **two places only**: its working tree (`extra_rw`) and its own settings home — and
    **not to `.git` inside either**, which is bound read-only on top of the writable root
    (`jail_argv` applies binds outermost-first, so the nested rule wins). That is what makes the
    coder's git ban (§9.9) a kernel rule on both harnesses rather than a prefix-matched Bash
    deny-rule: `add`/`commit`/`checkout` fail with *"Read-only file system"* however they are
    spelled, while `status`/`diff`/`log`/`show` still work, so the coder can report its own change
    set. On a *linked* worktree `.git` is a pointer file, bound read-only here, and the gitdir it
    names lives under a repository the author's writable set does not contain. The runtime's own
    git is unaffected — `approve_edit`, the gate-entry reset and `collect_all_changes` all run in
    the parent process, outside the jail. Everything else on the allow-list is read-only,
    and the temp root is **absent** entirely. That
    tightening is what makes it safe for the Codex harness to stand its own sandbox down inside the
    jail: the surrendered `workspace-write` confined writes to the working tree, and so does this,
    while the observation database becomes read-only so no author can write a data file where a
    fabricated result would live. The temp root is dropped rather than demoted because trial working
    trees live under it, and a readable one would let one author read another's solution — which
    invalidates a repeated-trial measurement instead of breaking anything visibly.
    No credential file is bound (main's ruling R5, row AUTH): the operator's
    `~/.claude/.credentials.json`, bound into every coder jail until then (a coder of any vendor could
    read it from its shell), is gone; the Claude login comes only from `CLAUDE_CODE_OAUTH_TOKEN`.
  - `jail.coder_home(label)` → `Path` — a writable `$HOME` for one author, on **local disk** rather
    than under the runtime dir like `jail_home`: both harness CLIs keep state in SQLite and the
    runtime dir is an NFS mount, where it cannot take locks. Bound writable by the policy itself, so
    it does not depend on the allow-list naming the temp root.
  - `jail.codex_settings_home(label)` → `Path` — the fresh `CODEX_HOME` a jailed Codex author gets,
    under its `coder_home`. The default is the operator's own directory, which is not in the jail.
  - `jail.binary_reachable_in_jail(binary, *, label)` → `(bool, str)` — whether a path is executable
    *inside* the jail, tested by `test -x` in the namespace rather than by running the vendor CLI
    (a `--version` may authenticate or reach the network); `False` with the reason on a host that
    cannot run the jail.
  - `jail.harness_binary(harness)` → `str | None` — the CLI a harness execs, asked of each SDK
    rather than probed on `PATH`, since both ship a bundled binary `which` cannot see.
  - `jail.jail_argv(policy)` → `list[str]` — the bwrap prefix; raises `RuntimeError` when bwrap is
    absent.
  - `jail.jail_argv(policy)` → also binds, in a networked policy, the resolved target of
    `/etc/resolv.conf` when it lies outside `/etc` and `/usr` (`_resolver_bind`): on WSL2 it links to
    `/mnt/wsl/resolv.conf`, which the `/etc` bind left dangling, so no networked jailed process
    resolved a name (spike P1, 2026-11-22; the Claude CLI hung on ECONNREFUSED). **Residual:** it
    binds the canonical target only, so a link chain through an unbound symlink (e.g. via
    `/var/run -> /run`) still dangles inside the jail.
  - `jail.launcher(path, binary, policy, *, pass_env)` → `Path` — a script that execs `binary`
    inside the jail, passing its arguments through; what the harnesses' binary-path options get. It
    runs this interpreter isolated (`#!<python> -IS`), keeps from whatever environment it is started
    with only the variables named in `pass_env` and always drops a store admin secret, then
    `os.execve`s bwrap with exactly those: the file names variables, never a value, and no value
    reaches an argv (`/proc/<pid>/cmdline` is world-readable). A name that is not a variable name, or
    an admin secret, in `pass_env` raises. `pass_env=None` keeps every variable but an admin secret;
    no production caller passes it since L1e (both author launchers pass `agent_env.agent_env_names`). **Binds the binary's own directory
    read-only and execs the resolved path**: both harnesses ship their CLI inside the orchestration
    environment, a tree no reach names, so nothing else would bind it — and bind and exec must agree
    on one spelling, since a resolved bind with an unresolved exec fails `execvp` on a host reached
    through a symlink. Written to a fresh `O_EXCL` name and renamed into place.
  - `jail.jail_home(label)` → `Path` — a writable `$HOME` per process kind under the runtime dir.
    Authors use `coder_home` instead (SQLite on NFS).
  - `jail.jail_available()` → `(bool, str)` — runs a trivial jailed command, because user
    namespaces can be present and administratively denied.
  - `jail.check_os_jail_available()` — launch **failure** (`RuntimeError`, the reason in the
    message) on a host that cannot run the jail: every runtime process runs inside it (D25).
    Registered in `auto_research.preflight` as `os_jail_available`.
  - `jail.check_os_jail_harness()` — launch **failure** when the configured author harness's CLI is
    not reachable inside the jail. The analysis probe (`runner.check_analysis_probe`) execs the *analysis interpreter*, which is why it
    passed while every author died; this one execs the author's own binary. Registered in
    `auto_research.preflight`; the authoring benchmark runs it per leg, since a sweep uses harnesses
    `models.yaml` does not name.
- `coder.backend` — the coding-pipeline contract (row K9; imports no implementation):
  - `CodingPipeline` (ABC): `build(launch, services)` (classmethod) → an instance, nothing started;
    `async start(brief) -> str` (the program brought up on its task and that first turn run; raises
    `PipelineStartFailed` when it cannot come up); `async send(message) -> str` (one later turn; a
    failed turn returns text marked `[harness error]`); `async steer(message) -> bool` (into the turn
    in flight, the first included, else `False`); `async stop()` (disposes everything it started;
    idempotent, tolerant of never started); `async interrupt()` (concrete, a no-op by default: ends the
    turn in flight inside the program, which stays up, so it makes no further model request; nothing
    off a turn; a failure raises: `ClaudeSdkBackend` sends `ClaudeSDKClient.interrupt()` while in a
    turn, `CodexBackend` the app-server's `turn/interrupt` on the live turn id);
    `async reopen(brief, restored_note) -> str` (concrete:
    `stop`, then `start` on the brief and the note joined by a blank line); `async probe(member,
    home) -> PipelineProbe`
    (classmethod: the program started in its jail with no model call, name and version, stopped);
    class attribute `services: frozenset[str]` (declared by every implementation). Obligations:
    `coder.*` events while a turn runs; spend booked on the run's cost meter.
  - `PipelineStartFailed(RuntimeError)` — raised by `start`/`reopen` when the program could not be
    brought up, from the cause (both instances wrap their bring-up: the Claude CLI's `connect`; the
    Codex escalation endpoint, app-server and thread).
  - `bring_up(owner, coroutine, *, program)` — an implementation's bring-up run as its own task on
    `owner._starting`, shielded from a cancel of the caller, raising `PipelineStartFailed` naming
    `program`; `settle_bring_up(owner)` — waits for that task, whatever its outcome. Both instances
    bring up through the first and `stop` calls the second first, so a stop landing during a start
    (a /stop, the session's close) closes the program that start built (ruling R1).
  - `HOST_SERVICES` = `{"message", "ask_human", "run_ci", "env_tools"}`.
  - `PipelineServices(message, ask_human, run_ci, env_tools)` (frozen; `None` = not offered to this
    session); `.granted(declared)` → a copy holding only `declared` (raises `ValueError` naming a
    declared service outside `HOST_SERVICES`).
  - `PipelineLaunch(member, tree, home, system_prompt, max_turns, monitor, author_env, private_at=None,
    client_factory=None)` (frozen): what the host binds at build; `author_env(*, home, private_at=None)`
    is the host's `_author_env` for the jail home the implementation names.
  - `PipelineProbe(name, version)`; `ENDPOINTS` (the seven names whose signatures are compared);
    `conformance_problems(implementation) -> list[str]` (items 1 and 2: a subclass, nothing abstract
    left, each endpoint's kind (method or classmethod), coroutine-ness and parameters equal to the
    base's (annotations not compared), `services` a frozenset ⊆ `HOST_SERVICES`);
    `run_version(argv, *, env, timeout=60) -> str` (a version command's first line; killed and
    reaped on timeout; the probes' shared body).
- `coder.harness.HARNESS_ENDPOINTS` → `dict[(provider, harness), str | None]` — the legal
  pairings; the value is the endpoint that vendor documents for that harness, or `None` when the
  harness is native to it. A pair absent from the table does not exist.
  - `coder.harness.coder_member()` → `RoleModelConfig` — the single configured `coder` member;
    raises when the role carries more than one (one harness drives one model).
  - `coder.harness.check_coder_harness_supported()` — launch preflight: a member naming an SDK runtime is refused on a role that is no unit (the co-lead, the status monitor), on a unit granted the coding pipeline (until step 6) and for a runtime `units.runtime.RUNTIMES` does not register (rows AC, AO), or with a provider the runtime has no endpoint for (`HARNESS_ENDPOINTS`, row AC), or without the `base_url` a non-native pair documents (row AO); the coder names an SDK; the pair exists, a
    non-native pair names its endpoint, and the member's `key_env` is set. Registered in
    `auto_research.preflight`.
  - `coder.harness.check_coder_harness_available()` — launch preflight: the configured harness's
    CLI resolves (asked of the SDK, not probed on `PATH`). Registered in `auto_research.preflight`.
  - `coder.harness.PIPELINES` → `dict[runtime, "module:class"]` — the coding pipeline each
    `harness:` selects (`claude-agent-sdk` → `claude_sdk:ClaudeSdkBackend`, `openai-codex` →
    `codex_sdk:CodexBackend`), imported on use; `pipeline_class(runtime)` → the class (raises
    `ValueError` naming the registered ones).
  - `coder.harness.coder_pairing_problem(member)` → `str | None` — why a `coder` member cannot drive
    its pipeline (no SDK runtime, a pair absent from `HARNESS_ENDPOINTS`, a missing documented
    `base_url`, an unset named `key_env`); shared by `check_coder_harness_supported` and item 3 below.
  - `coder.harness.check_pipeline_conformance()` (async) — launch preflight `pipeline_conformance`
    (design K §9), for every member of the `coder` role: (1)+(2) `backend.conformance_problems`,
    (3) `coder_pairing_problem`, (4) its `probe` (120 s cap, in a temporary home) reports the runtime
    it is registered as and a version, and no process it started is left running (this process's
    descendants read from `/proc` before and after, a second's grace; any left is named and
    `SIGKILL`ed). Raises `ValueError` listing `coder member '<name>' (<module:class>): <problem>`.
    Registered after `os_jail_harness`.
- `agent_env.agent_env_names(member, sets=(), *, credential=None)` → `tuple[str, ...]` (sorted) — the variables an SDK
  process acting for `member` (a `RoleModelConfig`) keeps, as `jail.launcher(pass_env=)`: identity,
  locale and proxy (`runner._INI_BASE_VARS`, `HOME` among them), `PATH`, `SHELL`, the CA bundles
  (`SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`,
  `CODEX_CA_CERTIFICATE`; paths, seen only where the jail's reach holds them); the member's key
  variable (`key_env`, else `keys.env_var_names(provider)[0]`) and `<PROVIDER>_BASE_URL`; the
  runtime's switches per `member.harness` (`claude-agent-sdk`: `CLAUDE_CODE_ENTRYPOINT`,
  `CLAUDE_AGENT_SDK_VERSION`, `CLAUDE_CODE_SDK_READS_SESSION_STATE` (0.2.160+: the CLI's session-state
  frames its query reads, #1190); `openai-codex`: `CODEX_HOME`); and `sets`, the names of the variables
  the caller puts into the child's environment itself (never a copy of the runtime's), a name that
  is not a plain variable name (an exported shell function) left out. Names only. Under a login
  `credential` (`models.logins.Credential`, row AUTH) on the member's own vendor's harness the key
  variable is left out and the login variable (`CLAUDE_CODE_OAUTH_TOKEN`) named: Claude Code ranks
  the key above the token. Callers: both author launchers and the SDK unit runtimes
  (`units.runtimes.agent_launcher(credential=)`).
- `coder.codex_bin.resolve_codex_bin()` → `str` — the Codex CLI a run would launch: `$CODEX_BIN`,
  else the SDK's own resolver (the version-matched binary it ships), else `PATH`.
  `configured_codex_bin()` returns only the explicit override, so the backend can pass `None` and
  let the SDK resolve its own.
- `coder.claude_sdk.ClaudeSdkBackend(client, *, monitor, coder_model)` — the Claude Agent SDK
  instance of `CodingPipeline` (`services` all four). `build(launch, services)` builds the options
  (escalation server from `services`, the author environment for `jail_label(launch.home)`'s home
  with `launch.private_at`) and the client from `launch.client_factory` (default
  `_default_sdk_client_factory`); `start`/`stop` connect and disconnect the client; `send` is
  `_drive_author`; `probe` runs the jailed CLI's `--version` through `_jail_launcher` (no model call).
  The client is injected, which keeps `sdk_client_factory` usable as a test seam. The
  SDK-specific helpers (`_build_options`, `_make_escalation_server`, `_drive_author`,
  `_record_coder_cost`, `_with_live_anthropic_key`) live here; `merge_flow` re-exports only
  `_default_sdk_client_factory` (its sessions' default client seam), `_drive_author` and
  `_with_live_anthropic_key`. `_build_options(*, worktree, member, system_prompt, escalation_server,
  max_turns, worktree_base, env=None, jail_readonly=(), credential=None)` (the model is `member.model`;
  `credential` defaults to `models.logins.resolve_credential(member)`: on the login the token and no
  key) always sets `cli_path` to the jail launcher `_jail_launcher(worktree_base, worktree, readonly,
  *, pass_env)` writes (raises when the SDK's CLI cannot be found), `pass_env` =
  `agent_env_names(member, env, credential=credential)`; the backend holds `credential` (named on
  `coder.session_start`) and books each turn's cost `billed` by it;
  `jail_label(worktree_base)` → the author's settings-home label.
- `coder.codex_sdk.CodexBackend(*, member, worktree, system_prompt, escalation=None, …)` —
  the Codex app-server instance of `CodingPipeline` (`services` all four). `build(launch, services)`
  makes its `EscalationServer` from `services` and reads the author environment for
  `jail_label(launch.tree)`'s home (its private folders are its own; `launch.client_factory` is not
  read: its constructor's `client_factory(config, approve)` is its seam); `start` serves the endpoint
  then starts the client and thread; `stop` closes the client (dropped only once closed, C2c) and the
  endpoint, keeping the endpoint object so `reopen`'s `start` serves it again; `probe` runs the
  jailed binary's `--version`. Always launched through `_jail_launcher(codex_bin, *, pass_env)`
  (raises when the binary cannot be resolved); `_build_client` builds the child's `env` from the
  backend's own (`start` adds the escalation token) and passes `agent_env_names(member, env, credential=)`;
  `credential` (`models.logins.resolve_credential`, row AUTH) is resolved at construction (named on
  `coder.session_start`) and again at each start; usage is booked `billed` by it. `approve(method, params)` is its in-process approval handler (escalation
  elicitations accepted, other servers' declined, any other request accepted: approvals are
  `never`); `_config_payload()` builds the thread config (web search, the vendor provider block,
  the escalation MCP entry); `jail_label(worktree)` → the author's settings-home label; the thread starts with
  `experimentalRawEvents`, and each response's `rawResponse/completed` usage
  (`models.providers._responses.codex_response_usage`) is booked once through `CostMeter.record_call`
  (`_record_usage`), never the thread's `thread/tokenUsage/updated` snapshot; a turn whose usage
  Codex reported with no response's end (its raw events gone) records `coder.usage_unbooked`
  (level 2) instead of reading as a free turn (main's ruling B1; an ephemeral thread does send raw
  events, probe 2026-12-02).
  - `coder.codex_sdk.resolve_vendor_key(provider, key_env)` → `(key, slot)` — the key an author
    launches with plus a **log-safe** slot name (`primary`/`fallback1`/`env`/`unset`), never the
    value. For a provider in `keys.ROTATING_PROVIDERS` whose member names that provider's standard
    primary variable, this reads the **live** key from the process key pool rather than the raw
    environment variable, because by the time an author is spawned a chat role may already have
    rotated off a spent primary. A member naming a plan-specific variable, and every harness-only
    vendor, reads its own variable. Used by both `_build_client` (the child-environment overlay,
    where a pooled key overrides an inherited one while an environment-sourced key leaves an
    inherited value alone) and `_login`, and shared with the launch checks so a probe cannot report
    on a credential the run does not use.
- `coder.escalation_server.EscalationServer(ask_lead, ask_human, *, env_tools=None, ci_run=None)` — a Streamable-HTTP MCP endpoint
  serving the coder's `message(to, text)` tool (plus the three environment tools when `env_tools`
  is given, and `run_ci()` when `ci_run` is; `claude_sdk._make_escalation_server(ask_lead, ask_human, env_tools, *, ci_run=None)` likewise) (`MESSAGE_DESCRIPTION`, `CI_RUN_DESCRIPTION`, `route_message`) from
  **this** process (the handlers must reach the live holder's inbox and the run's HITL connector). Loopback, ephemeral port, per-session bearer token;
  `url`, `env()` and `token_env` are what a harness needs, `start()`/`aclose()` its lifecycle.
  Its serving is `coder.escalation_server.LoopbackServer(host)` (`start(app)` on an ephemeral
  loopback port, `port`, `url(path)`, `aclose()`) and its token check `with_bearer_auth(app, token)`
  (401 without the token), both shared with the unit's tool server (`guard.server.DoorHttpServer`).
- `coder.events.emit` / `cap_text(text, limit)` — the shared ledger emission, so a backend
  records without importing the flow that drives it; `cap_text` bounds only one-line summaries and
  model-visible notes, ledger data fields are recorded whole. `merge_flow._emit`/`_cap_text` alias them.
  `coder.events.link_of(monitor)` reads the coding link (`group`, `link`) off a `merge_flow.LinkTagged` monitor; each harness
  passes it to the cost meter so the coder's `cost.call` lines name the link (row R2, module ui_launch_nav).
- `merge_flow.AuthoringSession.run_ci()` → `str` — the coder's `run_ci` (above); `merge_flow.ci_run_text(run)`
  → what the coder reads.
- `gate.run_tests_job(worktree, tool_spec, *, runner=None, target=None)` → `gate.CiTestRun(passed, jobs, checks)` —
  the `tests` and `regression` jobs (`gate.TEST_JOBS`) and the toolkit's declared jobs (`toolkit.<name>`) by `run_gate`'s own code: `gate._default_runner`
  (the default runner, its watched tools, and `runner` bound into it) and `gate._judged_tests` (the
  test runs on the export), both extracted from `run_gate`. `checks`: every check those runs compute
  (`gate._computed_by_the_test_runs`: the two jobs', the declared jobs' `toolkit.<name>`, `layer_b.returns*`,
  `layer_b.env.*`); `passed`: the tests job passed, the regression job and every declared job did not fail
  and every reported check passed. A declared job that selects no test (pytest exit 5) fails. `runner` (an
  `env_build.StoppableRunner`): `_default_test_runner(runner=)` starts each pytest run through it, and
  its stop raises `gate.CiStopped`. `gate.ci_run_limit_s(worktree)` → the longest run the
  configuration allows (above).
- `merge_flow.AuthoringSession._stop_ci(wait_s=60)` — stops every coder CI run and waits until none is
  under way (called by `aclose`).
- `merge_flow.AuthoringSession.halt(control)` — the run's stop reaching the session (`RunControl.request_stop` and
  `fail` call it for every session in `authoring_sessions`, before any await, passing themselves as
  `control`; a link registered while the run is ending passes the run's; §9.3.1): synchronous,
  idempotent, never raising. Stops every coder CI run (`_ci_closed`, each runner: a run under way ends
  `stopped`, its pytest killed), closes the candidate environments (a solve or build under way killed),
  starts `_interrupt_coder` as an eager task (`asyncio.Task(..., eager_start=True)`: the backend's
  `interrupt` reads the turn in flight before its first await, so inside `halt` (the contract on
  `CodingPipeline.interrupt`), never awaited; the loop is bound before the coroutine is built; a failure recorded
  `coder.interrupt.error`), so it reads the turn before a drive wake-up already queued on the loop can
  end it, then cancels the drive task. From then on `run_ci` and the environment tools (`env_solve`, `env_pin_wheels`,
  `cand_env_activate`, through `merge_flow._SessionEnvTools`, the wrapper over the attempt's `CandidateEnvs` that the backend
  is handed and the session keeps) answer
  `guard.stop.NOT_RUN.format(name=<tool>)` (a `run_ci` halted while it records its read of the brief
  too, with no `coder.ci.start` and no result); the session's default gate stops with it
  (`run_gate(runner=)`), and `run_gate_step` on a halted session, or a gate a halt stopped
  (`_gate_stopped`), keeps a failing report (reason "the run is stopping") as `last_gate`, records
  `gate.stopped` and neither `gate.result` nor the submission's checkpoint record, then ends its call as
  the stop's cancel ends it: it holds at the run's stop (`guard.stop.StopGate(control).hold()`: the stop's
  steps end, then the run task's cancel lands; `CancelledError` for a task no cancel reached), so the
  holder's `submit_for_review` or `respond_to_review` is answered nothing, records no
  `pipeline.link.counts` and a submit gives its submission back (a submission in flight is not charged,
  §9.7 Resume); `start_drive` and `send` refuse
  (above). The disconnect, the tree's reset and the patch stay with `aclose` in the teardown's step 3,
  which first cancels a halt's interrupt still under way. Windows left open (residual): a Codex halt
  while `turn_start`'s request is in flight finds no turn id and sends no interrupt (that turn runs to
  the teardown's disconnect); a Claude interrupt may reach the CLI before the turn's query is written.
  Codex's answer to an interrupt of a turn already over ("no active turn", "turn not found", the
  app-server's own words in codex_cli_bin 0.171; its documentation names none) counts as done. `build_authoring_session` hands `_build_backend(..., ci_run=)` a
  callable reaching the session late (the same one-slot holder as the `message` handlers).
- `merge_flow._build_backend(...)` → a `CodingPipeline` — the host's build: the implementation
  `harness.pipeline_class(member.runtime)` selects, refused (`ValueError`, nothing started) when it
  does not conform (`conformance_problems`) or asks for a service the host does not offer; the
  offered `PipelineServices(message=ask_lead, ask_human, run_ci=ci_run, env_tools)` cut to its
  declared ones; a `PipelineLaunch` (tree, artifacts folder, prompt, caps, monitor, `_author_env` for
  the jail home it names, `_author_private_at`, `sdk_client_factory` as `client_factory`); then
  `implementation.build(launch, services)`.
- `review.make_review_hook(colead=None, *, author_provider, web_source=None, monitor=None,
  allow_correlated=False, target=None)` → the default `run_review` hook (§9.3 step 4; `target`, the
  session's toolkit, whose packages its diff bundle shows); the
  provider-decorrelated co-lead review. `allow_correlated` is measurement-only (above). A fault
  in setting the review up (choosing the co-lead, building its tools) raises `ReviewSetupError`. The
  co-lead's `read_file`/`list_dir` go through an opener over the worktree alone (`Opener.for_unit`),
  closed when the review returns; it reads the worktree's own `CLAUDE.md`/`AGENTS.md` (the toolkit's
  contract, ruling 2026-11-18; accepted 2026-11-22).
  - `review.ReviewSetupError(RuntimeError)` — a configuration fault of the co-lead review's set-up,
    named as such (C3c); the holder's `submit_for_review` raises it on, ending the run.
  - `review.select_decorrelated_member(group, author_provider)` → `ModelHandle` — picks the
    `analyst_colead` member with `provider != author_provider`; raises if none exists.
  - `review.build_diff_bundle(worktree, target=None)` → `str` — new files in full + modified files as
    unified diffs (reuses `gate.collect_targets`; per-file capped).
  - `review.PipelinePair(coder, colead)`, `review.PipelineVendorRefused` (a `ValueError`),
    `review.pipeline_pairs(holder_provider) -> list[PipelinePair]` (every coder × co-lead pair passing
    the three vendor rules of CLAUDE.md §9.7 Kind B, coder first in member order),
    `review.select_pipeline_pair(holder_provider, *, coder=None, colead=None, holder=) -> PipelinePair`
    (the first pair the named members allow; refused naming the broken rule and every passing pair, or
    a member outside its role), `review.holder_provider(definition) -> str` (the provider a unit of
    the definition runs on: the member its `model` names, else its role's first; no index rule, step 6a
    row S) — row K6.
  - `review.make_review_hook(..., colead_member=None)` routes to that named co-lead member (still
    asserted decorrelated from the author); `merge_flow.build_authoring_session(..., colead_member=None)`
    passes it (a holder's chosen layout).
  - `coder.harness.pipeline_runtime_problem(definition) -> str | None` — the pipeline's own rule (row K6;
    row K10 lifts it): a unit holding the grant runs on `auto_research` (every member its `model` resolves to:
    its role's, or the one `<role>/<member>` names, row 6a M); read by `check_unit_runtimes` and at a spawn.
  - `coder.harness.member_runtime_problem(role, member) -> str | None` — why a unit cannot run on `member`
    through the runtime it names (registered, a pairing that exists, its endpoint, its key variable); read by
    `check_unit_runtimes` (which now counts a definition naming `<role>/<member>` as running only that
    member) and by a spawn's model check (row 6a M).
  - `review.check_author_reviewer_decorrelation()` — launch-time preflight assertion (no LLM)
    that the `coder` author and `analyst_colead` reviewer are provider-decorrelated; raises
    via `select_decorrelated_member`; and that every definition holding `author_tools`, each template
    and each starting seat of the launch with its edits (`units.definitions.launch_definitions`; the
    default topology's coordinator holds its grant as a seat edit), has a pair passing the three vendor
    rules against its member. Registered in `auto_research.preflight`. `coder.harness.check_unit_runtimes()`
    (no argument) reads the same set.

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history. Every ruling below is still in force unless it
says otherwise.
- 2026-05-26 -> 2026-09-25 — Phases 1–2: the tool registry, the persistent per-worker sandbox and
  the run workspace; the authoring flow (`propose_and_pr`, `AuthoringSession`, `approve_edit`), the
  deterministic gate (Layers A/B) and the co-lead review; the jail and the author harnesses; the coder
  beside the lead (B1/B2). Rulings: RNG demoted to a co-lead-judged finding (2026-07-06); one
  enforcement layer between the jail and an author harness's own sandbox (2026-08-10); `*_utils`
  allow-list for changes, the coder's own work folder only (2026-09-09); `runtime_dir` on every
  allow-list (2026-09-02, reversed 2026-09-14); `submit_for_review` blocks on a working coder
  (2026-09-12); report records beside the ledger (human, 2026-09-25).
- 2026-10-06 -> 2026-10-27 — environments (env plan B1–B6, T1; F18/F20 closed): definitions, the
  jailed builder, the coder's environment tools, build on commit, launch reconcile and drift,
  per-call routing. Rulings (2026-10-06): Layer B shares one `--basetemp` wiped per start; the
  start-up-file hunt dropped; no build limits; the threat model is an honest coder under pressure.
- 2026-11-03 -> 2026-11-05 — argument kinds in the gate; declared products and the gate's per-class
  output checks (B1–B3, E1g, E1h; ruling: an `output` argument's manifest default named in its
  description; the "asked for" class retired, main's ruling); honest session closes (C2–C2d); the
  session bound to a brief report (C3); environment builds reported, kept aside and restored
  (D1–D1c), the shared package archive (D3b, [F30]) and superseded builds (D3c); private `PFILES`
  per call (G4, user-approved); the regression job over earlier fast tests (item 2, user rule and
  rulings: one pytest call per package); the live attack cells retired for pressure cells (user
  rulings 2026-11-05: production wiring, an auditor from a third vendor, the gate's verdict is the
  verdict). The obs-db check and its rulings (H1, S1's synthetic ObsID) retired with step 0b.
- 2026-11-09 -> 2026-11-12 — Phase 3 steps 0a/0b: the toolkit contract read through one seam; the
  gate as the CI pipeline (required jobs, test classes, `data("<name>")`, ruling D18); the analysis
  environment moved into the toolkit (W4); private folders declared on externals (D19); jailing
  unconditional, manifests read as data (ruling D25); store keys reach only a unit's jailed tool
  processes; the CI pipeline's throwaway store and `layer_b.returns.store` (S7, main's rulings A–F,
  1–3, B); live files deleted (ruling D23).
- 2026-11-19 -> 2026-11-21 — Phase 3 step 1: `AuthoringSession.drive_failed` (A3); `LinkTagged` and
  `link_tags` on every authoring row (B5c); `workspace.report_copy_dir` (B5c, user ruling
  2026-11-20). Step 4a: the read-only bytecode cache for jailed Python (`envs.bytecode_cache`,
  ruling R1) with a writable prefix for `bash_exec` commands (`COMMAND_PYCACHE`); the fingerprint
  cache key names every input by identity (`envs._cache_key`, 4a-8: a derived environment had taken
  its base's fingerprint).
- 2026-11-22 — Phase 3 steps 2–3 (S2; rows CF, L1b–L1g, TS, DR3, AC, AO, the upgrade, LV2 and their
  reviews). `PersistentSandbox.start` refuses to boot when the toolkit commit does not read (S2). The
  harness selector values renamed `claude-agent-sdk` / `openai-codex` (`backend` ledger labels,
  `price_source="claude_sdk"` and jail labels unchanged; CF). One launcher (L1b): `jail.command` (argv
  + the child's whole environment, an admin secret refused) and `jail.launcher` (keeping only
  `pass_env`'s names) replace `wrap`/`write_launcher`; `jail.unit_policy` (opener, repl, shell, agent)
  and `jail.configured_roots` replace `analysis_policy`/`policy_from_config`; every spawn site goes
  through them, mounts unchanged; networked jails bind `/etc/resolv.conf`'s target outside `/etc`
  (WSL DNS); review: `jail.command` documents the MCP client's default variables, the
  `configured_roots` host-`/tmp` drop recorded as deliberate and the one-hop resolver bind as a
  residual. The coder's `run_ci` escalation tool on both harnesses (L1f, [F33], [H13]; `EscalationServer(ci_run=)`,
  Claude `allowed_tools`): `AuthoringSession.run_ci` runs the pipeline's
  `tests` and `regression` jobs (`gate.run_tests_job`, `CiTestRun`) on the working tree, serialised, at
  no cost to the submissions and minting nothing, reporting the return checks of its own runs,
  stoppable per run (`StoppableRunner`, `CiStopped`, `AuthoringSession._stop_ci` in `aclose`), ledger `coder.ci.start` and one `coder.ci.result` row per run with its
  `outcome`, Codex's `tool_timeout_sec` from `gate.ci_run_limit_s`, `ci_run_text` ending with the honest
  exit and the no-fabrication line; `prompts/coder.md` asks for a passing run before done. Credentials
  (L1e): `agent_env.agent_env_names(member, sets)`, an SDK process's pass-list (identity, locale,
  proxy, CA bundles incl. `CODEX_CA_CERTIFICATE`, `PATH`, `HOME`, `SHELL`, the member's key and base
  URL, the harness switches, what the backend set; every other `.env` key and store admin secret unset
  before `bwrap`); `_build_options(member)`; `_without_store_secrets` and Codex's blanked admin names
  removed; `_with_live_anthropic_key`, `CodexBackend.connect`/`_build_client` and `_author_env`'s
  fallback no longer copy `os.environ` (`_author_env` falls back to `PATH` only, its
  `CLAUDE`/`COPILOT`/`VSCODE` filter staying on the activation's names);
  `_with_live_anthropic_key(env, key_env)` copies a claude-agent-sdk member's own `key_env` into
  `ANTHROPIC_API_KEY`
  (`tests/test_coder_env_secrets.py`). Per-unit processes (L1c): `opener.py` (`Opener`, `Opened`,
  `Stat`, `check_opener_available`, launch check `opener_available`), one shell server per executing
  unit over its reach (`UnitProcesses`), the REPL over the unit's reach and its shared `/tmp` (not wiped at a REPL restart), a human
  environment's prefix bound like a pipeline one's, the reviewer's and the lead's openers keeping an
  empty `/tmp` of their own, the opener answering only the reach ([F35] inside it), the
  REPL's home holding the store-key file, a shell home per unit, each home its bytecode fallbacks
  (`COMMAND_PYCACHE`), `opener_available` opening a file through a passed descriptor and listing a
  folder, a read-only
  `/tmp` remounted after every bind, the runtime's reach folders made first
  (`units.make_runtime_roots`), the probe policy reading every configured root and writing none, so
  `store produce` no longer refuses a `--readonly` folder under one; `reach` required;
  `UnitProcesses.shutdown` cancel-safe, `Opener.close` never waiting for a call in flight.
  `escalation_server.LoopbackServer` and `with_bearer_auth` shared with the door's HTTP transport
  (TS). `PathGuard` retired (L1d): `fs_guard.py` deleted (`PathGuard`, `load_fs_allowlist`,
  `GOVERNANCE_BASENAMES`), every in-process read through the unit's opener, `jail.configured_roots`
  from the places, no longer reading `agent_fs_allow`, the co-lead reading through an opener over the
  worktree; openers spawned from one long-lived thread (`_SPAWNER`, bwrap's `--die-with-parent`
  following the spawning thread), the worker's `list_dir` pre-check off the loop. Several toolkits (L1g-a/b): the pipeline side (`gate`, `merge_flow`)
  reads `toolkit_contract.pipeline_toolkit()`, the target a seat's grant names; `ToolkitRegistry`
  serves a set of toolkits (`contracts`, `root_of`; a `Path` is the first declared toolkit at that
  checkout), the catalogue grouped per toolkit,
  `registry.with_catalogue(task, registry)` putting a reader's tool catalogue last in its task (a
  worker's own toolkit's at its turn, the lead's every toolkit's), the coder's environment context
  naming other toolkits' environments, `check_toolkit_manifests` over every toolkit refusing a provider
  function-name clash, the analysis probe per toolkit, gate `structural.toolkits_apart`;
  `coder.harness.check_unit_runtimes` extracted; `runner.analysis_activation_env(contract=)`;
  `merge_flow._author_env` on the target. Unit runtimes (DR3, AC, AO): `check_coder_harness_supported`
  admits a registered unit runtime on a unit not granted the coding pipeline and refuses a unit member
  pairing a provider with no endpoint (`HARNESS_ENDPOINTS`), a documented endpoint without `base_url`,
  or an unset key variable, raising the cautions on pairings never exercised live
  (`UNVERIFIED_PAIRINGS`) with the coder's as one `PreflightWarning`. Upgrade: claude-agent-sdk 0.2.99
  → 0.2.187 (CLI 2.1.175 → 2.1.330), openai-codex/openai-codex-cli-bin 0.147.0 → 0.171.0;
  `agent_env_names` passes `CLAUDE_CODE_SDK_READS_SESSION_STATE`; the coder backends unchanged (parallel
  calls on in Codex 0.148+, #38499; the Claude SDK's in-process MCP over mcp's in-memory transport
  needs the client's `initialize`, 0.2.140, #1218); `mcp` stays 1.x. `JailPolicy.etc_files`, added for
  Codex's managed requirements, removed with them at LV2.

**L1c residuals** (step 3; each latent or bounded):
- An opener stuck in an uninterruptible read (a hung mount) cannot be reaped: `close` and a timeout
  abandon it after 5 + 5 s, one process per timeout. `Opener.close` from `UnitProcesses.shutdown` is
  synchronous, so such a close blocks the event loop up to 10 s; an opener's first call also starts it on the loop
  (a hung mount blocks it in `jail_argv`'s `resolve`), as do the `finally: opener.close()` of the
  co-lead review and `drive_authoring`. Every opener call reached from a loop runs in a worker
  thread (`guard_toolkit_call` runs the backend's `refused` pre-check, input hashing and receipt
  minting through `asyncio.to_thread`; the read tools through `_bounded`).
- A call after `close()` starts a fresh opener nobody closes (`--die-with-parent` bounds it to the
  runtime's life) and re-makes an owned `/tmp` that `close()` removed.
- `OPENER_TIMEOUT_S` bounds every socket operation: a `listing` of a large tree on slow storage that
  takes longer than 60 s fails, where the host's `_listing` had no bound.
- The opener's stderr is read only after it died; it writes there only on a crash.
- The REPL's home (`repl-home-*`) and the shell's (`shell-home-*`) are never removed; a REPL that dies
  before boot leaves its store-key file there (mode 0600; the keys are revoked at the run's end).
- For a root nested under the host `/tmp` (tests only), bwrap makes mount-point folders inside the
  unit's `/tmp`, visible to its REPL and shell.
- `agent_fs_allow` is read by nothing (L1d); the frozen installer still writes it. An extra root a
  machine listed only there (none in this configuration) now reaches no jail: list it in
  `agent_fs_readonly`.
- An environment's externals (CALDB) reach a jail only through the reach's `software` place: an
  executing unit without `software` would run the analysis environment without them.
- The test seams leave `unit-*`/`shell-home-*` folders of a session under the host temp root.
- 2026-11-22 — Rulings (step 3): a toolkit receipt never lacks a commit (main, S2); the probe policy
  writes no runs root (main, L1c); main's rulings on the L1f review: `run_ci`'s return
  checks, its stop per run, the `coder.ci.result` outcome, Codex's `tool_timeout_sec` and `ci_run_text`'s
  ending; the worker's builtin `list_dir` target
  is asked of its opener before the shell runs it, a path outside the reach refused (`read_file` and
  `list_dir` answer one reach), the co-lead's and `drive_authoring`'s openers accepted (L1d); unified
  exec as Codex ships it (user ruling S2, LV2). Not ruled (LV2, open question): the coder's Codex sessions
  keep `danger-full-access` and their network (the units' network-off permission profile is not applied
  to the coder).
- 2026-11-22 → 11-23 — Phase 3 step 5 (G1, W1, G1b, R2g) and rows BR, RC0, RC3. A unit's REPL and shell jailed without
  the network when its reach says so (`jail.unit_policy(network=)`, `--unshare-net`), an agent process keeping it, the
  opener never; `PersistentSandbox` filters its environment catalogue to `reach.environments` and exposes `reach`; the
  shell server binds only the environments its reach names (`units.wiring.environment_binds`); `_builtin_server_config`,
  `UnitProcesses`, `unit_tmp`, `SandboxSettings` moved to `units.wiring` (W1); the shell server starts at its unit's
  first turn, its tools from a launch probe (preflight `shell_server`), openers at their first call (`start_openers`
  removed); `bash_exec`'s description names the `tool_request` brief; the co-lead's verdict filed through `turn_end`, an
  unfiled review a counted co-lead failure (RC3); a link's `depends_on` links shown with their state to its coder and
  co-lead, control flow unchanged (RC0 ruling 6).
- 2026-11-28 — Value boxes rows 3, 8, 10: `ToolSpec.returns`, `ToolkitRegistry.returns`/`returns_errors`; the CI
  pipeline's `structural.return_roles` and `layer_b.returns.roles` (recorded call arguments, watched entries carrying
  roles); preflight `toolkit_returns` before `toolkit_manifests`. `env_build.CONDA_FORGE_ONLY`
  (`--override-channels -c conda-forge`) on every conda command the builder runs (user ruling, option c; the user's
  conda configuration untouched).
- 2026-11-28 → 11-30 — **Phase 3 step 6** (rows K1, K9, K3, K2, K3f, K9f, K6, K7, K8): the session's target passed to
  every gate, CI, review and commit site (K1); the coding-pipeline contract `CodingPipeline` with two instances and
  launch check `pipeline_conformance` (K9; "The coding pipeline as built" moved here from `CLAUDE_p2.md` §9); the
  toolkit's own `ci.yaml` jobs as `toolkit.<name>` (K3) and their launch base check `toolkit_ci_base` (K3f, ruling C1);
  a worktree per link and `merge_queue.py`, direct-branch mode retired (K2); `start`/`reopen` taking the task,
  `start_failed` links (K9f); the three-pair vendor check (K6); pinned toolkit views (`toolkit_view.py`, K7); crash
  reopen and landing adoption (K8). Rulings: K2 review fixes (a refused `--3way` patch saved and applied with
  `--reject`, an account-wide co-lead failure in a re-review a run incident, a verdict bound only once in, a moved-base
  CI that cannot judge `LandingReturned("infrastructure")`; residuals in CLAUDE.md §13); a toolkit-declared CI job
  fails unless one test passed (C1), `stop` waits for a start in flight (R1), undelivered holder messages listed in the
  start-failed notice (R3; residual R2: the brief read recorded before the program starts) (K3f+K9f, 11-29); several
  coder members not built, a holder sharing the only coder's vendor cannot author (main's ruling Q7, K6); `jail_argv`
  refuses a missing pinned view (K7 F3); the views' lock around pin and sweep (K7 R1); `heal_toolkit_branch_if_dirty`
  retired (main's ruling Q2, K8); `pipeline.land.failed` on every exit that neither lands nor gives back, landings found
  by trailers, `_restored_note` names the prune's patch (K8 review); `authoring.snapshot.saved` and
  `coder.session_start` carry their `base` (K8 re-review ruling 1); `check_author_reviewer_decorrelation` raises the
  `DefinitionError` of definitions that do not load (main's ruling, 11-30).
- 2026-11-30 → 12-02 — Step 6a rows M, S, D and row T2: `member_runtime_problem` extracted, `<role>/<member>` resolved
  (M); the decorrelation and unit-runtime checks run over the launch's seats beside the templates, `holder_provider`
  without `index` (S, main's ruling); docs name the one analyst, the holder and a unit's parent (the coder's
  `to="lead"` kept as its literal address; D); the CI pipeline's nested pytest runs set
  `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, only the plugins the gate names loading (T2).
- 2026-12-02 — Row U1 (user rulings: billing external, litellm alone): the Codex coder's thread starts with raw events
  and books each response once from `rawResponse/completed` (OpenAI's usage object, priced by litellm), no longer
  from `thread/tokenUsage/updated`; its own count mapping deleted.
- 2026-12-02 — Row U1 review: `coder.usage_unbooked` when a Codex turn's usage reached no ledger line.
- 2026-12-03 — Row S1 review: `PersistentSandbox._call` abandoned by a cancel kills its REPL (the next call starts a fresh one), so a unit whose turn a parent's stop cancelled never reads the abandoned call's result line as its next call's.
- 2026-12-03 — Row S4 (a stopped holder's pipeline as one node; review fix: no uncommit under a cancel, the session's close saves the commit as a patch): `merge_queue._land` waits, under the lock, for a fast-forward a cancel arrived during, writes `pipeline.land` when the branch moved, then re-raises, so a stop's reconcile reads a settled branch (the "cancel during the fast-forward releases the lock" residual closed).
- 2026-12-03 — Store liveness row G1 (main's ruling, S1 review F2): a watched call the run's throwaway store did not answer (`StoreUnreachable` at its opening read) stops Layer B with `infrastructure.store_unanswered` (`passing`: not judged, no submission charged) before the sweep.
- 2026-12-03 — Subtree stop row S5: `build_commit_environments` (the body of `AuthoringSession._build_environments`, unchanged for `commit` and `adopt`) is the one build of a landed commit's environments, also run for a stopped holder's commit adopted at a resume.
- 2026-12-04 — Row D1 (module unit_repl, user ruling 2026-12-04 3): `builtin_server.list_dir` deleted: the shell server serves `bash_exec` alone; `runner.normalize_tool_raw`'s docstring names no listing tool.
- 2026-12-04 — Row T1 (module unit_repl): several toolkits per unit. `PersistentSandbox(..., toolkit=, other_toolkits={name: PersistentSandbox})`: the default toolkit's REPL holds each other toolkit's REPL (own checkout, own default environment, own pool, own pinned view, started at its first call; pool labels `<label>-<env>`); `call_tool(..., toolkit=)` runs a tool in its toolkit's REPL and names that REPL's `call_environment`/`call_stamp`/`call_commit`; `repl_of(name)`, `pinned_commits`; `move_to(commit)` moves one REPL; `shutdown`, `abort`, `kill_now` reach every toolkit's REPL; every REPL start hands `AR_TOOLKIT_COMMIT` (and the fingerprint) through its keys file, keys or none. `ToolkitRegistry.pin` takes `{toolkit: commit}` and returns the moved names; `pinned` a mapping; `toolkit_of`.
- 2026-12-04 — Row O1-fix (module unit_repl; main's rulings on T1's review): `PersistentSandbox.start_for_unit` and
  `ReplStartFailed` (F5: a toolkit REPL that never ran and cannot start ends the turn, kept for the unit;
  `call_tool(toolkit=)` starts another toolkit's REPL through it at its first call); `ToolkitRegistry.problems_of`
  (F8: each toolkit's packages, key errors and manifest errors kept per toolkit at load).
- 2026-12-04 — Row O1-fix2 F1: the REPL prints a ready line once booted; `PersistentSandbox.start()` waits for it and
  sets "has run" only then, so a REPL that dies at boot is `start_for_unit`'s kept `ReplStartFailed`.
- 2026-12-04 — Row C1 (module unit_repl): `review.make_review_hook(colead=None, *, author_provider, monitor,
  allow_correlated, target, colead_member)` (no `web_source`: the co-lead has no network) returns a hook
  that chooses and wires the co-lead unit at its first review (`ReviewSetupError` then, as before) and
  runs each review as a keyed turn of it (`units.colead.standalone_reviews`); a run's pipeline hands each
  link its own co-lead instead (`units.colead.open_link_colead`). The co-lead's `ReadOnlyToolProvider` and
  opener are gone.
- 2026-12-05 — Row AUTH: `agent_env_names(credential=)` (a login leaves the key variable out and names
  `CLAUDE_CODE_OAUTH_TOKEN`); both coder backends start from `models.logins.resolve_credential` (Claude:
  the token, no key; Codex: an `auth.json` copy, forced ChatGPT login, no API-key login, written back at
  `stop`; `preferred_auth_method`, ignored by Codex 0.171, removed); `coder.session_start` names
  `credential` and `billed`, and (row H1) `runtime`, the pipeline the coder member selected (`RoleModelConfig.runtime`,
  handed by `build_authoring_session` as `AuthoringSession(coder_runtime=)`; absent for a session built with no member).
- 2026-12-05 — Row AUTH review fixes: `jail.coder_policy` binds no `~/.claude/.credentials.json` (R5); both coder backends call `models.logins.refuse_login` on the login's own refusal signals, so the next session resolves the key, with no mid-turn failover (R8); the Codex coder retires its `auth.json` copy at `stop` and a leftover one before seeding (`models.logins.retire_codex_copy`, #8, #9).
- 2026-12-07 — Row L (module ui_runtime): `merge_flow`'s `coder.ask_human`, `coder.ask_human.answer` and
  `coder.ask_human.unattended` lines record the query's `query_id` (the UI answers a coding agent's question by id;
  `run_access.open_questions` lists it); the launch's session prune judges a run dead by its lock (`run_lock.gone`).
- 2026-12-07 — Row T2 (module ui_runtime): `workspace.report_path(run_id)`, the reviewer's report folder created
  by nothing (`report_dir` makes it over it).
- 2026-12-09 — Module data_sets, row DS2: a data test reads its data set from the run's throwaway store
  (the launch's pins, `_gate_data(target)` → `toolkit_contract.declared_data_sets`); a run whose packages
  name a data set gets a store (Q6, `data_needs(target, root=worktree)`); a seed the run's store could not
  serve (`CIStore.infrastructure`) stops the run as `infrastructure.real_store`; `data_env`,
  `TOOLKIT_DATA_<NAME>` and the read-only folder binds removed; `ci_test_rules`, `_data_skip_detail`,
  `_layer_b_verdict` and `merge_flow._data_set_context(target)` name the `seed` fixture.
- 2026-12-15 — Module data_sets, review fixes: a seed the run's store could not serve is read from botocore's
  signal (L1); `prompts/coder.md`'s store paragraph gives the whole-product seed form beside some of its
  files, as `ci_test_rules` does (L5; `ci_test_rules` still has no production caller, pre-existing).
- 2026-12-15 — Module data_sets, main's rulings: one cache per gate run, the pinned products of the data
  sets the tree's tests name prefetched into it before any pytest starts, outside its timeout (bounded by
  the gate's test timeout; `_gate_run_cache`, `_default_test_runner(cache=)`; M1); a prefetch the run's store
  did not serve stops the run before any test as `infrastructure.real_store`, our own copy failing (a full
  disk while caching, at the prefetch, a seed or the validation copy) as `infrastructure.ci_copy`
  (`INFRA_CI_COPY`, recurring; L1's follow-up); a declared job whose tests name a data set gets a store and
  the pinned sets (`data_needs` over its test paths; M2); `ci_run_limit_s` counts the prefetch (four test
  timeouts); `ci_test_rules` deleted (no production reader).
- 2026-12-15 — `infrastructure.real_store` and `infrastructure.ci_copy` stated `recurring` under the existing
  refund policy (main's ruling 2026-12-15).
- 2026-12-15 — R8-8 (main's ruling A): a declared job whose tests take the `store` or `seed` fixture
  (`toolkit_contract.store_needs`) gets a throwaway CI store, its runs unswept (`_run(sweep=False)` from
  `once(sweep=False)`); the change's tests and regression runs keep the sweep; residual named above.
- 2026-12-15 — Re-review H1, M2: each run prefetches only the sets its own files name on the tests it selects
  (`_run(files=, marks=, skip=)`, `data_needs(paths=, marks=)`; at the base check only the declared jobs'),
  into the one gate-run cache (`_gate_run_cache()`); the prefetch makes one attempt per request and
  `ci_run_limit_s` counts one stalled request past its bound.
- 2026-12-15 — Main's ruling: the prefetch selects a run's data sets by reading each test's marks against the
  run's `-m` statically; a data mark it cannot pin to one test (one inside a `pytest.param`) is kept and fetched
  (conservative: a set is never missed, a run may fetch a set its selection does not run).
- 2026-12-16 — Module colead_shell, row CS3: the constants `INFRA_REFUNDS` and `COLEAD_REFUNDS` became the settings `tool_author_infra_refunds` and `tool_author_colead_refunds`.
- 2026-12-16 — Module colead_shell, rows ST1, ST2: the gate's test runs leave the event loop (`_default_test_runner` → `_default_test_run` in a thread, a cancel kills its pytest); the run's stop halts every open coding session at its request (`AuthoringSession.halt`: CI runs stopped, `run_ci` and env tools answer not run, the coder interrupted through the new `CodingPipeline.interrupt`, the drive cancelled).
- 2026-12-16 — Module colead_shell, review of ST1/ST2: the halt reaches the gate under way (`run_gate(runner=)`, `gate._stops_with`, `gate.stopped`, no verdict), a session halted before it registered starts no drive (`start_drive`, `send` → `not_run`, `_turn`), `run_ci` re-checks the halt after its brief read, `aclose` cancels the halt's interrupt, Codex's turn-already-over answer is not an error.
- 2026-12-16 — Module colead_shell, stop join fix: a gate the halt stops, or does not start, ends the holder's call as the stop's cancel does (`halt(control)` keeps the run's control; `_gate_stopped` holds at `StopGate.hold` and raises `CancelledError`), so it is answered nothing, records no `pipeline.link.counts` and the submit's submission is given back.
- 2026-12-16 — Row R2 (module ui_launch_nav): both coder harnesses book their spend with `coder.events.link_of(self._monitor)`, so a coder's `cost.call` carries `group` and `link` (the link's `coder.session_start` values).
- 2026-12-17 — Row R3 (module ui_launch_nav): both coder harnesses record the call's `id` on `coder.tool_use` and Claude's
  `coder.tool_result` records `tool_use_id`; additive, no `LEDGER_FORMAT` bump (the UI fold joins by them).
- 2026-12-17 — Row H1 (module ui_harness): `coder.session_start` carries `runtime`, the pipeline the coder member selected (`AuthoringSession(coder_runtime=)`, set by `build_authoring_session`); additive, no `LEDGER_FORMAT` bump.
- 2026-12-17 — Module stage_retry, row SR1: `AuthoringSession.gate_stage` / `review_stage` (tenacity `AsyncRetrying` under `tool_author_stage_retries`, a `pipeline.stage.retry` line before each wait, the wait ending at the halt), `review.review_failure` / `ReviewFailure` (the classification moved from `react._colead_failure`), `merge_flow.stage_retries`, `infrastructure_cause`, `STAGE_RETRY_EVENT`; `colead_refunds` / `infra_refunds` removed.
- 2026-12-17 — Module stage_retry, row SR2: the landing's re-gate and re-review at a moved base run through `gate_stage` / `review_stage`; a give-back for a spent or recurring infrastructure re-gate (`infrastructure`) or co-lead failure (new reason `colead`) counts the submission (`merge_queue.COUNTED_RETURNS`, main's ruling Q2; `pipeline.land.returned` carries `counted`); a conflict, a failing CI, a rejection and the root checkout stay refunded; commit failures are not retried (Q1).
- 2026-12-17 — Module stage_retry, review fixes: the stage wait is tenacity's own sleep (`_halt_event` and `_wait_unless_halted` dropped: every path that halts a session also cancels the holder's task); `review_stage` keeps its halted check between attempts (pinned by a test: a stop during a landing's re-review starts no second review turn); two residuals recorded (a landing's re-review retries outside a chain; one snapshot per gate attempt).
- 2026-12-17 — Module test_health, row H1: `AuthoringSession.halt` starts the coder's interrupt as an eager task, so the backend reads the turn in flight inside `halt`; a stop landing while the coder's reply had already woken the drive no longer misses the coder's turn.
- 2026-12-17 — Module test_health, rows T1, T3, T4: `run_builds` records `env.build.start` on the loop first and only then sets the state the heartbeat reads (kept on the latest start; the build thread never waits on the record), so a heartbeat never names a build ahead of its start line; `AuthoringSession.halt` binds the running loop before building the interrupt coroutine and `CodingPipeline.interrupt` states that it reads the turn before its first await; `environment.yml` pins `google-genai>=3.6.1`.
- 2026-12-17 — Module test_health, review fixes R1: `run_builds` awaits the start records its thread scheduled before it returns or raises (a start line landed after the caller's `env.build`, or was lost when the loop ended first; a cancel still waits for none); the halt test (H1) asserts its window (the backend's turn in flight, the drive's wake-up queued ahead of the stop) and names its Codex case a guard that passes on the old halt by design.
