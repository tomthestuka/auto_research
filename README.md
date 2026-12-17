# auto_research

A team of AI agents that takes a research question, reads the papers, analyses archival data with tested tools,
writes the tools it lacks, and reports back, with every computed number traceable to the stored data it came from.

<p align="center">
  <img alt="A sentence from a report the system wrote: the hard-state line-of-sight field is below 1.45×10⁶ to 2.24×10⁶ G, each limit in a green box. A line runs from the first box to its popover: the full value 1449365.89, the Evidence class, the tool call that computed it (faraday_utils.rm_to_b_parallel at toolkit commit c4614474ec41, in environment ar-faraday, with its arguments and the earlier results they came from), and a button that copies code to reproduce it." src="docs/assets/run-hero.png" width="640">
</p>

<p align="center"><sub>A sentence from a real report, and what you see when you tap its first number.</sub></p>

## What it does

You send a question. A reviewer agent scopes it and briefs two others: a librarian, which reads papers in full, and
a coordinating analyst, which splits the analysis among analyst agents. Analysts call tools from a separate toolkit
repository on data held in a versioned, hash-checked store. When a tool is missing, a coding agent writes it on a
branch, the toolkit's tests run on it, and a model from another AI company reviews it before it is committed. The
system, not the agents, records every tool call: what it read, what it returned, and at which toolkit commit. The
reviewer's report draws each cited value in a box built from that record, so you can follow any computed value back
to the stored files behind it.

## A real run

The run was asked to measure how the X-ray polarization angle of the black-hole X-ray binaries changes with energy,
to turn the largest rotation the data allow (Faraday rotation) into a limit on the magnetic field along the line of
sight, using the known optical depth of the scattering plasma, and to treat the hard and soft states separately,
starting from a recent paper on the idea.

The polarization angle (PA) is measured by NASA's Imaging X-ray Polarimetry Explorer (IXPE); Faraday rotation in a
magnetized plasma turns it by RM·λ², where λ is the photon wavelength and RM, the rotation measure, is proportional to the
integral of electron density times the field along the line of sight; τ is the plasma's Thomson optical depth.

**What the team did.** The librarian read ten papers, among them the cited one and the published IXPE measurements
of the black-hole binary Cyg X-1. The coordinating analyst started three analysts: one fetched two soft-state IXPE
observations of Cyg X-1 from NASA's high-energy astrophysics archive (HEASARC) into the store, one analysed the hard-state observation, and one
the two soft-state observations. It also opened ten coding links. Nine ended in a commit on the toolkit's working
branch: six new tools (a background-subtracted polarization cube in energy bands, a fit of the Faraday law
PA(E) = PA∞ + RM·λ², the conversion from rotation measure to a field limit, the relativistic suppression of the
Faraday coefficient, the rotation equivalent to a rotation measure, and the plot of PA and polarization degree
against energy) and three fixes to the archive download tool.

<p align="center">
  <img alt="The whole team of the run in the browser, top-down: the reviewer; the coordinating analyst and the librarian under it; then the coordinating analyst's ten coding links, each with its reviewer under it, and its three analysts; beside the map, the conversation with the reviewer's report, its computed values in green boxes." src="docs/assets/run-team.png" width="960">
</p>

**What the reviewers caught.** Link 2, the first Faraday fit, never landed. Its reviewer, an OpenAI model reading
code a DeepSeek model wrote, rejected it three times. An angle is only defined modulo 180°, and the fit "unwrapped"
the angles by shifting bands by multiples of 180°. In one rejection the reviewer showed that this default turned five
noisy, nearly constant angles into RM = -2.441×10²⁰ rad m⁻², with a 713σ difference between the band's ends, where
the fit without unwrapping gave -2.82×10¹⁷ ± 2.92×10¹⁷ rad m⁻². The coordinating analyst briefed a new link with
unwrapping off by default, and that fit is the one the report uses.

<p align="center">
  <img alt="A coding link's panel: the Faraday-fit link, closed, its reviewer's rejections listed per submission with the failing case and the fix it asks for." src="docs/assets/run-coding-link.png" width="880">
</p>

**The result.** In all three observations the polarization angle is consistent with constant across 2 to 8 keV,
so the report gives upper limits. For the hard state, |RM| < 8.43×10¹⁷ rad m⁻² at 90% confidence, an allowed
rotation of 17.4° across the band. With the electron column fixed by τ and the hot-plasma suppression applied, the
line-of-sight field is B∥ < 1.45×10⁶ to 2.24×10⁶ G over the literature range of τ and coronal temperature. The two
soft-state observations give B∥ < 2.72×10⁶ G and 3.95×10⁶ G at τ = 1. The report compares these with the cited
paper's predictions and lists its own limits: component mixing can mimic the same angle drift, and only a coherent
field along the line of sight is constrained.

<p align="center">
  <img alt="The report's first page: title, how to read the boxes, the abstract and the key findings, each computed value in a green box." src="docs/assets/run-report.png" width="560">
</p>

<p align="center">
  <img alt="Figure 1 of the report: polarization angle and degree against energy for the hard-state observation, with the Faraday-law fit and its 90% limits." src="docs/assets/run-figure.png" width="620">
</p>

**Time, cost and the person's part.** The run took 7 h 41 min of running time, in two legs around one stop, and
$135.16 at list prices, most of it the coordinating analyst ($76.24, its coders included) and the reviewer
($26.22). The person running it stopped it once and resumed it 4 h 36 min later. They sent the coordinating analyst
four steering messages on two questions: how it reached the archive, and why it built new tools rather than reuse
existing code. When the analyst asked, they cleared a failure flag on two stored downloads.

## Follow a number back to the data

Every value the report cites sits in a box, and code decides the box from the record of the work, never the agent:

| Box | What the value is |
|---|---|
| **evidence** (green) | computed by a toolkit tool, with a chain of calls that reaches data in the store |
| **choice** (blue) | chosen, not measured: an argument someone set, or words from your request |
| **fixed** (grey) | a tool's default or constant |
| **paper** (amber) | quoted from a paper, with where in the paper; check it against the PDF |

A number an agent only typed stays plain text. It gets no box, and nothing in the report rests on it.

<img align="right" alt="The popover of the hard-state field limit, 1.45×10⁶ G: the tool that computed it, the earlier calls whose results it took, and the first store objects at the end of the chain, each with its version and sha256." src="docs/assets/run-follow-back.png" width="380">

Tap a box and the report shows where the value came from, newest step first. The hard-state limit
B∥ < 1.45×10⁶ G unrolls like this:

- `rm_to_b_parallel` computed it, given τ = 2.1 (a choice, with its reason: the upper end of the literature range)
  and two earlier results by reference;
- `thermal_rm_suppression` gave the suppression factor at a coronal temperature of 100 keV;
- `faraday_rm_fit` gave the 90% limit on |RM|, from the angle in each of seven energy bands;
- `ixpe_polarization_cube` made those bands from the observation 01002901 in the store;
- the chain ends at 18 store objects: the level-2 event files of the three detector units, their auxiliary and
  housekeeping files, and the download's recipe, each pinned to a version and a sha256.

Each step names the toolkit commit and the software environment it ran in. The store is checked by hash: an
edited, orphaned or failed product is flagged, everything computed from it inherits the flag, and a flagged value
supports nothing until a person clears the flag. In this run that happened once, for the two soft-state downloads.

Each tool step also has a **copy reproduce code** button. For the value above it copies code that checks out the
toolkit at the recorded commit, reads each earlier result from the run's record and checks its sha256, and calls the
tool with the same arguments (paths shortened here):

```python
# Reproduce lhs_pa_energy:r12: research_toolkit.faraday_utils.rm_to_b_parallel
# toolkit …/research_toolkit at commit c4614474ec410dafe983b9f89cbbd0afc80d52a1
# environment ar-faraday (env:cb23b632…); rebuild with auto_research.env.replay_environment('cb23b632…')
…
from faraday_utils.lib.faraday import rm_to_b_parallel
…
args = _ref(json.loads('{"rm_rad_m2": {"$ref": "lhs_pa_energy:r2#/rm_abs_upper_limit_rad_m2/0"}, "suppression_factor": {"$ref": "lhs_pa_energy:r8#/suppression_factor/1"}, "tau": 2.1}'))
out = rm_to_b_parallel(**args)
```

Run in that environment, it returns B∥ = 1449365.8939929036 G, the full value the box's popover shows. The report never re-runs
anything itself; you run the code when you want, on your own machine.

<br clear="right">

## Watch the team work

```bash
python -m ui.server            # prints a sign-in link for your browser
```

The browser shows the team as a map, as in the run above. Before a run, you set the question and arrange the team:
which agents start, who reports to whom, which model each one uses, what each may start. During a run, each agent
shows its state, how long it has been in it, and its spend; a tool being written shows as one node, its reviewer
under it. Click an agent to open a panel with what it is doing, its brief, its model and a box to steer it; click a
coding link to see its brief, the coder's work, each test run, each review and the commit. When the team needs you,
its question is marked in the conversation with a Reply button that opens the asking agent's box; the box under
the conversation tells the whole team. Press ⌘K (Ctrl+K) for every command: status, stop
or resume, a report, any agent, the theme. Closing the browser leaves the run running.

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
  one checked interface, which records what every call read and produced. An agent's only way out is filing its report,
  and the report is accepted only if every evidence value's chain reaches the data store.
- **The team writes the tools it lacks.** A coding agent writes a missing tool on a branch. Its tests run, a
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
