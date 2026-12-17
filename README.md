<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <img alt="auto_research: AI research agents whose every number traces back to the data." src="docs/assets/banner-light.svg" width="820">
  </picture>
</p>

<p align="center">
  <b>Ask a research question. A team of AI agents reads the papers, analyses real data, and writes you a report.<br>
  Tap any number in it and follow it back to the raw data. One more click, and you can reproduce it.</b>
</p>

<p align="center">
  <img alt="An illustration: a boxed number is tapped; its chain unrolls back through the tool to raw data in a versioned store; one click copies code that reproduces the same number." src="docs/assets/follow-it-back.svg" width="760">
</p>

<p align="center">
  <a href="#follow-any-number-back-to-the-data"><b>Follow it back</b></a> ·
  <a href="#reproduce-it-in-one-click">Reproduce it</a> ·
  <a href="#watch-the-team-work">Watch the team</a> ·
  <a href="#try-it">Try it</a> ·
  <a href="docs/GUIDE.md">Guide</a>
</p>

<p align="center">
  <img alt="evidence traced to the data store" src="https://img.shields.io/badge/evidence%20traced%20to%20the%20data%20store-100%25-5fd38a?style=flat-square&labelColor=1a1b20">
  <img alt="reproduce code for every step" src="https://img.shields.io/badge/reproduce%20code-every%20step-5fd38a?style=flat-square&labelColor=1a1b20">
  <img alt="agent runtimes" src="https://img.shields.io/badge/agent%20runtimes-3-8ab4f8?style=flat-square&labelColor=1a1b20">
</p>

---

## Follow any number back to the data

Every value in the report sits in a box. Tap it, and the report shows its whole chain, step by step. This one is
from a real run's report, a limit on the magnetic field in the corona of the black-hole binary Cyg X-1:

```
B∥ < 1.45 × 10⁶ G                    evidence
  ← rm_to_b_parallel        toolkit @ c461447 · environment ar-faraday · τ = 2.1, a recorded choice
  ← thermal_rm_suppression  toolkit @ c461447 · coronal temperature 100 keV
  ← faraday_rm_fit          toolkit @ 9f9d159 · |RM| < 8.43 × 10¹⁷ rad m⁻² at 90%
  ← ixpe_polarization_cube  toolkit @ 9f9d159 · seven energy bands, 2–8 keV
  ← IXPE 01002901           data store · 18 objects · each version pinned, sha256 checked
  ← HEASARC archive         fetched by the toolkit's acquire tool
```

The chain ends in **a maintained data store**, not in a file someone happened to have:
- raw data and every product are **versioned**, and every read is pinned to a version;
- the store is **checked by hash**: an edited, orphaned or failed product is **flagged**, and anything computed from
  it inherits the flag;
- only you clear a flag; each agent reads and writes with **its own key**.

A number an agent only typed stays plain text. It is never boxed, and nothing in the report rests on it.

| Box | What the number is |
|---|---|
| **evidence** | computed by a tool, with a chain that reaches data in the store |
| **choice** | a setting someone chose, or a value from your request |
| **fixed** | a constant or a default the tool declares |
| **paper** | quoted from a paper, with where in the paper |

The box is decided by code from the record of the work, never by the agent.

## Reproduce it in one click

Every step of the chain has a **copy reproduce code** button. It gives you the code that re-runs that step by
itself: the toolkit checked out at the same commit, the same stored inputs (each re-read and checked against its
hash), the same arguments.

```python
# Reproduce lhs_pa_energy:r12: research_toolkit.faraday_utils.rm_to_b_parallel
# toolkit at commit c4614474ec41; each earlier result re-read and checked against its sha256
from faraday_utils.lib.faraday import rm_to_b_parallel
args = _ref(json.loads('{"rm_rad_m2": {"$ref": "lhs_pa_energy:r2#/rm_abs_upper_limit_rad_m2/0"}, '
                       '"suppression_factor": {"$ref": "lhs_pa_energy:r8#/suppression_factor/1"}, "tau": 2.1}'))
out = rm_to_b_parallel(**args)  # → 1449365.8939929036 G, the full value the report shows
```

You run it yourself, when you want, on your own machine.

## Watch the team work

```bash
python -m ui.server            # prints a sign-in link for your browser
```

The browser shows the team as a map. Before a run, you set the question and arrange the team: which agents start,
who reports to whom, which model each one uses, what each may start. During a run, each agent shows its state, how
long it has been in it, and its spend; a tool being written shows as one node, its reviewer under it. Click an agent
to open a panel beside the map with what it is doing, its brief, its model and a box to steer it; drag the panel's
edge to widen it, and click the map, press Esc or go Back to close it. While a run launches, its launch checks appear
as they pass; after Stop, the steps of the stop appear until the run has ended. When the team needs you, its question is marked in the conversation with a Reply button that opens the asking
agent's box; the box under the conversation tells the whole team,
and the run's entry and the tab's title say so. Press ⌘K (Ctrl+K) for every command: status, stop or resume, a
report, any agent, the theme. Closing the browser leaves the run running.

## A real run

The run was asked to limit Faraday rotation of the X-ray polarization angle across energy in the black-hole binaries,
and to turn that into a limit on the coronal magnetic field. The librarian read ten papers. The coordinating
analyst started three analysts and opened ten coding links, nine of which committed: six new tools and three fixes
to the archive download tool. In all three IXPE observations of Cyg X-1 the angle is consistent with constant across 2 to 8 keV,
so the report gives upper limits: B∥ < 1.45 × 10⁶ to 2.24 × 10⁶ G in the hard state. The run took 7 h 41 min and
cost $135.16 at list prices.

One link never landed. Its reviewer, an OpenAI model reading code a DeepSeek model wrote, rejected the first Faraday
fit three times: unwrapping the angles by multiples of 180° turned five nearly constant angles into
RM = -2.441 × 10²⁰ rad m⁻². The analyst briefed a new link with unwrapping off, and that fit is the one the report uses.

<p align="center">
  <img alt="The report's first page: title, how to read the boxes, the abstract and the key findings, each computed value in a green box." src="docs/assets/run-report.png" width="560">
</p>

## How it got this way

We learned most of this by watching our own agents. Three stories:

> **The numbers that were only read.** We checked 93 reports and found 137 numbers "backed" by nothing more than a
> file the agent had opened. That is why a number now counts only if a tool computed it and its chain reaches the
> data store. Reading something is how an agent looks around, not proof.

> **The review that changed its mind.** A reviewer agent read a new tool and said no. One more question was asked
> of it afterwards, it answered yes, and the tool went in. Now a review counts only if the reviewer files it
> itself, and a review that never gets filed counts as a no.

> **The finished work we threw away.** An agent reproduced all 14 numbers from a published paper. Eighteen seconds
> later it wrote one short sentence, and our code took that as "done" and dropped the report. Now an agent is
> finished only when it says so, by filing its report.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/how-it-works-dark.svg">
    <img alt="You ask; the reviewer briefs the librarian and analysts; analysts run tools on stored data; the system records each step; the report lets you trace and reproduce any value. A missing tool is written by a coding agent, tested twice, reviewed by another AI company's model, and merged by you." src="docs/assets/how-it-works-light.svg" width="900">
  </picture>
</p>

- **A small team.** A reviewer agent scopes your question and checks the results against the literature, a librarian
  reads the papers in full, and a coordinating analyst splits the analysis among analyst agents that run the tools.
  Agents can start helpers when the work calls for it; an overseer checks that each new helper is worth starting.
  You can reply to the report to steer the next round.
- **The system keeps the record, not the agents.** Each agent works in its own sandbox and reaches the tools through
  one checked door, which records what every call read and produced. An agent's only way out is filing its report,
  and the report is accepted only if every evidence value's chain reaches the data store.
- **The team writes the tools it lacks.** A coding agent writes a missing tool on a branch. Its tests run twice, a
  reviewer from a different AI company reads it, and it waits for you to merge it. The agents can never change
  their own code.
- **Any of three agent runtimes** (our own loop, Claude Agent SDK, OpenAI Codex), and a run that survives a crash:
  everything is written to a ledger, and a stopped run resumes where it was.

## Try it

```bash
git clone https://github.com/tomthestuka/auto_research && cd auto_research
cp .env.example .env      # add your model API keys
bash install.sh           # conda environment + an interactive setup
python -m auto_research "your research question"
```

Linux only today (each agent runs in a `bwrap` sandbox). The analysis tools live in
[`research_toolkit`](https://github.com/tomthestuka/research_toolkit), and the full setup (the data store, the
toolkit, analysis software) is in the [guide](docs/GUIDE.md).

## What works today

- Full runs from question to report, with your replies steering the next round.
- Every boxed value traceable to the data store, with reproduce code for each step, in the HTML report; a LaTeX
  source and, with `lualatex`, a PDF.
- Agents on Anthropic, OpenAI, DeepSeek, Z.AI and Alibaba models (Google's connection is being updated), on our own
  loop, Claude Agent SDK or OpenAI Codex.
- New tools written, tested, reviewed and landed during a run, and usable in the same run.
- A team you arrange: the default team, a reviewer alone that starts the helpers it needs, or your own, in a file
  or on the browser's map.
- Watch, steer, answer, stop and resume a run in the browser, or from Telegram or Slack; resume after a stop or a
  crash.

- The reviewer frees disk space by retiring store products no unfinished run needs; each retirement is listed in
  the report, and the tool that made a product can make it again.

**Not yet:** a remote S3 store, macOS, network limits for sandboxed processes, and searching the literature by
meaning.

## Read more

- [The guide](docs/GUIDE.md): requirements, install, configuration, the data store, running and talking to a run,
  reading the report, models and providers.
- Each module's design and reference: `src/auto_research/<module>/DOCS.md`; every configuration key:
  `config/DOCS.md`.

## Cite

```bibtex
@article{fangz2026,
  author  = {Zhou, Fang},
  title   = {A semi-autonomous multi-agent pipeline for high-energy astrophysics research with enforced provenance and verifiable self-extension},
  journal = {arXiv preprint},
  year    = {2026}
}
```
