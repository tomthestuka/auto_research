---
paths:
  - "src/auto_research/toolkit_contract.py"
  - "src/auto_research/sandbox/**"
  - "src/auto_research/store/**"
  - "src/auto_research/preflight.py"
  - "src/auto_research/units/**"
---
<!-- CLAUDE.md sections moved here 2026-12-16; loaded by Claude Code when an agent touches a file above -->

### 9.5 Toolkits per unit

- The run's contract declares one or more toolkits side by side (built L1g-a; refused at launch: a name twice, equal or
  nested roots, a top-level package or an `envs/<name>` in two toolkits, two tools under one provider function name, a
  tool-name collision, a package that fails to import). Each unit runs the toolkits its definition names, one or more (row T1): each toolkit runs in REPLs of its own, the
  shell and agent process in the first's default environment, and a landing moves only its toolkit's view; reading
  another toolkit through the `toolkits` place is navigation, running it is refused by owner
  (`reach_excludes_other_toolkits` retired); `toolkit_grants` refuses a toolkit named twice. A reader's call to a tool
  that writes the store is refused at the door.
- A toolkit is writable only through the coding pipeline whose target it is (kind B, §9.7), one credit pool and one merge
  queue per toolkit; the CI pipeline's structural job refuses a package or `envs/<name>` another declared toolkit holds
  (`structural.toolkits_apart`); a committed tool is announced to the units running the target; a holder's target is a
  toolkit the holder runs, one a definition its grant may spawn runs (that definition's template), or one its children
  run (its starting children at launch, its live children at a regrant): refused otherwise at launch, at a spawn and at
  a regrant (`units.definitions.pipeline_target_problem`, restored at step 6a row D2), since a committed tool serves
  only the units on its toolkit.
- **Evidence is earned by being in a registered, versioned toolkit:** the producer stamp names toolkit and commit; the
  predicate asks whether that toolkit is declared in the run's contract and the receipt stamps a commit (run-wide, step 2);
  a toolkit with uncommitted changes refuses at launch, because a receipt stamps a commit. Launch preflight
  `toolkit_grants` refuses a declared toolkit that is not a checkout with a readable commit and a tool, and an executing
  unit naming other than one toolkit; a REPL whose commit
  does not read refuses to start; a resume whose receipts recorded a toolkit the contract no longer declares is refused.
- **The toolkit contract** (step 0a, 2026-11-09), read through one seam (`auto_research.toolkit_contract`, bound once per
  run, from `orchestration.yaml`'s `toolkits:` until the contract's home is ruled):
  - identity: `name` (producer prefix; refused when it collides with a harness producer), `root`, `package_glob`,
    `template_package` (the coder's template), `authoring_branch`, `default_env` (a unit's REPL and shell, packages
    naming none);
  - packages: `<package>/skills/__init__.py` holds one `TOOL_MANIFEST` dict literal read as data, keys
    `<name>.<package>.<tool>`, every argument with its kind; `tool_config.yaml` names the environment and call timeouts
    (a root-level folder too: `storelib/tool_config.yaml` names `archive` for its tests);
  - **return roles** (row VB, rulings 2026-11-24, 2026-11-28): every entry declares `returns`, JSON-pointer patterns
    into the returned value (`*` any key or index; a pattern covers everything under it) → `measured`, `constant` or
    `{"role": "echo", "of": <argument> | [<argument>, …]}`, plus the text outputs `$stdout` and `$products` (a tool
    with an `output` argument) → `measured` or `log`; or `"navigation"` for a listing (refused beside `writes` or an
    `output` argument). Shape-checked by `spec_problems` (launch, CI pipeline, call); launch refuses a tool without
    `returns` (preflight `toolkit_returns`), and the CI pipeline a new or changed one (`structural.return_roles`);
  - **declared defaults:** a code value that shapes a result is an argument with a manifest `default` equal to the
    function's signature default (a toolkit test reads both); a parameter's or setting's default is filled, run with,
    recorded (`Receipt.defaulted`) and boxed fixed;
  - environments: `envs/<id>/{env.yaml, env.lock, env.pip, activate.sh, boot.py}`, built or derived (layered on a human
    environment named by `base:`, from config `human_envs`); externals by name, from config `env_externals`;
  - tests: `<package>/tests/`, classes fast / `slow` / `live` / `data("<name>")` (a data set the toolkit's `ci.yaml` `data_sets` declares by
    catalog entry `{bucket, kind, subject}`, one product per name, pinned at launch to the run's store's current product
    and recorded on `run.start` (`toolkit_ci.<toolkit>.data_sets`), a resume binding the recorded pins; preflight
    `toolkit_data_sets` refuses an undeclared mark (in a package or a declared job's tests) or a set the store lacks,
    naming how to store it; a CI run prefetches the pinned products its own selected tests name, outside pytest's
    timeout, into one cache per gate run, and its throwaway store seeds them on request (whole product or named files),
    naming the provided sets in `TOOLKIT_DATA_SETS`); briefing: root and package `README.md`s; returns: `products`/`figures`
    under the call's `output` argument; **its own CI** (step 6 row K3): `<root>/ci.yaml`, jobs `{name, tests, marks,
    env}` (pytest), read from the launch commit and frozen for the run (SHA-256 on `run.start`; a changed file refuses
    resume), run after our seven jobs as `toolkit.<name>`; preflight `toolkit_ci` refuses a job path inside a package or
    `envs/`, a name of ours, an unknown env, uncompilable marks and a top-level `tests/` no job covers, and
    `toolkit_ci_base` runs each job once on the launch commit (a broken base refuses the launch); a declared job fails
    unless at least one test passed; a coder cannot weaken it (CrossAudit's "determinism first", ruling 2026-11-28):
    `ci.yaml` lies outside the change scope, the declaration is frozen at launch, a job's files lie outside the judged
    set and run as the base holds them, only the human commits it, and our seven jobs stay in this repository;
  - stores (step 0b): a `record` argument names `{store, bucket, key[, version_id]}`; a storing tool declares
    `writes: [<store>]` and `algorithm_version` (bumped when what it stores changes; with the tool, settings and input
    versions it forms the recipe whose hash names the product); a store reader without a `record` argument declares
    `reads: [<store>]`; every store named is declared in `stores:` (refused at launch and by the CI
    pipeline's structural job);
  - the toolkit names the stores it is used on in its own config (`storelib/tool_config.yaml` `stores:`, read as data); preflight `toolkit_stores` refuses a launch whose unit holds keys to a store its toolkit does not name;
  - the helper (`storelib`, outside the glob, no manifest) writes create-once under
    `<bucket>/<kind>/<subject>/<short hash>[.<n>]/`, five `x-amz-meta-*` entries per object, `recipe.json` last; bucket,
    kind and subject are opaque strings the toolkit chooses (no mission, ObsID or "raw" in `src/`);
  - **only a manifest tool writes the store; a toolkit tool calls library code only**, never another manifest tool; a
    tool process gets its unit's keys as `AWS_*`/`PG*` and the store's name as `TOOLKIT_STORE`; a store test reaches
    only the CI store and stages inputs through `TOOLKIT_STORE_SEED`; the toolkit never imports `auto_research`;
  - **formal store access** (user ruling 2026-11-28; toolkit 9b4dd6f): every store read and write goes through
    `storelib` by record and is declared in the manifest (`writes`, `reads`, or a `record` argument); no `*_utils`
    package opens a store client itself; no tool finds stored data by a bare identifier except through the catalog,
    whose answer is records (`data_catalog`). The toolkit-wide check `storelib/tests/test_toolkit_store_access.py`
    reads the code against the declarations and runs as the toolkit's declared CI job `storelib` (`ci.yaml`). Ruled 2026-11-28: only
    `acquire` (fetch or reuse raw data) and `data_catalog` turn an identifier into a store record (SR1), and a read
    refuses a record naming a store its toolkit does not declare (SR2).
