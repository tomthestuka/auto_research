# auto_research: the guide

The full manual: how the system works, what it needs, how to install, configure and run it, and how to read
what a run leaves. The [README](../README.md) is the short tour.

---

## How it works

```
research question ─► REVIEWER (the root: scope · plan · brief its children · cross-check against the literature)
                       │ spawn · rebrief · wait_for_reply (inside its turn)
           ┌───────────┴────────────┐
           ▼                        ▼
       LIBRARIAN               COORDINATING ANALYST ─ spawn · rebrief ─► ANALYSTS
       search, read papers     cuts its brief into tasks,              run toolkit tools
       and pages in full       weighs their reports, briefs            in jailed sessions
           │                   the coding pipeline when a
           │                   capability is missing
           └───────────┴──► each child's report returns to its parent
                       │
 the reviewer's report ─► published and sent to YOU ─► your reply is a nudge for its next turn; `done` ends the run
```

- **The run's team is a topology** of starting seats (`run_research(topology=…)`): by default the
  reviewer at the root, the librarian and a coordinating analyst under it. No agent routes by turns:
  each hands its children their work inside its own turn, and a router runs the root's turns and
  the edge to you. Another team is written in code or a file: `run_research(question,
  topology=reviewer_only())` (`auto_research.schemas.topology`) starts the reviewer alone, which spawns
  the librarians and analysts it needs as it goes.
- **The reviewer** scopes your question, briefs the librarian and the coordinating analyst (and
  spawns more agents when the plan needs them), and cross-checks results against the literature, re-running a toolkit tool on the stored data when
  a value is in doubt.
  Its report goes to you; your replies are guidance, never evidence; files you send become receipts.
- **The librarian** searches (NASA ADS, arXiv, the web) and reads papers and pages in full, then
  files a literature report; it can also run the toolkit's tools to check the stored data against what
  the papers say.
- **The analysts.** One analyst definition: an analyst runs its toolkits' tools (a unit may
  hold several toolkits) in persistent, jailed Python sessions, each call in its package's tested software environment; the
  coordinating analyst cuts its brief into tasks, spawns analysts on them, weighs their reports and
  re-briefs where the evidence is thin (each child takes at most `max_briefs` briefs). A missing
  capability becomes a brief to the coding pipeline (below); a new tool is available to the analysts
  on its toolkit as soon as it is committed.
- **Every agent is one kind of unit.** Each role is a definition in `config/units/<name>.yaml`
  (model, prompt, report type, tools, what it may read and write, what it may spawn). A unit writes
  one report while it works and can leave only by filing it through a validator: every handle must
  be a receipt of this run, every citation must resolve and lie within what that unit may cite, and
  every evidence value must trace back to the data store. Nothing composes a report on an agent's
  behalf; an agent that runs out of budget without filing ends as a recorded failure.
- **Agents talk** through a quick channel (`message` any other agent or you), can ask another agent
  a question as a job, and can spawn a helper agent from a brief (at most 20 agents and 5
  generations per run, within the run's permissions). A child's report returns to its parent, who
  may then cite what it cites. A parent can stop a stalled child together with all the work under
  it (asked to confirm when work is still running); what the child already reported stays citable,
  and a stopped agent stays stopped when the run resumes.
- **Agent runtimes.** A unit runs on our own loop or on an agent SDK (`claude-agent-sdk`,
  `openai-codex`), chosen per model in `config/models.yaml` (`harness:`). Whatever the runtime, every
  call into our tools passes the same checks, and the agent's process runs inside a `bwrap` jail
  that limits the files, processes and network it can reach.
- **Context.** Long runs are compacted by one mechanism for every model and runtime: the
  conversation becomes one bounded record that keeps the first task and your words verbatim, the
  recent thread with the team, each finished coding attempt as one line of facts, the agent's own
  account of where the work stands, and an index of its tool calls, each naming the receipt that
  opens it (the oldest, past a set number, folded into a count). `view_receipt` shows a result's arguments and its
  provenance: the newest calls of its chain (older ones folded into a line naming where to continue), then the calls
  it started from (past a limit, a count); both limits are settings in `config/orchestration.yaml`.

### The coding pipeline

A coding agent (Codex or the Claude Agent SDK) writes the tool in its own git worktree of the
toolkit. Before anything lands, the toolkit's CI pipeline checks the change's scope, its software
environments, a no-fabrication scan, the tool's structure and declared return values, the change's
tests (run twice) and the earlier fast tests, and runs the CI jobs the toolkit declares in its own
`ci.yaml`. A co-lead from a different model vendor than the coder then reviews it, with a shell of its own
over the submitted code (no network, a throwaway test store) to run its tests and try the tool. Only a change
that passes both is committed, one commit per tool, on the authoring branch. The runtime never
reaches the toolkit's trusted branch: you review the authoring branch and merge it yourself. By default the
coordinating analyst may start coding work; any unit whose grant names a toolkit (`author_tools`) may too. Each run
has a credit budget per toolkit (`tool_author_cap`), and parallel links land one at a time.

### Two repositories

| Repository | Contents | Who commits | What a run may do |
|---|---|---|---|
| `auto_research` (this one) | orchestration, units, prompts, schemas, provenance, sandbox, store client | you only | nothing (read by no agent) |
| `research_toolkit` | `<domain>_utils` tool packages, their software environments (`envs/`), tests, `ci.yaml` | you; the runtime one commit per tool on the authoring branch | call its tools; add tools through the coding pipeline |

---

## Requirements

- **Linux** with **bubblewrap** (`bwrap` on `PATH`) and `/usr/bin/python3`. Runs are refused on a
  host without a working jail; macOS is not supported.
- **conda** (the installer fetches Miniforge if none is found). Everything else the orchestration
  needs, including versitygw and PostgreSQL for the data store, comes from `environment.yml`.
- **API keys** for the model providers your `config/models.yaml` names, plus `ADS_DEV_KEY` (NASA
  ADS) and `TAVILY_API_KEY` (web search), which every run needs.
- **Optional: your own subscriptions.** An Anthropic model on `claude-agent-sdk` and an OpenAI model on
  `openai-codex` sign in with your own subscription first (`CLAUDE_CODE_OAUTH_TOKEN` from `claude setup-token`;
  `CODEX_HOME=<runtime_dir>/logins/openai-codex codex login --device-auth`), then your API keys; when the
  subscription refuses a request, the run moves to the keys. The login is your own subscription, for your own runs,
  never offered to others.
- **The toolkit**: a checkout of `research_toolkit` (or your own toolkit following the same
  contract).
- **Analysis software** your toolkit's environments use outside conda (for X-ray work: HEASoft and
  CALDB). Without it a run still runs; only the analysts' tool calls fail.
- **Optional:** `lualatex` for the PDF report; `poppler-utils` (`pdftoppm`) when a paper-reading
  unit runs on `claude-agent-sdk` (the launch refuses without it); `/usr/bin/unshare` for a
  network-less unit on `claude-agent-sdk`; a Telegram bot (or Slack app) to talk to a run from your
  phone.

---

## Install

### Quick start

```bash
git clone <this repo> && cd auto_research
cp .env.example .env      # fill in your API keys (see Configuration)
bash install.sh           # from the repository root, in a real terminal
```

`install.sh` bootstraps conda, creates or updates the `auto_research` environment from
`environment.yml`, and runs the interactive setup (`python -m auto_research.setup`), which writes
the machine-local `config/orchestration.yaml` and runs the launch checks as a smoke test. Headless:
`bash install.sh --answers answers.yaml` (also `--skip-envs`, `--skip-preflight`).

**After installing, check `config/orchestration.yaml` by hand.** The installer does not yet fill in
the toolkit block: set `toolkits:` (at least `root`, the path of your toolkit checkout) yourself, as
described in `config/DOCS.md`. It also writes an `agent_fs_allow` list that nothing reads any more;
put extra read-only software folders under `agent_fs_readonly` instead.

### By hand

1. `conda env create -f environment.yml && conda activate auto_research`.
2. `cp config/orchestration.yaml.example config/orchestration.yaml` and edit it: `runtime_dir` (all
   run data, outside both repositories), the toolkit block `toolkits:` (`name`, `root`,
   `package_glob`, `template_package`, `authoring_branch`, `default_env`, `test_classes`),
   `human_envs`, `env_externals`, `stores:`, and `agent_fs_readonly` (the analysis software folders agents may
   read). Test data sets: the toolkit declares each one in its `ci.yaml` (`data_sets`, by bucket, kind and
   subject); every declared set must be in the store before a launch (store it with the toolkit's tools through
   `python -m auto_research.store produce`).
3. **The toolkit.** Clone `research_toolkit` beside this repository, check out its authoring branch
   (`ai`), and give the checkout a git `user.name` and `user.email`. The checkout must be clean at
   launch: every receipt records its commit. Each package names its environment in
   `tool_config.yaml`; environments are defined under the toolkit's `envs/` and built by the
   runtime, jailed, into `<runtime_dir>/conda/envs/ar-<name>`, never into your own conda
   environments. The default analysis environment (`envs/analysis/`) layers on a conda prefix of
   yours declared in `human_envs` (create it with `conda env create -f environment-analyst.yml -p
   <prefix>`), which runs use read-only.
4. **Software outside conda** (HEASoft, CALDB): install it and declare it in `env_externals`; every
   path its activation reads must be readable by the agents (`agent_fs_readonly`).
5. **The data store**: fill `stores:` and put the admin secrets in `.env` under the variable names
   its `admin_env` gives (next section).

---

## Configuration

| Where | What |
|---|---|
| `.env` | Never committed (`cp .env.example .env`). Provider keys: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `DEEPSEEK_API_KEY`, `ZAI_API_KEY`, `DASHSCOPE_API_KEY`; optional `<PROVIDER>_API_KEY_FALLBACK` (a key of another organization, used on a rate limit or spent balance; Anthropic and OpenAI). `ADS_DEV_KEY`, `TAVILY_API_KEY`. The data store's admin secrets. Optional LangSmith tracing. Your chat connector's tokens (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`; or `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_HUMAN_CHANNEL`). |
| `config/models.yaml` | Each role's models (below). No model identifier lives in code. |
| `config/model_capabilities.yaml` | What each model accepts (images, PDFs), from each vendor's model page. A model without an entry is refused at launch. |
| `config/orchestration.yaml` | Machine-local (gitignored; template `orchestration.yaml.example`): `runtime_dir`, caps (`max_briefs`, `react_loop_cap`, `max_agents`, `max_depth`, `tool_author_cap`), the toolkit block `toolkits:`, `human_envs`, `env_externals`, `stores:`, `agent_fs_readonly`, compaction and `view_receipt` settings, how long to wait for an agent SDK's own context-size reading (`runtime_context_usage_timeout_s`), `report_formats`, `report_jobs` (each report type's validation steps; keep the template's), the chat channel (`human_channel`, `channel_mirror`, `human_response_timeout_s`), provider retry policy. |
| `config/topology.yaml` | The default team (template `topology.yaml.example`): the starting seats, the root holding the human edge, each seat's definition, model member and edits, and an optional first brief. A run launched without a topology runs it. |
| `config/units/<name>.yaml` | One template per role: `reviewer`, `librarian_io`, `analyst` (and the run-only `overseer`, one in every run, and `colead`, one per coding link). Each agent of a run runs from its own copy, `<runtime_dir>/runs/<run_id>/seats/<instance>.yaml`, written at launch from its template plus its seat's edits in the run's topology (`run_research(topology=…)`, or `--topology FILE`), or at spawn from the template and its parent's choices, so, for example, one analyst can use another toolkit. |
| `config/code_gate.yaml` | The coding pipeline's no-fabrication scan lists. |
| `prompts/` | The only text a model sees as its instructions: `conventions.md`, then (for an agent on an SDK) `runtime_<package>.md`, then the role's own file. |
| `AUTO_RESEARCH_CONFIG_DIR` | Optional: use another configuration directory (all the files above and `units/`), for example to try other models in the seats without editing this one. |

Every key is documented in `config/DOCS.md`.

---

## The data store

Science data lives in a store: S3 objects plus a Postgres catalog. Agents reach it only through
toolkit tools; each agent gets its own keys for the run (every analyst may write; the reviewer
and the librarian only read),
every read is pinned to a version, and every write is create-once and named by the recipe that made
it. A run starts the local servers (versitygw and Postgres) before its launch checks, revokes the
keys of dead runs, reconciles the catalog with the files, and leaves the servers running. The
store's state folder must be on a file system that takes user extended attributes.

Your own tools, acting as your own catalog login:

```bash
python -m auto_research.store start --create-buckets     # start a new store and create its versioned buckets
python -m auto_research.store status                     # each server serving or not, and the keys runs hold
python -m auto_research.store stop                       # stop the servers (refused while a run holds keys, unless --force)
python -m auto_research.store revoke --run ID            # revoke one run's keys
python -m auto_research.store human-password --store S   # set your catalog password
python -m auto_research.store ingest --store S --mapping FILE [--check]   # store files already on disk
python -m auto_research.store clear-flag --store S --recipe H --flag F --reason TEXT
python -m auto_research.store move-current --store S --bucket B --kind K --subject X --recipe H --reason TEXT
python -m auto_research.store retire --store S --recipe H --reason TEXT    # free a product's space; the catalog keeps why
python -m auto_research.store produce --store S --unit U --env E -- COMMAND ...   # run one command as a producer
python -m auto_research.store ci-sweep                   # clean throwaway stores a killed CI run left
python -m auto_research.store.reconcile                  # the launch's reconcile pass, by hand
```

**When the disk fills up.** The reviewer can free space too: it sees the store's free space and each product's size
(`store_space`) and retires products no unfinished run needs (`retire_product`), giving a reason. Each retirement is
listed in its report to you. A product the reviewer retired can be made again by the tool that made it (a
re-download may not match the old bytes exactly); one you retire stays retired. A tool call that would store data is
refused when the store's disk has less than `store_min_free_gib` free (default 10), naming the reviewers who can
retire.

The runtime marks products it cannot vouch for (`failed`, `synthetic`, `undeclared_write`,
`unverified`); every product made from one carries the flag, and only you can clear it. The coding
pipeline never touches the real store: each of its test runs gets a throwaway one.

---

## Running a research question

**Command line:**

```bash
python -m auto_research "your research question"
# --context TEXT   --constraint TEXT (repeatable)   --report-format {jsonl,tex,html} (repeatable)
# --human {auto,ui,cli,none,slack,telegram}   --topology FILE   --chatter 1..10
# --run-id ID   --format {text,json}   --monitor-jsonl PATH   --monitor-md PATH
python -m auto_research --run-id ID --resume   # resume a stopped or crashed run on its recorded question
python -m auto_research --check FILE.json      # check a request and topology as the launch would, no model call
```

`--human auto` (the default) uses the terminal when it is interactive, else the configured
connector; `ui` takes answers from the browser only (below); `none` runs without a human. `--topology FILE` runs another team (a YAML or JSON topology; default
`config/topology.yaml`); a resume runs the team its launch recorded.

**Python:**

```python
from auto_research import run_research

run = await run_research("your research question", chatter=10)
run.verdict          # the root's last report (the reviewer's, in the default team)
run.report_html      # report paths (also report_pdf, report_latex, report_jsonl) per report_formats
run.summary()        # the end-of-run digest
```

**Detached** (survives a closed notebook kernel or a logout; calling it again reconnects):

```python
from auto_research import run_research_nohup

run = await run_research_nohup("your research question", human_channel="telegram")
run = await run_research_nohup("...", human_channel="telegram", resume=True)  # recover a dead backend
```

`overwrite=True` starts the run afresh (refused while it is alive); a run that died raises
`RunDied`; a detached run cannot use the terminal channel.

**Also:** `notebooks/usage_example.ipynb`.

### Talking to a run

Over **Telegram** (recommended) or Slack, from your phone:

- `/help`: the commands and the numbered list of agents and their models.
- `/status [question]`: opens with the run's counters (helper agents started, questions between agents, messages,
  time spent waiting, spend per agent and per group, accepted reports and their citations by box, cost per accepted
  evidence citation); then a reporter agent reads the run's record and answers.
- `/steer <id> <message>`: a nudge to one agent at its next step; `/steer all <message>` is an announcement (below).
- `/stop`: stops the run at once, like Ctrl-C for a run with no terminal. It cleans up from the
  newest helper agents back to the starting ones (agents, sandboxes, the coding work in progress,
  saved as a patch, store keys, the connector), posts a checklist of what landed, and composes no
  report.

`python -m auto_research.monitor metrics <ledger folder>` prints the same counters for any run, finished or live.

Questions an agent asks you, and the reports the reviewer sends, arrive on the same channel. To answer one, reply to
its message (long-press it, then Reply); a reply to any part of a long question counts. A reply to a question already
answered or timed out reaches the agent that asked it, as a steer, and the bot says so. Anything else you type is an
announcement: it reaches every agent of the team at its next step (the reviewer, the librarian, the analysts and the
overseer, never a coding link's coder or reviewer), and the bot confirms whom it reached. Files go only with a reply to
a question; a file sent otherwise is not passed on, though its caption is announced. An edit is not passed on; send a
new message. With `--human cli` the terminal shows the agents' questions one at a time, in the order asked; the line
you type answers the question shown when you began typing; if that question is answered in the browser meanwhile,
your line goes to the agent who asked it once you press Enter, and the next question appears after it. A line not
entered within the response window is not sent. With `channel_mirror: true` the agents' messages to each other are copied to your
chat, read-only.

### In a browser

```bash
python -m ui.server            # --port N (default 8765)
```

It prints a sign-in link (`http://127.0.0.1:8765/auth?token=…`); open it in a browser on the same machine. The
UI listens on 127.0.0.1 only and needs no Node to run (its built files are committed).

- **New run:** write the question, context and constraints; pick the human channel (one that cannot run here is
  shown greyed with why) and the caps. The team is drawn as a map (solid lines: starting agents under their
  parent; dashed: what each may start); click an agent to edit it in a panel beside the map (name, parent, model,
  brief, what it may start; More fields for the rest), add a child or remove it; the request stays on the right
  while you edit. Load the default
  team, a file or a past run's team; Save downloads it as JSON. Check shows what the launch would refuse, on the
  agent it concerns; Launch starts the run and opens it, listing the launch checks as they pass (a refused launch
  shows why). Launching a run that already exists offers to open it (or resume it).
- **A run:** the sidebar lists runs by day with their state and spend, and marks a run waiting on you; it folds to a
  rail (below 1280 px by default, and while an agent's panel is open). The map shows every agent, helper agents
  below the agent that started them, coloured by status, with how long it has been in that state and its spend (its
  definition and model on hover); the overseer is a chip at the top left. A tool being written (a coding link) is
  one node under the agent that asked for it, with its co-lead under the node; its panel has the link's Brief, the
  coder's activity, each CI run, each review, the commit and the link's spend. Click an agent to open its panel
  beside the map (in the conversation's place below 1280 px, where "← Conversation" returns to it and counts what
  waits there): Activity (its messages and tool calls), Brief (what it was asked; the text as sent behind "Show
  raw"), Details (its model as the run recorded it: provider, model id and agent harness on one line, and its member;
  a link names its coder's harness), and "Steer <agent>", whose reply shows under the box. Activity also lists the
  steers you sent the agent, each queued, delivered in a turn, or not delivered and why, kept across switching
  panels and reloading. Drag the panel's edge to resize it (the width is kept in this browser). Esc,
  clicking the agent again or the empty map, and the browser's Back close the panel. The conversation on the right is the run's thread with you: questions, reports, your answers,
  announcements, and lines where the run started, stopped or resumed. A question or a report waiting for you stays
  where it was asked, marked "waiting for you", with a Reply button; once it has scrolled out of view a line above the
  box ("<agent> asks · jump") brings it back. Reply opens the asking agent's panel, whose box answers that question (it
  says so); with no question open, the panel's box steers the agent. The box at the foot of the conversation tells the
  whole team: your words reach every agent at its next step. If a question appears while you are typing, your words
  are not sent as its answer: the box keeps them and asks you to press Enter again. Type `/` in the empty box (or press ⌘K / Ctrl+K) for the command palette: status, stop or
  resume, a report version, any agent, steer an agent, the theme, the sidebar. Typed `/status` and `/stop` still
  work; `/steer <agent> <text>` opens that agent's panel with your words in its steer box, for you to send; any
  other text starting with `/` is announced. Report (top bar) opens a version in a new tab; Stop and
  Resume ask for confirmation, then say what they are doing: "Stopping…" with the stop's steps over the map until
  the run has ended (a failed stop offers "Retry stop"), and "Resuming…" until the run is back or says why not.
- A run launched for the browser alone starts at once; a run attended on Telegram, Slack or the terminal first asks
  you there to confirm the channel works; reply to that message to confirm (the browser shows that question but cannot
  answer it).
- Closing the browser or restarting the UI leaves the run running; reopen it and the page catches up. A run
  launched with `--human ui` is answered from the browser; on a Telegram run, an answer typed in the browser is
  echoed to the chat, and the first answer from either side counts.

### The overseer

Every run has an extra agent that reviews each new helper agent an agent starts, before it starts; a rejected one
returns to its author with the reasons. A team whose agents may not start helpers never uses it, and a run in which
no helper is started costs nothing for it. It uses the `overseer` model role in `config/models.yaml`.

### Resuming

A stopped or crashed run resumes from its record (`--run-id ID --resume`, or `resume=True`): every
agent, helper agents included, continues in the turn it stopped in, a tool call that was running is
answered as interrupted, finished work is not redone, and an open coding attempt reopens from its
last submission. A resume is refused for a run that is still alive, a finished run, a run recorded
by an older version, or a toolkit checkout left with uncommitted changes. Start a resume from the
shell, a notebook or the browser; a chat message sent while a run is down reaches nothing.

---

## What a run leaves

Everything is under `runtime_dir`, outside both repositories:

- `runs/<run_id>/`: each agent's working folder, figures, products, the reports (one `v<k>/` folder
  per report), each agent's configuration under `seats/`.
- `ledgers/<run_id>/`: the run's record (`monitor.jsonl`), the receipts and the report records, out
  of every agent's reach. The record holds every turn of every agent and every priced model call
  with the run's running spend (each call priced by litellm from the vendor's own usage report, at the price list
  litellm loaded at launch, recorded on the run so a resumed run is priced the same; an agent on the Claude Agent SDK
  reports Claude Code's own cost); every run ends on a summary block, a crashed one included.

Spend across runs: `python -m auto_research.observability.usage [--since YYYY-MM-DD] [--runs]`.
A timeline and cost plot of one run: `python -m auto_research.observability.plot_run
<monitor.jsonl> [out.png]`.

### Reading the report

Every tool call's output, every product and figure it declares, every paper or page read and every
task handed in gets a **receipt**: hashed and stamped by the runtime (which tool, toolkit commit,
software environment, inputs, parent receipts). Only what a toolkit tool produced, a committed
tool, a paper (by attribution) and your question can be cited; what an agent only read is
navigation. Agents cite a value by its reference, for example `{{spectral_fit:r12#/fit/kT}}` (an agent's receipts carry its name),
and the runtime, never the writer, decides which of four boxes it goes in:

| Box | Meaning |
|---|---|
| **evidence** | computed by a toolkit tool from data in the store |
| **choice** | what a call was given, or a value computed only from such choices |
| **fixed** | a declared default or constant of the tool's code |
| **paper** | a value from a paper, with its place (table, page) |

On the HTML page each box has its own colour and border style; clicking it names its class, and a legend under the title explains the four.
A value shows three significant digits, with the full value one click away; clicking a box says why
it is in that box (for an evidence value, the store object its chain reaches) and, for a tool's
value, the call that produced it (commit, environment, exact arguments, inputs) with a "copy
reproduce code" button. Tables and figures shown from a receipt carry their box too. A number an
agent typed without a citation is plain text and supports no claim.

Two things stay for you to check: a paper value is attributed, not verified against the PDF, and a
cited value is checked to exist, not that it is the quantity the sentence claims.

---

## Models and providers

`config/models.yaml` maps each role to its models; a role runs its first model unless you name
another. Providers: OpenAI, Anthropic, Google, DeepSeek, Z.AI and Alibaba (Google is not currently
tested live). Calls stream, except Google's. The launch checks every model's key and sends each chat
model one tiny image and one tiny PDF (the only paid launch check). Every model in `models.yaml` must have a price in
litellm's price list (fetched when the launch starts; `LITELLM_LOCAL_MODEL_COST_MAP=True` uses the list bundled with
the installed litellm), or the launch refuses it. DeepSeek's one configured model is V4.1-Flash
(`deepseek-flash`): it reads images, and a PDF reaches it as its local parse (text and image crops).

Defaults: reviewer Claude Fable 5 (+ GPT-5.6 Sol); analysts Claude Sonnet 5 (+ GPT-5.6 Terra, Claude
Opus 5), the coordinating analyst on Claude Opus 5; librarian Claude Sonnet 5; coder DeepSeek
V4.1-Flash through Codex; co-lead GPT-5.6 Sol; status reporter GPT-5.6 Luna. The coder, the co-lead
and the agent holding the coding work must be from different vendors (checked at launch). Figures are sent to
the reviewer and the analysts; a model that takes no images gets a note in their place, so give those roles models
that read images.

---

## Read more

- What works today and what is not yet available: the [README](../README.md#what-works-today).
- Each module's design, interfaces and reference: `src/auto_research/<module>/DOCS.md`, with the
  package overview in `src/auto_research/DOCS.md`.
- Every configuration key: `config/DOCS.md`.
- The toolkit's own contract and packages: the `README.md` files of `research_toolkit`.
