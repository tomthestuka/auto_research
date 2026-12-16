---
paths:
  - "src/auto_research/sandbox/**"
  - "src/auto_research/env.py"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

### 9.6 Execution, sandbox and environments per unit

- **Sandbox per unit:** always bwrap (ruling 2026-11-09; `agent_os_jail` retired) with the unit's reach (read-only,
  writable, network), replacing the global allow-list (step 3). **Execution per unit:** `PersistentSandbox` (REPL, boot
  script, probe, per-call timeout, the shell) for any unit; a unit declaring a toolkit needs one. **One launcher** (built L1b,
  2026-11-22): `jail.command` (the jailed argv and the child's whole environment, never merged with the runtime's) and
  `jail.launcher` (a script for an SDK binary keeping only the variables it names) for every process started for a unit
  or the pipeline (REPL, shell server, author harness, CI test runner, builds, launch probes); `jail.unit_policy`
  (opener, repl, shell, agent) absorbs `jail.analysis_policy` (F20, closed 2026-10-06); a process outside any unit (the coder,
  the gate, launch probes, producer jobs) binds `jail.configured_roots`, a unit's processes its resolved reach (L1c); a networked jail binds `/etc/resolv.conf`'s target
  outside `/etc` (WSL).
- **Environments** (F18, built and live-verified 2026-10-07; rulings 2026-10-05/06):
  - **Owned by the pipeline:** agent environments are `ar-<name>`, created or changed only by a gated, reviewed commit;
    units list and use them; a missing one is a `tool_request` to the unit's parent, then a holder's pipeline.
  - **Defined in the toolkit** (`envs/<name>/`), named by a package in `tool_config.yaml`; activation (`activate.sh`,
    `boot.py`) changes only through the pipeline; a derived environment layers over a human prefix, read-only.
  - **What one is:** a conda prefix (pip only for what conda-forge lacks, pinned `name==version`), activation, and
    human-declared externals (HEASoft, CALDB), stamped but not rebuildable.
  - **Routing:** a toolkit call takes an optional environment, by default the package's tested one (named in the tool
    description); an override runs, flagged "untested env" (still evidence). Every result names its environment;
    `use_env` switches only the unit's own REPL and shell (navigation). Human environments (today `astropy`) are used
    read-only for a unit's own REPL and shell and for packages naming none.
  - **No environment field in a brief or report** (B3c, 2026-10-06): a session works on what its target package names;
    a failed resolution is a gate failure the coder retries. A package names one environment, several may share one;
    extend yours, create one only on conflict, named after the stack; prefixes carry no id suffix (past states by
    fingerprint from the lock store); a changed environment re-runs the tests of every package naming it.
  - **Builder: conda** (2026-10-06; pixi, ≈ 8x faster, rejected: pre-1.0, project-per-folder, unused by agent systems);
    no build resource limits (B3a); builds under the data dir, apart from the human's cache; every receipt stamps a
    fingerprint, a lock store rebuilds any recorded version, trajectories replay with their environment.
  - **Drift is rebuilt visibly:** the drifted prefix kept as `ar-<name>.drift-<fp8>`, the environment rebuilt from its
    definition, units notified with the diff; a change worth adopting goes through `tool_request`, a significant one (a
    changed science output) is raised; a changed external yields a notice only.
  - **State:** `xspec_utils` names `ar-xspec` (HEASoft and CALDB externals, an XSPEC/relxill boot file, a lock
    ABI-matched to HEASoft's PyXspec); the analysis environment is the toolkit's derived `envs/analysis/` (base
    `astropy`, a probe, no boot file), the contract's `default_env` (step 0a; `analyze_*` keys and `repl_init.py`
    retired; F21 closed).
  - **Accepted risks:** an upstream package removed; in-place edits escaping the fingerprint, including files a build's
    package script writes outside the conda records (`verify` checks records and pins); unrebuildable externals; a user
    `.so` outside any environment; a human activating an `ar-` environment; deliberate gate sabotage by the coder
    (B3c-1: bounded by structure; the threat model is an honest coder under pressure, so such findings are residuals).
  - **Open:** a notice when a human environment changes between a unit's calls or runs.
