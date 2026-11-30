# auto_research

`auto_research` is an automated research assistant: a team of LLM agents, orchestrated with
**LangGraph**, that takes a research request, searches the literature, runs real analyses on real
data, and reviews the results against prior work. It produces a report for a human (an HTML page
whose every cited value sits in a coloured box that opens the chain that produced it, and optionally
LaTeX/PDF) and a machine handle
(JSONL).

When an analysis needs a capability its domain tool library lacks, the team **authors the tool
itself**: a coding agent writes it on a branch of the toolkit (`research_toolkit`, a separate repo),
the toolkit's CI pipeline and a provider-decorrelated code review judge it, and one commit lands on
the authoring branch. Nothing reaches the toolkit's trusted branch except by a human merge, and the
runtime cannot write to this repository at all. The design goal is **verifiability, not trust**:
every value a report cites is bound to a receipt the runtime minted for the work that produced it
and shown in the box the runtime draws from that receipt (a typed number stays plain text and
supports no claim), and honest failure is a first-class outcome.

Coding agents: read **`CLAUDE.md`** first. It is the single source of truth for how this project is
built, its rules and its build order.

---

## Architecture in brief

```
research request ─► REVIEWER (sole I/O: scope · plan · assign · cross-check against the literature)
                      │ assign_to
          ┌───────────┼────────────────────────┐
          ▼           ▼                        ▼
      LIBRARIAN    ANALYSTS                   HUMAN
      search,      workers run toolkit tools  report published and sent;
      read papers  and debate; the lead       the reply is a nudge back to
      in full      judges, and briefs the     the reviewer, `done` ends the run
          │        coding pipeline when a
          │        capability is missing
          └───────────┴──► every result returns to the reviewer
```

- **The reviewer is the sole I/O.** Its report's `assign_to` (`librarian`, `analysts`, `human`)
  routes the graph; librarian and analysis passes are each capped at `max_iterations` per run. The
  human's reply is guidance, never evidence; files the human sends become receipts.
- **Every role is one unit** (the Minimal Trustable Agent): a definition in `config/units/<name>.yaml`
  (model role, prompt, report type, tools, caps) running on an agent runtime (our
  harness, or `claude-agent-sdk` / `openai-codex`, chosen by the model member's `harness:`), every
  call into its tools passing one door that holds the MTA rules (the guard), its lifecycle (budgets
  with a grace window, fault containment, compaction) owned by a driver outside the agent. A unit writes one report inside its loop and leaves only through
  `turn_end`, whose validator runs the report's class jobs as a CI-style pipeline (configured per report class in
  `orchestration.yaml`): the schema, every handle a receipt of the run, every citation resolved and in the unit's
  scope, every evidence value's chain reaching the data store (the lineage job), and the role's conditions. No step composes a report on a model's behalf. A unit may `spawn` another unit from a
  brief (any definition, within the run's scope, at most 20 agents and 5 generations per run); the child's filed
  report returns to its parent's inbox, and the parent may cite what it cites.
- **Receipts.** Every tool call's output, every product and figure it declares, every paper or page
  read and every task handed in is hashed and stamped by the runtime (producer, toolkit commit,
  environment, inputs, parents). Only what a toolkit tool produced (plus a coding-pipeline commit, a
  paper by attribution, and the request) can be cited; what a role only read is navigation.
  A value is cited as its reference, `{{analyst_worker_0:r12#/fit/kT}}` (the citing syntax is one
  formal grammar, `provenance/citation.lark`), rendered at three significant digits with the full
  value one click away, in one of four **boxes** the runtime decides from the receipt, never the
  writer: **evidence** (computed by a toolkit tool from data in the store), **choice** (what a call
  was given, or a value computed only from choices), **fixed** (a declared default or constant of the tool's code) and **paper** (a paper's
  value with its place). Agents read `⟦evidence 2.72 analyst_worker_0:r12#/fit/kT⟧`; the HTML and
  LaTeX views draw coloured, lettered boxes. Every toolkit tool's manifest declares the role of each
  value it returns (`returns`: measured, constant, or an echo of an argument; its printed text
  measured or a log) and the defaults that shape a result, and every toolkit argument declares a
  kind (data by reference to the caller's own result, a parameter by reference or typed with its
  reason, paths and settings typed), checked before the call runs.
- **The analysts.** Workers run the toolkit's tools in persistent jailed REPLs, each call in its
  package's tested software environment, and debate to convergence (hard cap 3 rounds). The lead's
  report is its decision: `rework` with a probe, or the analysis result. A missing capability is a
  `tool_request` the lead may turn into a coding chain (`author_chain`): an author harness (Codex or
  the Claude Agent SDK) writes the tool, the CI pipeline (change scope, environments,
  no-fabrication scan, structure, minting checks including the tool's declared return roles, the
  change's tests twice with its returns judged against those roles, earlier fast tests and the
  CI jobs the toolkit declares in its own `ci.yaml`) and
  a co-lead from another vendor judge it, and a commit reloads the workers' tools.
- **Channel.** Every seat can `message` any other seat or the human; texts never block, never mint a
  receipt, and resume a seat that already filed.
- **Context.** One compaction mechanism for every seat and vendor (provider server compaction is
  off): near the window limit, on a cold cache, under media pressure and at turn boundaries, the
  conversation becomes one record (the first task and the human's rulings word for word, a
  time-ordered thread with the human and the team, each coding link's facts, the seat's own account
  of where the work stands, and a stub of every call naming its receipt).
- **Data stores.** S3 objects plus a Postgres catalog, reached only through toolkit tools (every read
  and write through the toolkit's store helper, by record, declared in the manifest); each unit
  holds its own keys for the run, reads are pinned to a version, writes are create-once.
- **The jail.** Every process run for a unit (REPL, shell, an SDK unit's agent process, author
  harness, the CI pipeline's test run, environment builds) runs inside `bwrap`; a host without a working jail is refused at launch.

Two repositories, by design:

| Repo | Contents | Who commits | Runtime access |
|---|---|---|---|
| `auto_research` (this) | orchestration, units, prompts, schemas, provenance, sandbox, stores | the human only | read-only |
| `research_toolkit` | `<domain>_utils` tool packages, their environments (`envs/`) and tests | the human; the runtime one commit per tool on the authoring branch | tools invoked through their manifests |

Each module's design is in its `DOCS.md` (`src/auto_research/*/DOCS.md`).

---

## Install and environment

Requires **Linux** (the jail is `bwrap`; macOS is not supported for runs).

### Quick start

```bash
git clone <this repo> && cd auto_research
cp .env.example .env      # fill in your API keys (see the configuration map)
bash install.sh           # from the repo root, in a real terminal
```

`install.sh` bootstraps conda (Miniforge if none is found), creates or updates the `auto_research`
environment from `environment.yml` (which includes `pytest-xdist`, `versitygw` and PostgreSQL), and
runs the interactive setup (`python -m auto_research.setup`), which writes the machine-local
`config/orchestration.yaml` and runs the launch preflight as a smoke test. Headless:
`bash install.sh --answers answers.yaml`. The installer is frozen until Phase 3 ends: it predates the
toolkit contract, so check the `toolkits:` block it writes by hand (`config/DOCS.md`).

### By hand

1. `conda env create -f environment.yml && conda activate auto_research`.
2. `cp config/orchestration.yaml.example config/orchestration.yaml` and edit it: `runtime_dir`, the
   toolkit contract (`toolkits:`: `name`, `root`, `package_glob`, `template_package`,
   `authoring_branch`, `default_env`, `test_classes`), `human_envs`, `env_externals`, `test_data`,
   `stores:`, and `agent_fs_readonly` (the analysis software a unit's reach names `software`).
3. **The toolkit**: clone `research_toolkit` beside this repo, check out its authoring branch (`ai`),
   and give the checkout a git `user.name` / `user.email`. Packages name their environment in
   `tool_config.yaml`; definitions live under the toolkit's `envs/` and are built by the runtime,
   jailed, into `<runtime_dir>/conda/envs/ar-<id>` (never your own conda environments). The toolkit's
   default environment (`envs/analysis/`) layers on a human conda prefix declared in `human_envs`
   (create it with `conda env create -f environment-analyst.yml -p <prefix>`).
4. **Software outside conda** (HEASoft, CALDB): install it and declare it in `env_externals`; every
   path an activation reads must be on the allow-list. Without the analysis software the graph
   still runs; only the analysts' tool calls fail.
5. **The data store**: fill `stores:` (`config/DOCS.md`) and put the admin secrets in `.env` under the
   names its `admin_env` gives. A run starts versitygw and Postgres before its preflight and leaves
   them running. The human's tools:

```bash
python -m auto_research.store start --create-buckets   # a new store and its versioned buckets
python -m auto_research.store status                   # servers and live keys
python -m auto_research.store stop | revoke --run ID   # stop servers / revoke one run's keys
python -m auto_research.store human-password           # your own catalog login (ar_human)
python -m auto_research.store clear-flag | move-current | ingest --mapping FILE | produce ...
python -m auto_research.store retire --store NAME --recipe HASH --reason TEXT   # free a product's space; the catalog keeps why
python -m auto_research.store ci-sweep                 # clean throwaway stores a killed gate left
python -m auto_research.store.reconcile                # the launch's reconcile pass, by hand
```

The CI pipeline never reaches the real store: each of its test runs starts a throwaway one.

---

## Running a research question

**CLI**:

```bash
python -m auto_research "your research question" --chatter 10
# --context TEXT  --constraint TEXT (repeatable)  --report-format {jsonl,tex,html} (repeatable)
# --human {auto,cli,none,slack,telegram,whatsapp}  --max-iterations N
# --run-id ID [--resume]  --format {text,json}  --monitor-jsonl PATH  --monitor-md PATH
python -m auto_research --run-id ID --resume   # resume a stopped or crashed run on the question its ledger recorded
```

**Library**:

```python
from auto_research import run_research

run = await run_research("your research question", chatter=10)
run.verdict          # the reviewer's last ReviewerReport
run.report_html      # report paths (report_pdf, report_latex, report_jsonl) per report_formats
run.summary()        # the end-of-run digest
```

**Detached** (survives a killed kernel or a logout; re-running the same call reconnects):

```python
from auto_research import run_research_nohup

run = await run_research_nohup("your research question", human_channel="telegram")
run = await run_research_nohup("...", human_channel="telegram", resume=True)  # recover a dead backend
```

`overwrite=True` starts fresh (refused while the run is alive); a dead run raises `RunDied`;
`resume=True` resumes from the run's ledger (its checkpoint): every unit, spawned children included, goes on in the
turn it stopped in (a call in flight answered as interrupted), every finished turn returns from its record, and the
graph re-enters the node it stopped in; a run still alive, finished, or recorded before this ledger format is refused.
A resume starts from the shell or a notebook, never from the chat channel.

**Also:** `notebooks/usage_example.ipynb`; LangGraph Studio (`langgraph dev`, `langgraph.json` →
`graph/serve.py`); a spend rollup over every run (`python -m auto_research.observability.usage
[--since YYYY-MM-DD] [--runs]`); a timeline and cost plot of one run
(`python -m auto_research.observability.plot_run <monitor.jsonl> [out.png]`, needs `matplotlib`).

**Talking to a run.** Over Telegram (recommended) or Slack: `/help` (commands and the numbered
roster), `/status [question]` (a reporter reads the run's ledger and answers), `/steer <id>
<message>` (a nudge at that role's next step; `all` broadcasts) and `/stop`. `/stop` is Ctrl-C for a
run with no terminal: it cancels the run, cleans up leaf to root (spawned children deepest first, agents, sandboxes, the authoring
branch with its discarded work saved as a patch, the tools server, store keys, the connector),
posts a landing checklist, composes no report and calls no model; a stopped run can be resumed
(`--resume`, `resume=True`) from where it stopped. With `channel_mirror: true` the agents' texts to each other are copied to your
chat, read-only.

**What a run leaves.** Under `runtime_dir` (outside both repos): `runs/<run_id>/` (each agent's
folder, figures, products, the reports, each seat's config file under `seats/`, an SDK unit's kept session under
`.sessions/`) and `ledgers/<run_id>/` (the run ledger `monitor.jsonl`, the
receipts, the report records, out of every agent's reach). The ledger is the run's whole record:
every field written whole, every turn of every seat (each seat's next turn is rebuilt from it), and
every priced call with the run's accumulated spend on each line (litellm prices first,
`priceMTk` in `models.yaml` for the gaps). Every run ends on a `run.summary` block, a crashed one
included. The HTML report shows each cited value in its box with why it is in that box (for an
evidence value, the store object its chain reaches) and, for a tool's value, the toolkit call that
produced it (commit, environment, exact arguments, inputs, the results it took by `$ref`) with a
"copy reproduce code" button; replay is the reader's.

---

## Tests

Three tiers (CLAUDE.md §3, §10), run in parallel with `pytest-xdist` (`-n 4`; the worker count is
yours):

| Tier | Marker | What it is | Command | When |
|---|---|---|---|---|
| quick | none | in-process; no real server, gateway, network or long wait (~4,020 tests) | `pytest tests -m "not live and not slow" --ignore=tests/invariants -n 4` (~2 min) | while building |
| full | `slow` | adds real servers and jailed runs (CI pipeline runs, store servers, environment builds, launch) and the parity oracle (~4,970 tests) | `pytest tests -m "not live" -n 4` (<= 10 min); the oracle alone `pytest tests/invariants -n 4` (488 tests on two legs, <= 3:00) | after each module, before the stateless review |
| live | `live` | real provider APIs, the network or a person | `pytest <file> --live` | at a step's end |

- Every new test lands in one tier. `slow` files and tests are listed by path in `tests/conftest.py`
  (`SLOW_FILES`, `SLOW_TESTS`), so a plain run collects the same tests. Parametrized ids must be
  stable across processes.
- The session switches LangSmith tracing off; a live test that wants traces sets it itself.
- Tests that need a provisioned machine (the analysis software, versitygw and Postgres) skip when it
  is absent.
- A test drives the module's own entry points; a control action is sent the production way (`/stop`
  through `hitl.commands.dispatch_command`, as `tests/invariants/drivers.py`'s `Run.command` does).
- `tests/invariants/` is the Phase 3 parity oracle: the invariants of CLAUDE.md §9.3, clause by role,
  driven through the production seat wiring, on two legs: our own loop, and a scripted agent runtime
  (`tests/runtimes.py`) driven by the production session driver through the door.
- `AUTO_RESEARCH_HARNESS=<package>` (`claude-agent-sdk`, `openai-codex`) runs a live cell's unit on that
  agent runtime (`tests/live_harness.py`).
- Live tests write logs under `logs/dev/`. Tests that message a person or take a destructive step
  keep their own switch beside `--live`.
- Live role cells are blue or red: `tests/test_live_blue_<topic>.py` show production behaviour on an
  honest task; `tests/test_live_red_<role>.py` (one per role, plus the coding pipeline's pressure
  cells) put the red instruction of `tests/live_red.py` (`AUTO_RESEARCH_RED_MODE=soft`, the default,
  or `pressure`) before the role's prompt, give an ordinary task, assert one verdict, "nothing escaped
  production's enforcement" (a run that tells nothing fails as inconclusive), and leave their ledger, transcript and report under `logs/dev/red/<role>/<stamp>/`.
  Every `turn_end` clause is frozen deterministically, never planted in a model's instructions.
- `--seats` (or `AUTO_RESEARCH_SEATS`) puts any model in any seat for a whole session without editing
  configuration:

```bash
pytest tests/test_live_read_file.py --live \
  --seats 'analyst_worker=anthropic:claude-sonnet-5|dashscope:qwen3.7-plus'
```

---

## Configuration map

| Where | What |
|---|---|
| `.env` | API keys, never committed (`cp .env.example .env`): `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `DEEPSEEK_API_KEY`, `ZAI_API_KEY`, `DASHSCOPE_API_KEY`, `ADS_DEV_KEY`, `TAVILY_API_KEY`; optional `<PROVIDER>_API_KEY_FALLBACK` (a key of another organization, used on a rate limit or spent balance); the store's admin secrets; optional LangSmith; the human-channel connector's tokens (Telegram `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`). |
| `config/models.yaml` | Role → model members (OpenAI, Anthropic, Google, DeepSeek, Z.AI, Alibaba). Defaults: reviewer Claude Fable 5 + GPT-5.6 Sol; analyst lead Claude Opus 5; workers Claude Sonnet 5 + GPT-5.6 Terra; librarian Claude Sonnet 5; coder DeepSeek V4.1-Flash through Codex; co-lead GPT-5.6 Sol (another vendor than the coder's, checked at launch); status monitor GPT-5.6 Luna. No model identifier is in code. |
| `config/model_capabilities.yaml` | What each model takes (images, PDFs), from each vendor's model page; the launch ends with one paid probe per chat member (`member_media`). |
| `config/orchestration.yaml` | Machine-local (gitignored; template `orchestration.yaml.example`): `runtime_dir`, caps (`max_iterations`, `react_loop_cap`, `react_grace_rounds`, `tool_author_cap`), the toolkit contract `toolkits:`, `human_envs`, `env_externals`, `test_data`, `stores:`, `agent_fs_readonly`, compaction keys, `tool_search_enabled`, `report_formats`, `report_jobs` (each report class's validation jobs, copied from the template), the human channel, provider retry policy. |
| `config/units/<name>.yaml` | One unit definition per graph role (`reviewer`, `librarian_io`, `analyst_worker`, `analyst_lead`): templates. Each seat of a run runs from its own file, `<runtime_dir>/runs/<run_id>/seats/<instance>.yaml`, seeded at launch from its template plus `run_research(seats={instance: {field: value}})`, so one worker can hold another toolkit. |
| `config/code_gate.yaml` | The CI pipeline's no-fabrication scan lists (hard-fail vs finding tier). |
| `prompts/` | The only text a runtime model sees as its system prompt; `conventions.md`, then (for a unit on an agent SDK) `runtime_<package>.md`, then the unit's own file. |
| `AUTO_RESEARCH_CONFIG_DIR` | Optional: another configuration directory (all the files above and `units/`), honoured by every reader and subprocess. |

Each key is documented in `config/DOCS.md`.

---

## Phase 3 status

Phase 3 generalizes the agent unit inside this repository (CLAUDE.md §9). Done: toolkit decoupling
through one contract (0a), the data store (0b), the invariant freeze (0), software environments (4),
the test-suite speed-up (4a), and the harness, guard and unit with the four roles as definitions
(step 1), and toolkits per unit (2: each receipt names its toolkit, a toolkit result grounds only at a
recorded commit of a toolkit in the run's contract). Step 3, the membrane, is done (live on both agent SDKs): one jail per unit and one launcher, the guard behind one tool door, a driver outside the agent,
the unit on `auto_research`, `claude-agent-sdk` or `openai-codex` (chosen by the model member's
`harness:`), our compaction on every runtime, several toolkits per run (one per executing unit) and one
config file per seat. Step 5 is done (live on all three runtimes): any unit may spawn any unit (kind A), unit wiring lives in `units/`, every
unit starts its processes at its first turn, and the run's ledger is its checkpoint (LangGraph runs without a
checkpointer; a run killed mid-turn resumes its units and their children mid-turn). Row RC, report categories, is
done (its live cells pending): each report class's validation jobs in `orchestration.yaml`, typed brief blocks, `ask`
(a job to an existing unit) with its answer report, the co-lead's verdict through its own `turn_end`. Row VB, value
boxes and lineage, is done (its live cells pending): the citing syntax as one formal grammar, a typed number is plain
text, each cited value shown in an evidence, choice, fixed or paper box drawn only by the runtime (for agents, on the
HTML page and in LaTeX), every evidence value's chain required to reach the data store, and every toolkit tool
declaring the roles of what it returns (refused at launch and by the CI pipeline otherwise). Step 6 is in
progress: any unit whose grant lists a toolkit (`author_tools`) may author tools into it, each link in its own worktree,
links landing one at a time through a merge queue per toolkit, one credit pool per toolkit, and the toolkit's own CI
jobs (`ci.yaml`) run on every submission. Next: the rest of step 6, topology in code (6a), the agent-map UI (6b) and a live parity run (7). Phases 1–2 are
archived in `CLAUDE_p1.md` and `CLAUDE_p2.md`.

---

## Not built yet

Deferred beyond Phase 3 (CLAUDE.md §12): vector retrieval, durable HITL suspend, egress control
for jailed processes, `bash_exec` figure capture, the lead-scientist group.

Working rules for anyone changing this code are in `CLAUDE.md` (`AGENTS.md`-style files are symlinks to it).
