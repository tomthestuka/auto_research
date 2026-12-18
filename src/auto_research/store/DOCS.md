# `store/` — the data stores

## Purpose
The data a run reads and writes beyond its own workspace: observation archives and the products tools
make from them. A store is **bytes behind the S3 contract plus a Postgres catalog** (Phase 3 step 0b;
rulings in CLAUDE.md §9.10 row 0b). This package declares the
stores (`config`), starts and stops a local store's servers (`launch`), and checks every store at launch
(`health`). The catalog's schema and calls are `catalog` (item S2); the reconciler is `reconcile` (item S6);
the CI pipeline's throwaway store is `ci` (item S7). The human's ingest of files on disk is `ingest` (item S11).

## Architecture
```
orchestration.yaml stores: ──► config.stores()  (bound once per process, like the toolkit contract)
                                   │
           ┌───────────────────────┴───────────────────────┐
     kind: local                                      kind: remote
 launch.start(store), the run's launch step            an S3 endpoint + a catalog DSN that already run
   versitygw iam   127.0.0.1:<iam>  + socket_dir/iam.sock     (nothing to start)
   versitygw posix 127.0.0.1:<s3>   root, --versioning-dir state_dir/versions,
                   --access-log state_dir/logs/access.log, --iam-standalone-policy-cache-ttl 0
   postgres        127.0.0.1:<catalog> + socket_dir, data state_dir/postgres, scram auth
           └───────────────────────┬───────────────────────┘
                     health: store_config · store_servers · store_admin · store_buckets · store_catalog
```
- **One server set per state_dir.** Every server process inherits an exclusive `flock` on
  `state_dir/server.lock` and holds it for its life, so a free lock means no server of the store runs
  anywhere: whether a set runs is the kernel's answer, never a process scan or a socket probe. NFS
  carries the lock to the server unless mounted `nolock` or `local_lock=flock|all`, which `start`
  refuses for state_dir (cross-host behaviour on `/xray02` not yet probed). A process to stop is known
  by holding that file open (`holders`, from `/proc/*/fd`, each descriptor read on its own so one
  closed mid-scan never drops its process; ruling Q1 a), never by a recorded pid, so a recycled pid is
  never signalled; the scan only names what a stop signals. Stopping waits for the lock itself to come
  free, not only for the holders to leave `/proc/*/fd`: an exiting process drops its fd table before
  the kernel releases its lock. Postgres is stopped by `pg_ctl stop` only when the pid `postmaster.pid`
  names holds `server.lock` (main's ruling 2026-12-03): pg_ctl signals whatever pid the file names, and
  a file a dead Postgres left (an unclean host shutdown, a killed postmaster) names a pid that does
  not, possibly reused by any process of this user's, so it is never signalled (review finding 1). A
  fresh start (the lock free, so no Postgres of ours runs) renames a leftover `postmaster.pid` aside
  to `postmaster.pid.stale-<UTC stamp>` (never deleted), unconditionally, with a line in
  `logs/postgres.log` naming its pid, since Postgres refuses to start over a pid file whose pid is
  alive. `state_dir/servers.json` (written atomically) records host, settings (folders, ports,
  database, admin user, admin key id) and start time **before the first server is spawned**, with
  `pids: {}`, and is completed with the pids (`iam`, `gateway`, `postgres`) once the set is confirmed
  its own (D2), inside the start's cleanup scope, so a failed completion is a failed start; a failed
  start removes it, unless a server outlived the cleanup and still holds `server.lock`: then the
  record (no pids) stays, so `status`, `stop` and the next start's host and settings checks see the
  set (main's ruling Q-L1-2). Only a missing file reads as no record; one that cannot be read or
  parsed raises.
- **Serving is each server's own answer** (`serving`, two states): the gateway serves on a 200 from
  `GET /health`; the IAM service on any HTTP answer from its port (ruling Q3 a: one started without
  `--health` answers 404; new starts pass `--health /health`, so it answers 200); Postgres on PQping OK
  over its Unix socket (no password). Anything else (refused, no answer, a timeout, another status,
  PQping REJECT or NO_RESPONSE) is not serving. Each probe is bounded by `store_connect_timeout_s`
  (libpq: whole seconds, at least 1).
- **A started set is confirmed to be its own** (`_confirm_own`, S7 follow-up, main's ruling D): a port
  free when checked can be bound by another process first (seen under concurrent starts), whose server
  then answers the health check. Before the record is completed with the servers' pids (it is first
  written, without them, before any server starts), every started versitygw process must be
  alive and the store's root key must work on its S3 and IAM endpoints; otherwise what was started is
  stopped and `start` raises, naming the ports.
  Residual: two configured stores sharing one admin key are told apart only by the losing server's
  exit (it exits within 0.1 s on a taken port; the check runs after Postgres starts).
- **`start` is idempotent and never stops a set** (all under `launch.lock`, which serialises start,
  stop and status). `server.lock` free: start a new set. Held, and the record names another host:
  refused. Other settings (a rotated admin key included): refused until `stop`. Otherwise ask
  `serving` until every server serves, for `store_ready_timeout_s` (plus the round of probes in flight
  at the deadline, at most 3 × `store_connect_timeout_s`): all serving → share the set, also one whose
  record has no pids or is missing (a start that died: shared as it is, its record returned, `{}` for
  none; main's ruling 2026-12-03); else refused naming the servers not serving, the set left untouched
  ("its servers run but do not serve: …"), which `stop` clears. Ports something else already answers
  on: refused. The share deadline, each started server's wait and `pg_ctl start -t` read
  `store_ready_timeout_s`; `pg_ctl stop -t`, the SIGTERM wait and a failed start's cleanup wait read
  `store_stop_timeout_s` (a shutdown checkpoint, measured up to 10.7 s here); both at each use.
- **The servers outlive the starting process** (their own session): concurrent runs share them, and
  stopping is explicit (`stop`). Their environment holds PATH, a C locale and the root key only, never
  this process's API keys; only versitygw gets the root key (`ROOT_ACCESS_KEY_ID`/`ROOT_SECRET_ACCESS_KEY`,
  by environment), Postgres never. The catalog password reaches the single-user backend on its stdin. No secret appears on
  a command line or in a file of ours. The admin variables are read from the process environment after
  loading the project `.env` (no override).
- **Placement.** `root` and `state_dir` must take `user.` xattrs (versitygw keeps object and version
  metadata there; probe P1: `/nfsdata1` refuses them, `/xray02` takes them), checked by setting and
  removing one on each folder's own inode, under a name of the probe's own (concurrent launches probe
  before `launch.lock`; a shared name let one remove another's, read as a refusal). The IAM socket path is at most 107 bytes and absolute (probe:
  a relative one breaks start-up, the gateway chdir's to its root); `socket_dir` is mode 0700, outside
  the temp root (a jail may bind host `/tmp`) and outside every jail mount (an abstract socket would be
  reachable from a net-sharing jail). No folder a jail may bind (every folder a unit's reach may name,
  `units.reach.standing_roots`: the runs folder, the papers, the software; the toolkit roots;
  `human_envs`, `env_externals` roots, the runtime dir) meets `root`,
  `state_dir` or `socket_dir` (`store_config`; `store_servers` starts no store it refuses): tools reach
  the store through S3 only. Folders are compared after resolving symlinks.
- **Revocation lag 0** (`--iam-standalone-policy-cache-ttl 0`, probe P5): a key or policy change applies
  on the next request.
- **Postgres** is initialised once, as a copy of a **template cluster** (step 4a, ruling R4): `initdb -U
  <admin_user> --auth=scram-sha-256 -E UTF8 --no-locale` runs once into
  `template_root()/<key>/` (`$XDG_CACHE_HOME/auto_research/pg-template/`, else `~/.cache/…`: outside every
  store and every folder a jail binds), never started; `<key>` hashes `initdb --version`, the initdb
  binary's path, the options and the admin user, so **a Postgres version change makes a new template**
  (the old one stays until removed by hand, when no store is starting). It is made in a hidden `.new-…`
  folder and renamed whole, so concurrent first starts each keep the one that landed. Its bootstrap
  password is random and discarded. Each new store copies it to `state_dir/.postgres-new`, sets its own
  admin password in single-user mode (`postgres --single -c exit_on_error=on`, the statement on stdin,
  as initdb itself sets it; a refusal's text has the password cut out), syncs it to disk
  (`initdb --sync-only --sync-method=syncfs`), and renames it to `state_dir/postgres` (then fsyncs
  `state_dir`), so `PG_VERSION` marks a whole cluster. Every other role is the store's own, made by the
  schema after start. A copy costs ~0.23 s against initdb's ~0.65 s (measured 2026-11-21). It is then
  started by `pg_ctl` on its Unix socket in `socket_dir` and on 127.0.0.1; every fresh start creates the
  catalog database when absent and installs or confirms its schema (`catalog.apply_schema`, idempotent,
  as the admin superuser, on a thread of its own since `start` may run inside the preflight's event loop).
  The admin role stays the cluster's superuser and joins no agent role; one catalog per cluster (roles
  are cluster-wide).
- **Adapters.** Server-specific code is two runtime adapters (portability rule): key issuance and read
  records. `adapters` names them per kind (`versitygw_iam`/`access_log` local, `aws_sts`/`none` remote)
  for items S4 and S5.
- **Per-agent keys** (`keys`, item S4; human rulings 2026-11-10: each agent is its own S3 user and
  Postgres role for the run, the role is its policy, key lifetime = the run, revocation only for a dead
  agent):
  ```
  keys.issue(store, unit, role_class, run)              keys.revoke(store, unit, run)
    IAM user <principal> + inline policy "ar-role"        access keys deleted, catalog marks them revoked
    access key ──► catalog.record_credential             inline policy and user deleted
    Postgres login <principal> in role_class             login NOLOGIN, open sessions terminated
      (catalog.issue_role, random password,                (catalog.end_role)
       VALID UNTIL issue + ROLE_VALID_FOR)
    ──► Credentials.env(): AWS_* + PG*, for the unit's jailed tool processes only
  ```
  One name (`principal(run, unit)`, `ar_<run>_<unit>_<hash8>`) is both the IAM user and the Postgres
  login, and the `agent` of both credential rows, so a receipt reader (S5) maps an access key to its
  unit. Role templates, inline identity policies over the store's buckets (bucket names in a user policy
  work on versitygw; bare user names in a bucket policy do not, probe Q1):

  | class | allows | on |
  |---|---|---|
  | `reader` | `ListBucket`, `ListBucketVersions`, `GetObjectVersion`, `GetObjectVersionTagging` | the buckets, their keys |
  | `producer` | reader + `PutObject`, `AbortMultipartUpload`, `ListMultipartUploadParts` (no tagging: mutable facts live in the catalog) | every key of the buckets |
  | `reconciler` (the runtime's own login; its S3 key signs the reconciler's pass, `reconcile(s3=)`) | as `reader` | |
  | all | **deny** `DeleteObject`, `DeleteObjectVersion`, `PutBucketVersioning`, `PutBucketPolicy`, `DeleteBucketPolicy`, `PutLifecycleConfiguration`, `DeleteBucket` | the buckets, their keys |

  No `s3:GetObject`: an unpinned read is refused, so every read names a version (ruling (e)). Writes go to
  any key of the store's buckets (human ruling: products live at `<bucket>/<kind>/<subject>/<short
  hash>/`, no separate prefix); create-only is the toolkit helper's `If-None-Match:*`, not the policy's
  (ruling option A: a policy requiring it blocks multipart). Which role a unit holds: its unit definition's
  `reach.stores` (Phase 3 step 3, L1a; the analyst template `producer`, the default topology's
  coordinating seat `reader` by its edits), read by
  `units.wiring.issue_unit_keys`; the store's `roles` patterns are retired.
- **What no agent key does** (row S1, 2026-12-04; `tests/test_store_keys.py`, judged by the servers themselves).
  Every agent class (`reader`, `producer`, `reconciler`) is refused `AccessDenied` on every destructive or
  reconfiguring S3 call: `DeleteObject` (also by version), `DeleteObjects` (refused per key), object and bucket
  tagging, ACLs, CORS, bucket policy, ownership controls, versioning, object lock configuration, retention, legal
  hold, `RestoreObject`, a put carrying lock headers or into an undeclared bucket, `CreateBucket`, `DeleteBucket`
  (lifecycle answers `NotImplemented` to everyone: versitygw v1.11.0 has none, so that row guards the server's
  gap, not the deny); its Postgres login is refused `insufficient_privilege` on the DDL the test lists (tables,
  schemas, roles, databases, functions, views, indexes, triggers, row policies, extensions, comments, default
  privileges, `ALTER SYSTEM`, `COPY … TO PROGRAM`, `pg_reload_conf`), on the catalog's sequences, on every
  direct row change on every catalog table (a view is not updatable), on every catalog function outside its
  class's grant, and on `SET ROLE` to another class; a producer's `commit` or `fail` of another login's claim
  is refused by the function. Residuals (user ruling Q16,
  2026-12-04: the clients agents use stay natively compatible with real S3, a local server's gap is closed on
  the service side): a producer's **unconditional put over an existing key adds a version**, the old version
  still reading by id (a policy denying puts without `If-None-Match` would also refuse
  `CreateMultipartUpload` on versitygw v1.11.0, which reads the condition only on requests that carry it, so
  storelib's large-file path could not start); a `CopyObject` of a pinned version is refused here
  (versitygw authorizes its source as `s3:GetObject`, which no agent holds; AWS documents
  `s3:GetObjectVersion` for it, so there it would add a version too, untested); one producer can
  **abort another's multipart upload** (IAM cannot scope `AbortMultipartUpload` by uploader; no stored byte is
  lost, the writer's completion fails).
- **Where the keys go.** `units.wiring.wire_unit` issues them (`RunKeys`, the run's from `graph.runtime`) and hands each unit's `env()` to its own
  jailed tool processes only: its REPLs (`PersistentSandbox(store_env=)`, pool REPLs included) and a
  one-shot jailed process that is given them (`runner.run_in_environment(store_env=)`, its jail home
  and `/tmp` then the keys' own; no production caller passes keys yet). Keys are issued to every team
  unit, each executing since row E1 (user ruling 2026-12-04 4; `reach.stores` needs `execution`): the
  reviewer and the librarian `reader`, every analyst `producer`; a reader's call of a tool whose manifest
  `writes` the store is refused before it runs (`SandboxToolProvider.store_roles`). They travel in a mode-0600 file in the
  jail's private `/tmp` (`runner.write_store_env`), read and removed at the process's start, never on a
  command line (`/proc/*/cmdline` is world-readable) or through the launcher's clean start. Beside them
  each keyed process receives `AR_TOOLKIT_COMMIT` and `AR_ENV_FINGERPRINT`, the commit and environment
  state its receipts are stamped with (`runner.keyed_env`), which the toolkit's store helper requires. The
  shell server (`bash_exec`, one per executing unit since step 3 L1c) gets none: all store I/O goes through toolkit
  tools (ruling R2/R3). No key reaches the orchestrator's environment, a prompt or the ledger
  (`store.credentials.issue` records the role, principal and key id only).
- **Run lifecycle** (coordinator rulings B, 1, 4). `graph.runtime.start_run_stores`, before the
  preflight, per store: starts it when local and `store_config` accepts it; requires it ready
  (`health.ready_problems`: servers, admin key, buckets and versioning, worded as the preflight items
  word them); revokes the keys of dead runs (`sweep_dead_runs`: a run is dead when its lock file
  `ledgers/<run>/run.lock` exists and no process holds it, `run_lock.gone`, step 6b row L; a run with no
  lock here, of another runtime dir or from before the lock, is never touched); then reconciles the store
  (`reconcile.reconcile`) as the run's own reconciler login, its S3 key signing the pass. The
  preflight's `store_servers` only checks. Units' keys are issued as they are
  attached; the run's teardown revokes every key last before the channel (leaf to root), also on a
  stop, a failed setup or a failed launch, and once more in the run's outermost `finally` (idempotent),
  so a teardown cut short by an outer cancel or a timed-out stop step leaves none. A re-issue of the same
  (run, unit) (a resumed run) deletes the earlier keys and ends the earlier login's open sessions. A unit that dies is revoked alone (`RunKeys.revoke`); no path
  ends a unit before its run today (a failed turn keeps its seat). `python -m auto_research.store
  status|stop` is the human's view (ruling A): servers outlive runs.

## Interfaces / Contracts
- `config.stores(config=None)` → the declared stores; without `config` the process's bound block (bound
  from `orchestration.yaml` on first use), with `config` that dict's block, never bound. Raises
  `ValueError` when the block is absent, empty or invalid. `store(name="db", config=None)`, `bind(config)`,
  `reset()`.
- `LocalStore` / `RemoteStore` (frozen pydantic, `extra="forbid"`, discriminated by `kind`): `.s3_endpoint`,
  `.region`, `.admin_s3()` → `(key id, secret)`, `.admin_dsn(dbname=None)` → libpq conninfo with the admin
  password, `.admin_client(service="s3"|"iam")` → boto3 client signed with the admin key (`s3_client`, 30 s per
  read), `.adapters`.
- `config.s3_client(store, service="s3", *, read_timeout, credentials=None, attempts=None, **options)` — the one
  constructor of the store's boto3 clients (admin, reconciler, ingest): path-style, `connect_timeout` =
  `store_connect_timeout_s`, `retries={"mode": "standard", "total_max_attempts": attempts or store_s3_attempts}`
  (botocore's standard mode, AWS's recommended default: exponential backoff with full jitter, a retry quota per
  client), `options` into the `Config`; `credentials` `(key id, secret)`, default the admin key. Both retry keys
  are named, so a host's `AWS_RETRY_MODE`, `AWS_MAX_ATTEMPTS` or `~/.aws/config` cannot change them; settings
  are read at each construction. No retry loop of ours exists over S3.
  Local also: `.iam_endpoint`, `.iam_socket`, `.catalog_socket`, `.access_log`.
- `launch.start(store)` → the running set's record (`{host, settings, started_at, pids}`), None for a
  remote store; raises `RuntimeError` naming the refusal. `launch.stop(store)` → whether a set ran on
  this host (decided by `server.lock` and the record's host, refused for another host's set; all its
  holders stopped and `server.lock` free on return: it waits, within `store_stop_timeout_s`, until the
  lock can be taken, since an exiting process leaves its fd table before the kernel frees its flock;
  when Postgres misses its stop bound, the gateway and IAM still receive SIGTERM and the Postgres
  failure is raised after). `launch.status(store)` → the record while a server holds the state_dir
  (`{}` when it has none, so `store status` reports the set and `store stop` reaches it through
  `holders`), else None. `launch.serving(store)` → `{"iam", "gateway", "postgres"}` → bool; a conninfo libpq cannot
  use (PQping NO_ATTEMPT) raises `ValueError`. `launch.down(store, answer=None)` → the servers not
  serving (in `answer`, else asked now), in the order IAM, gateway, Postgres, each
  `"<IAM service|S3 gateway|Postgres> (<where>)"`.
  `launch.holders(store)` → pids of this user's processes holding `server.lock` (for stopping only).
  `health.check_store_servers` and `ready_problems` read `down` (`not answering: …`,
  `store_servers: not answering: …`). `python -m auto_research.store status` prints one line per
  server, `  <iam|gateway|postgres>: serving|not serving`, for a running set. Only a running set whose
  Postgres serves has its catalog asked for live keys: a local store whose servers are not running
  reads `live keys: catalog not read (its servers are not running)` (`store stop`: `not running`), one
  whose Postgres does not serve `… (its Postgres does not serve)` (`store stop` refuses it without
  `--force`, whether a run uses it being unknown), so neither waits the catalog's
  `store_catalog_retry_s`.
- `health.check_store_config`, `check_store_servers`, `check_store_admin`, `check_store_buckets`, async
  `check_store_catalog`: preflight items registered as `store_config` … `store_catalog`, each raising one
  `RuntimeError` naming every store's problem and what to do.
- `keys.issue(store, unit, role_class, run)` (async) → `Credentials`; `keys.revoke(store, unit, run)`
  (async), idempotent; `keys.RunKeys(run)`: `.issue(store, unit, role_class)` (the unit's role, from its
  definition's `reach.stores`), `.held()`, `.revoke(unit)`, `.revoke_all()` (last issued first, idempotent; every
  key attempted, failures raised together), `.pending()` (anything left to revoke). A `RunKeys` holds a
  unit from before its issue starts, so an issue that fails or is cancelled part-way is revoked again at
  the run's end. A remote store raises `NotImplementedError` (the `aws_sts` adapter is not built). An
  issue that fails part-way revokes what it made; a rollback that fails too is noted on the raised
  error. A revoke marks every live S3 key the catalog records for the principal revoked (also keys an
  earlier revoke deleted while the catalog did not answer).
- `keys.revoke_principal(store, name)`, `keys.live_runs(store)` → `{run: [principal, ...]}` of live keys,
  `keys.revoke_run(store, run)` → the principals revoked (every one attempted, failures raised together).
- `python -m auto_research.store status|start|stop|revoke|human-password|clear-flag|move-current|retire|ingest|produce|ci-sweep [options]` (`ci-sweep`: see "Life and leftovers" under CI)
  (`__main__.main(argv)`; `start`, `ingest`, `produce`: `## Migration and ingest` below). The human's own acts run as its own login (`catalog.HUMAN_ROLE`, `ar_human`),
  whose password is typed at a prompt (`getpass`) or read from `--password-file`, never from `.env`:
  `human-password --store NAME` sets it (through the admin role, a SCRAM verifier only; a password file
  must be its owner's only (mode 600) and its line ending is dropped); `clear-flag
  --store --recipe --flag --reason` clears a live flag (`catalog.clear_flag`); `move-current --store
  --bucket --kind --subject --recipe --reason` is a pointer override; `retire --store --recipe --reason` takes a
  product out of the store to free its space (`## Retiring a product` below). `revoke --run ID` revokes every key of run `ID`; without `--force` it refuses
  a run whose process holds its run lock (`run_lock.held`), and goes ahead otherwise (row L: the lock is per
  host on an NFS data dir mounted `local_lock`, so a run of another host reads as not running).
- Issues and revokes of one principal take turns on a Postgres advisory lock of its name (two launches
  sweeping one dead run collided in `ALTER ROLE`); a key or catalog row another revoke removed first
  passes.
- Invariant: no secret value is held in config, logged, or put on a command line.

## Catalog
The catalog (`catalog.sql`, `catalog.py`): the store's mutable facts in Postgres.

### Purpose
The catalog holds every mutable fact about the store's objects in one Postgres schema, `catalog`:
- products, named by recipe hash, with their claim state;
- the object versions each product wrote;
- the "current" pointer per (bucket, kind, subject), with its append-only history;
- which agent and run hold which key;
- an append-only event log.

Bytes and version ids live in S3. Agents write the catalog only through SECURITY DEFINER functions, which name their caller by `session_user`.

### Architecture
```
agent tool (toolkit helper, psycopg, its own login role)
   └─ SELECT catalog.claim(recipe) ─► claimed │ in_progress │ reuse │ failed │ nondeterministic
      PUT to the recipe-named key (If-None-Match:*), then
      SELECT catalog.commit(hash, objects, toolkit_commit, env_fingerprint)   or   catalog.fail(hash, reason[, true])
runtime reconciler (login in `reconciler`), through catalog.py
   └─ verify(hash, outcome, reason) · adopt_orphan(...) · move_current(bucket, kind, subject, hash, expected_seq, reason)
human (bootstrap superuser, or a login in `owner`): owns the schema; rolls back with move_current
```
- **Roles** are cluster-wide NOLOGIN groups:
  - `owner` owns the schema, every table and every function;
  - `reader` has SELECT on every table and EXECUTE on recipe_hash / generation_at;
  - `producer` = reader + EXECUTE on claim / commit / fail;
  - `reconciler` = reader + EXECUTE on verify / adopt_orphan / move_current / flag / record_check / stamp_flags,
    and on retire / retire_done, which it may run only for a unit (`unit` given; `_as_reconciler`, module retire).
  - the human's login (`ar_human`, in `owner`) runs clear_flag, and retire and retire_done with no `unit`,
    which check that login themselves (`_as_human`); no class holds EXECUTE on clear_flag.

  No class has INSERT, UPDATE or DELETE on a table. EXECUTE is revoked from PUBLIC on every catalog function, and on any function `owner` creates later (default privileges).
- **One catalog per cluster.** The roles are cluster-wide, so `check_schema` treats a login holding a class with no live credential in this catalog as a fault.
- **Product state machine** (`product.state`):

  | From | Event | To |
  |---|---|---|
  | — | claim | `claimed` (lease, wall clock) |
  | `claimed` with a live lease | the same owner claims again | `claimed` (renew: same generation and claimed_at) |
  | `claimed` with an expired lease | the same owner claims again | `claimed` (restart; generation + 1) |
  | `claimed` with an expired lease | another agent claims | `claimed` (takeover; generation + 1) |
  | `claimed` | its owner commits | `committed` |
  | `claimed` | its owner fails it (the helper on an exception; the runtime, as the unit's own login, at the close of the call that claimed it or the open of the unit's next call, `records.RELEASE_REASON`) | `failed` or `nondeterministic` |
  | `failed` with no objects | claim | `claimed` (retry; generation + 1) |
  | `committed` or `verified` | the reconciler's verify | `verified`, `failed` or `nondeterministic` |
  | `claimed` with an expired lease | adopt_orphan | `committed` |
  | `committed`, `verified`, `failed`, `nondeterministic`, or `claimed` with an expired lease | the human's retire | `retired` (final; claim answers `retired`) |
  | the same, not `nondeterministic` (the human decides it, review F3) nor `toolkit_commit` `human-ingest` | a unit's retire (the runtime's reconciler login, `unit` {run, instance}) | `retired` |
  | `retired` by a unit (its latest `retire` event's `by` is not null), its deletion recorded (a `retire.deleted` event after that retire) | claim | `claimed` (reproduce; generation + 1, event `claim.reproduce`) |
  | `retired` by a unit, its deletion not yet recorded | claim | `retired` (event `claim.retired`; the reason says the deletion is under way and the recipe is made again once it is recorded; review F1) |

  - **Terminal states:** `failed` with objects and `nondeterministic`. Their objects hold the recipe's create-once keys. Claim answers with the state and its reason, and the human decides.
  - **A commit after the lease expired** is accepted as long as no other agent took the claim over.
  - **A producer's own `fail` is final** (ruling 11-10). Nothing it stored is adopted over it; a later claim retries in a new generation.
  - **Generation** (`product.generation`, ruling 11-10). It names the production: 1 for the first claim, and + 1 for each takeover, retry, or restart by its owner after expiry; renewing a live lease keeps it and `claimed_at`. `claim` answers it, and the helper (S8) writes the production into `<short hash>.<n>/` (n omitted for 1). A new production therefore never meets an abandoned one's create-once keys; the abandoned folder stays and the reconciler flags it.
- **"Current"** is keyed by (bucket, kind, subject): two buckets may use one subject string for different things. It always points at a verified product of its bucket, or at nothing.
  - A product's `bucket` is the one bucket its objects lie in, set when they are recorded (commit, adopt_orphan). Objects naming two buckets (or two stores) are refused (22023): one bucket of one store per product.
  - `move_current` reads the product `FOR SHARE` and compares-and-swaps on `seq`. `expected_seq` = 0 means "no pointer yet". On a mismatch it moves nothing and returns the winner.
  - When `verify` demotes the current product, the pointer moves in the same transaction back to the latest product in its history that is still verified, or to NULL. Each such move is a history row and an event.
  - The human rolls back with the same call.
- **Product identity** is `catalog.recipe_hash(recipe)`, the sha256 of the recipe's jsonb text. jsonb fixes key order and spacing; it does not equate `2` with `2.0`, so the helper normalises numbers.
  - A recipe holds exactly kind, subject, tool, algorithm_version, settings and inputs.
  - Each input is `{store, bucket, key, version_id}`, kept in the tool's order.
  - The toolkit commit and the environment fingerprint are provenance, given at commit. They are never part of identity.
- **Append-only:** object, retired_object, current_history, event, object_check and product_flag refuse UPDATE, DELETE and TRUNCATE by trigger, for every role, with one exception: a retire moves its product's `object` rows into `retired_object` (coordinator's call C1, every retire, the human's too). `object`'s triggers (`object_change`, per row and per statement) let a DELETE through only while `catalog.retire` names the product it retires in the transaction-local setting `catalog.retiring`, and only for a row of that product, already `retired`, that `retired_object` holds. So a reader of `object` (the toolkit's `data_catalog`, `_objects`, `claim`'s `reuse`, the reconciler) sees only versions the store holds, and `retired_object` keeps every retired version with its `retire` event's id.
- **Schema versions** (`catalog.sql` version 1, `catalog_2.sql` version 2: the retired product;
  `catalog_3.sql` version 3: a unit's retire, `retired_object`, the reproduce claim; `catalog_4.sql` version 4:
  a flag, an object row and a retired row record their generation). A fresh install runs
  all four and records version 4; an older catalog gets each upgrade past its version, in one transaction
  under an advisory lock, recording each version it passes (`apply_schema`; `launch.start` applies it on a
  set that already serves too, so the next launch upgrades a running catalog). The version-3 upgrade moves
  the rows of every product retired under version 2 into `retired_object` under its latest `retire` event.
  The version-4 upgrade gives each existing row its generation from the events that wrote it
  (`generation_at`): a stamp, its earliest `stamp_flags` event naming its receipt and flag; an object row,
  its product's latest `commit` or `adopt_orphan`; a retired row, the latest one before its `retire` event.
  The append-only row triggers are disabled for that backfill only, inside the transaction; a row no event
  explains stops the upgrade (coordinator's call C2: its generation is never guessed).
  `check_schema` refuses an older catalog, naming `start` as the upgrade. `catalog.claim` lives in
  `catalog_3.sql` (replacing `catalog_2.sql`'s, which answers every retired recipe `retired`), with
  `_retire_deleted(hash)` (whether a `retire.deleted` event follows the latest retire), which `retire_done`
  reads too.
- **Locks:**
  - claim, commit and fail lock the product `FOR UPDATE`.
  - verify locks it `FOR NO KEY UPDATE`, which blocks `move_current`'s `FOR SHARE` read of the same product. It does not block a history row's foreign-key check, so the two cannot deadlock.
  - A claim inside an open transaction holds the row until that transaction ends. Callers use autocommit.

### Interfaces / Contracts
**SQL: the producer.** Callable by members of `producer`; the toolkit's helper (S8) calls these.

| Function | Returns, and refusals |
|---|---|
| `catalog.claim(recipe jsonb, lease interval DEFAULT '1 hour') → jsonb` | `{status, recipe_hash, …}`, with status one of: `claimed` (owner, lease_until, generation); `in_progress` (owner, lease_until, generation); `reuse` (state, owner, objects[]); `failed` (reason); `nondeterministic` (reason). Refuses a malformed recipe, or a lease outside (0, 1 day], with SQLSTATE 22023. |
| `catalog.commit(hash, objects jsonb, toolkit_commit, env_fingerprint) → jsonb` | `{status: committed, recipe_hash, objects}`. `objects` is a non-empty list of `{store, bucket, key, version_id, sha256 (64 lower hex), size (integer bytes)}`. Refusals: no claim, or not claimed (22023); the claim is held by another agent (42501); empty provenance or a bad object (22023); a version already recorded (23505). |
| `catalog.fail(hash, reason, nondeterministic boolean DEFAULT false) → jsonb` | `{status, recipe_hash}`. The caller must hold the claim (42501 otherwise), and a reason is required (22023). |
| `catalog.recipe_hash(recipe jsonb) → text` | Callable by `reader`. |

`claim` also answers `retired` (reason) for a product the human retired: never made again under that
recipe. A product a unit retired is claimed again (`claimed`, generation + 1, event `claim.reproduce`, a
production-starting action): the same tool makes it again in a new folder, and its `reuse` answer then names
only the new versions (the retired ones are in `retired_object`).

**SQL: the reconciler.** Callable by `reconciler` (and the owner); wrapped in Python below.

| Function | Returns, and refusals |
|---|---|
| `catalog.verify(hash, outcome DEFAULT 'verified', reason DEFAULT NULL) → {status, recipe_hash}` | Only for a product that is committed or verified. Outcomes other than `verified` need a reason. |
| `catalog.adopt_orphan(hash, objects, toolkit_commit, env_fingerprint, producer, reason, generation) → {status: committed, …}` | Only for an expired claim (a producer's `fail` is final), at that generation (checked under the row lock). `producer` must equal the claim's owner. |
| `catalog.move_current(bucket, kind, subject, hash, expected_seq, reason) → {status: moved \| mismatch, current: row \| null}` | Only for a verified product of that (bucket, kind, subject). A reason is required. Onto a product carrying a live flag on its own generation (`live_flag` at `product.generation`) only the human's own login moves it (`_as_human`); the reconciler and the runtime's superuser are refused (22023). `moved_by` is the authenticated login. |
| `catalog.flag(action, hash, detail jsonb) → boolean` | Logs the reconciler's finding as event `flag.<action>` (S6). Idempotent: an identical flag (action, hash, detail) already logged is not logged again, and the call returns false. Refuses an action that is not lower-case words joined by dots, or a detail that is not an object (22023). |
| `catalog.record_check(store, bucket, key, version_id, size, mtime, sha256) → void` | Records that the reconciler hashed this version at this size and LastModified (`object_check`, S6). |
| `catalog.stamp_flags(hash, flags text[], receipt, generation integer) → integer` | Stamps a call receipt's flags (`failed`, `synthetic`, `undeclared_write`, `unverified`) on production `generation` of a product that call made (`product_flag`, S5): locks the product `FOR UPDATE`, one row per new (product, generation, flag, receipt) and one `stamp_flags` event (flags, receipt, generation); a current product is demoted (`_demote`, as `verify` does) only when `generation` is the product's own: a late stamp on an earlier production leaves the pointer. Returns how many were new. Refuses an unknown product, a generation NULL or outside 1 to `product.generation` (the message names "generation"), an empty or unknown flag list, an empty receipt (22023). The three-argument form is gone (version 4). |
| `catalog.generation_at(hash, event bigint) → integer` | The generation the latest claim event of `hash` at or before event id `event` names (`claim` → 1; `claim.retry`, `.takeover`, `.restart`, `.reproduce`, `.renew` → its `detail.generation`), NULL when no claim precedes it. EXECUTE for `reader` (so every class); the stamper reads a call's window with it and the version-4 upgrade backfills with it. |
| `catalog.clear_flag(hash, flag, reason) → {flag, receipts}` | The human's own login only (`_as_human`: the login that authenticated, `system_user`, is a non-superuser member of owner and is the session user, so `SET SESSION AUTHORIZATION` by the runtime's superuser is refused; no class holds EXECUTE, so the reconciler, producer and reader logins are refused too; 42501); the clear row records the authenticated login: appends a `cleared` row (no generation) with the reason and a `clear_flag` event naming every receipt whose stamp it covers (each stamp since the last clear, whatever generation it names: main's ruling, a clear covers the flag on every generation up to now). Refuses a blank reason, an unknown product, and a flag live on no generation of the product (22023). Leaves the pointer alone: the next pass may promote the product. |

**SQL: retiring** (the human's own login with no `unit`; the runtime's reconciler login, for a unit, with one).

| Function | Returns, and refusals |
|---|---|
| `catalog.retire(hash, reason, replacement, expected_seq, unit jsonb DEFAULT NULL) → {status: retired \| mismatch, recipe_hash, previous_state, objects, pointer, by}` | The caller (`_retire_caller`): `unit` NULL, the human's own login only (`_as_human`, 42501 "… is not the human's own login"); `unit` given, a login in `reconciler` only (`_as_reconciler`: authenticated, not a superuser, not impersonated; 42501 "… is not the runtime's reconciler login"), `unit` exactly `{run, instance}`, non-empty strings (22023). State `retired`, `product.reason` the reason, one `retire` event (actor the calling login; reason, previous state, every object, the pointer move, `by`: the unit or null), and the product's `object` rows moved into `retired_object` under that event, in the same transaction. When the product is current, its pointer moves to `replacement` (compared-and-swapped on `expected_seq`; a mismatch changes nothing), one history row and one `move_current` event (its reason naming the human or `<instance> of run <run>`), `human_override` false; `replacement` must be a verified other product of that (bucket, kind, subject), unflagged on its own generation, or NULL. Refuses a blank reason, an unknown product, a live claim (an expired one may be retired: a late commit, fail or adopt needs `claimed`), an already retired one, and, for a unit, a product the human ingested (`toolkit_commit` `human-ingest`, "ingested by the human") (22023). |
| `catalog.retire_done(hash, deleted jsonb, absent jsonb, unit jsonb DEFAULT NULL) → {status: deleted, …}` | The same caller rule; the caller's kind must be the one the latest `retire` names (`by` null: the human; a unit: a reconciler login with `unit`; 42501 otherwise). One `retire.deleted` event naming the versions deleted and those already gone. Refuses a product not retired, or whose deletion is already recorded after its latest `retire` (22023). |

**Tables** (SELECT for `reader`):
- `product` (… `generation`)
- `object` (store, bucket, key, version_id, sha256, size, recipe_hash, created_by, created_at, generation): the versions the store holds; `generation` (> 0) the production that recorded the version (`commit`, `adopt_orphan`: `_insert_objects` writes the product's generation)
- `retired_object` (the same columns, plus `retire_event`: the `retire` event that moved the row; unique per version; `_move_retired` keeps the generation): every version a retire took out of `object`
- `current`
- `current_history` (both with `human_override`: a move by the human's own login, never a demotion)
- `credential` (kind `s3` | `postgres`, key_id, agent, run, issued_at, revoked_at; at most one live row per key)
- `event` (at, actor = session_user, action, recipe_hash, detail; indexed on (action, recipe_hash))
- `object_check` (store, bucket, key, version_id, size, mtime, sha256, checked_by, checked_at): the reconciler's hashes; the latest row per version is the baseline of the cheap check
- `product_flag` (recipe_hash, flag, action `stamp` | `cleared`, receipt `<run>/<handle>` (a stamp), reason (a clear), stamped_by, stamped_at, generation (a stamp: the production it is for, ≥ 1; a clear: NULL); unique per (product, generation, flag, receipt)): the history of the provenance marks each production of a product carries from the calls that made it (S5) and the human's clears
- view `live_flag` (recipe_hash, generation, flag, receipt, stamped_by, stamped_at): per (product, generation, flag), the latest stamp with no `cleared` row of that (product, flag) after it: the flags that count, for readers (at the generation that recorded the version read) and for promotion (at the product's own generation: `_demote`, `move_current`, `retire`'s replacement)
- `schema_version`

**Python** (`auto_research.store.catalog`). Every connection argument is a `psycopg.AsyncConnection` in autocommit mode.
- `connect(conninfo, **kwargs) -> psycopg.Connection`, `async aconnect(conninfo, **kwargs) ->
  psycopg.AsyncConnection` (`with catalog.connect(...) as conn`, `async with await catalog.aconnect(...) as
  conn`): every catalog connection of `store/` and of the run's launch step (`graph/runtime.start_run_stores`)
  opens through one of them (D7, row C1; a guard test reads the source). `kwargs` go to psycopg;
  `connect_timeout` is `max(1, ceil(store_connect_timeout_s))` unless given (libpq takes whole seconds and
  waits for ever without one; psycopg raises anything under 2 s to 2). The wheels decide whether the server
  answered: psycopg's `ConnectionTimeout` did not; any other failed connect is read by libpq's ping
  (`PQping`) on the same target, `NO_RESPONSE` or `REJECT` (none listens, or it starts, stops or recovers)
  did not, `OK` (a refusal) and `NO_ATTEMPT` (our bug) are raised at once as psycopg's own error. Only no
  answer is retried, by tenacity (`wait_exponential_jitter`, `stop_after_delay(store_catalog_retry_s)`), then
  raised as `records.StoreUnreachable("the catalog at host=… port=… dbname=… did not answer within <s> s")`;
  a statement is never re-run. Settings are read at each call.
- `apply_schema(dsn)` installs the catalog, or confirms it is at `SCHEMA_VERSION`. The dsn is a superuser connection.
- `check_schema(dsn)` is the preflight check:
  - the schema is at `SCHEMA_VERSION`;
  - the four roles exist, are NOLOGIN and are not superusers;
  - every login in reader, producer or reconciler has a live postgres credential;
  - the human's login `HUMAN_ROLE` exists as a LOGIN, INHERIT member of owner and of no class, with no
    superuser, createrole, createdb, replication or bypassrls attribute (`apply_schema` creates it,
    without a password, at the store's first start, and on an existing catalog that lacks it);
  - no other login is in owner.
- `set_human_password(conn, password)` (superuser connection; a SCRAM verifier hashed client-side).

  It raises `CatalogError`.
- The key adapter (S4) uses a superuser connection:
  - `issue_role(conn, *, name, role_class, run, password, valid_until)`: the role is LOGIN, in that class, with a SCRAM verifier hashed by libpq and VALID UNTIL. A role issued in an earlier run is re-enabled, and its settings and other classes are reset. A role this catalog never issued is refused.
  - `end_role(conn, *, name)`: commits NOLOGIN and the revoke, then terminates the role's sessions, and raises if any remain.
  - `record_credential(conn, *, key_id, agent, run)` and `revoke_credential(conn, *, key_id)`: S3 access keys.
- The reconciler (S6), as a reconciler login: `verify`, `adopt_orphan`, `move_current`; it calls `catalog.flag` itself.
- Reads: `product`, `objects(recipe_hash)`, `current(bucket, kind, subject)`, `current_history(bucket, kind, subject)`; `move_current(conn, bucket, kind, subject, recipe_hash, expected_seq, reason)`.
- **Recency is a sequence, never a clock** (user ruling 2026-11-30: the host's wall clock steps backwards
  under load, seen 2.7 s on WSL2). Every "newest", "after" and "during" the catalog's readers judge compares
  ids of one identity sequence; `claimed_at`, `moved_at`, `created_at` and `event.at` stay readable records
  only. A product's recency is the id of its latest production-starting claim event
  (`PRODUCTION_ACTIONS`: `claim`, `claim.retry`, `claim.takeover`, `claim.restart`, `claim.reproduce`; a renew continues a
  production and adoption keeps it, as `claimed_at` did): `claim_seq_sql(alias)` (SQL),
  `claim_seq(conn, hash)`. A pointer move's recency is the id of its `move_current` event (every move,
  demotion and retirement logs one naming bucket, kind, subject and seq): `move_seq(conn, pointer)`, which
  raises `CatalogError` naming the pointer when no event records it (never a silent 0). No
  schema change: the event and object ids already exist. Leases stay on the wall clock (a duration, not
  an order).
- Retiring: `retire(conn, recipe_hash, reason, replacement, expected_seq, unit=None)`, `retire_done(conn,
  recipe_hash, deleted, absent, unit=None)` (`unit` a dict `{run, instance}`, sent as jsonb),
  `retirement(conn, recipe_hash) -> {at, by, unit, reason, objects, deleted_at} | None` (the latest retire of
  a retired product: `by` the acting login, `unit` the unit or None for the human, `deleted_at` of a
  `retire.deleted` after that retire), `retired_objects(conn, recipe_hash) -> [row]` (the `retired_object`
  rows the latest retire moved).

### Dependencies
- `psycopg` 3 (with `psycopg.sql`, `rows.dict_row`, `types.json.Jsonb`, `pq.PGconn.ping`); `tenacity` (the
  connection retry of `connect`/`aconnect`).
- Postgres 17 from conda-forge, started by `store/launch.py` (S1).
- `catalog.sql` and `catalog_<n>.sql` are read beside the module. A non-editable install needs it declared as package data (`[tool.setuptools.package-data] auto_research = ["store/*.sql"]`).
- Used by: S1 (`check_schema` in preflight, `apply_schema` at first start), S4 (roles and credentials), S6 (reconciler), S8 (the SQL functions, from the toolkit helper).

### Dictionary-level reference
| Symbol | Meaning |
|---|---|
| `SCHEMA_VERSION` | The version this code installs and reads (3). |
| `connect`, `aconnect` | A catalog connection with the store's connect timeout, retried while the server does not answer (PQping), then `StoreUnreachable`; see Python above. |
| `SCHEMA_SQL` | Path of `catalog.sql` (version 1). |
| `UPGRADES` | `{2: catalog_2.sql, 3: catalog_3.sql}`: each later version's upgrade, applied in order. |
| `ROLE_CLASSES` | The classes a login may join: `("reader", "producer", "reconciler")`. |
| `CATALOG_ROLES` | `ROLE_CLASSES` plus `owner`. |
| `CatalogError` | The catalog is missing, at another version, its roles are wrong, or a role request was refused. |
| `apply_schema`, `check_schema` | See Interfaces. |
| `issue_role`, `end_role`, `record_credential`, `revoke_credential` | See Interfaces. |
| `verify`, `adopt_orphan`, `move_current` | Each runs one SQL call in its own transaction and returns the function's jsonb as a dict. |
| `product`, `objects`, `current`, `current_history` | Rows as dicts, read through `dict_row`. |
| `PRODUCTION_ACTIONS`, `claim_seq_sql`, `claim_seq`, `move_seq` | Recency by event id (Interfaces). |
| `retire`, `retire_done`, `retirement`, `retired_objects` | Retiring, the human's or a unit's (Interfaces). |

### Residuals (accepted limits)
- **Committed keys are not tied to the recipe.** Nothing in the catalog checks that an object's key lies under the recipe's `<kind>/<subject>/<short hash>/` folder. The producer policy allows writes on every key of the store's buckets, and create-only is the toolkit helper's `If-None-Match:*`, not the policy's (ruling option A); the helper, the CI pipeline's `layer_b.returns.store` and the reconciler bound this.
- **Input versions are not checked against recorded objects.** An input naming a version that no object row holds, `"latest"` for instance, is accepted. The helper always resolves a version id.
- **A Postgres login lives at most `keys.ROLE_VALID_FOR` (7 days, VALID UNTIL; accepted, coordinator
  ruling 6).** A run longer than that loses new catalog sessions (a REPL restart included); its open
  sessions go on. The run's end revokes earlier.
- **A dead run's Postgres session that outlives `end_role`'s 5 s terminate is not revisited**: the login
  is NOLOGIN and its credential row revoked first, so the sweep no longer lists it (the jail's
  `--die-with-parent` normally ends the tool processes with their runtime).
- **Keys of a run with no lock file here are never swept**: a run of another runtime dir, one from before
  the run lock (row L),
  a deleted ledger, the reconciler CLI's `cli-<pid>` logins (S6; those expire within the hour). S3 keys
  have no expiry; `status` lists them and `revoke --run` ends them.
- **A sweep and a resume of the same run can overlap**: liveness is checked again before each
  principal is revoked, and a resume holds its lock before it issues anything, so the window is
  the few milliseconds of one principal's revoke.
- **VALID UNTIL binds only password authentication.** Under trust or peer authentication, `end_role` is the real expiry.
- **An agent can change its own role's password and settings.** These are reset at the next issue.
- **An agent login may create temporary tables and large objects** (Postgres grants `TEMP` and large-object
  creation to every role by default; main's ruling on row S1, 2026-12-04: no fix under the honest-agent threat
  model). They hold no catalog fact; temporary tables end with the session.
- **An agent session can hold row locks** (`SELECT … FOR SHARE` needs only `SELECT`), stalling the runtime's
  catalog updates on those rows until the session ends; agent logins have no statement or idle timeout (row S1
  review, honest-agent threat model).
- **`fail(..., nondeterministic := true)` is terminal for its recipe.** Only the owner reverses it.

## Catalog query (item S9): dropped (row D1, user ruling 2026-12-04)
`query.py` and the `catalog_query` tool are gone: the catalog is read by the toolkit's catalog tool
(`data_catalog`, `returns: "navigation"`, SR1), run in a unit's REPL on its own keys, whose answer is
the store's records. A receipt an earlier run minted under `catalog_query` still reads as navigation
("a catalog listing", `provenance.store.NOT_EVIDENCE_NAMES`). Every unit naming a store executes (row E1)
and reads the store through its toolkit's tools; its view of the store's records
(`units.wiring.store_records`) also checks a brief's `validation_data` exists.

## Records (receipts from the store's records, item S5)
`records.py`: what one unit's toolkit call read and wrote in a store, from the store's own records,
never from the tool (plan `PLAN_0b_formal.md` S5; research `s3/write_events/SYNTHESIS.md`).
```
StoreRecords(agent=<principal>, run, writable=writable_area([...]), reconciler, producer)
                                                       one per unit (units.wiring, S4)
  bracket(declared, given):  [unit lock: one call of a unit at a time]
    before  ListObjectVersions under each writable Area (admin client) · access-log size per store
            release (producer only): every product still `claimed` by the unit's login → catalog.fail
    ...the call runs...
    after   ListObjectVersions again → new versions / delete markers / removed versions
            access log since the offset → lines by the unit's keys (catalog.credential: agent, run)
              GetObject ?versionId=…  → a pinned read          PutObject/Copy/CompleteMPU/Delete(s) →
                                                                which listed changes are this call's
            every new version and every read hashed by the runtime (GET by version id, SHA-256)
            release again (producer only)
  → CallIO(reads: [InputFile basis object], writes: [StoreObject], flags, notes)
```
- **Attribution.** With an access log, a new version is the call's only when a successful
  PUT-like line (Put, Copy, CompleteMultipartUpload) by one of the unit's keys names its key; a delete
  marker or a removed version only when a `DeleteObject` line names it, or a `DeleteObjects` line
  (which names no key) is in its bucket: a shared area holds other units' writes too. When another
  key also wrote that key in the window, or the key gained more versions than the unit's lines, the
  versions are not attributed and the call is `unverified`. A line with no readable status counts
  as succeeded; a log line that is neither a request nor the gateway's `log starts` header (a key
  holding a newline splits its line) marks the call `unverified`. A store whose read record is
  `none` (remote) gives every listed change to the call, and its reads are the call's pinned
  `record` arguments. The unit's keys come from the catalog on every call with log lines; a failed
  query falls back to the keys an earlier query found; none known marks the call `unverified`.
- **A claim does not outlive the call that opened it** (main's ruling, module flag_generation G3). The
  helper claims, stores and commits within one tool call and gives its claim up on any exception, but a
  call the sandbox kills (a timeout's SIGKILL) never runs that `fail`: its claim would stay live for its
  lease (an hour) with the call's `failed` stamped on its generation, and a retry by the same unit within
  the lease would renew that generation, so its clean commit would read `failed`. At each call's open
  (after its listing, before the window opens and the call runs) and again at its close (after the window is read and the
  call's records are taken), `_release` gives up, through the unit's own catalog login (`producer=`, the
  unit's `store.keys.Credentials`, passed by `units.wiring.store_records` for a producer), every product
  of its store still `claimed` by that login's principal (`catalog.fail`, reason `RELEASE_REASON`, "the
  call that claimed it ended without a commit"; the connection bounded as the window's read is,
  `statement_timeout` (`store_statement_timeout_s`, 10 s), which bounds a wait on the row lock too). The unit runs one call at a time (the bracket's lock), so
  every claim its login holds at a call's open or close belongs to an ended call. A fail refused because
  the product is no longer claimed or no longer this login's (a commit that landed first, a takeover) is
  skipped. At the close, a catalog that does not answer, or refuses otherwise, leaves a note on the call's
  text ("… could not be given up yet …"; the call is not marked `unverified` for it); the next call's open
  gives the claim up before that call can renew it (review F1: a retry as the next call would otherwise
  renew the failed generation). At the open the call does not run: `StoreUnreachable` when the catalog
  did not answer, `StoreRecordError` for a refusal it answered. The fail events lie outside every call's
  window, so no call's stamps read them. A view built without a producer login (a reader, the CLI, the CI
  recorder, a test that builds the view by hand) releases nothing. Cost: a killed call's uploaded but
  uncommitted bytes are never adopted (the product is `failed`, its folder flagged by the reconciler as an
  orphan). A complete production a runtime left claimed when it died is adopted only when the run is not
  resumed within the claim's lease: a resumed run's first call of that unit gives the claim up. Residuals:
  the refused-fail skip is untested (it needs a race); a unit that ends with a release still pending
  leaves the claim live until its lease ends, blocking other units' claims of that recipe, unless a
  resume's first call covers it.
- **Flags.** A write in a store the tool's manifest does not name in `writes` (`declared` False), a
  removed version, or a mutating log line the listing does not show → `undeclared_write`. A listing,
  log, catalog or hash that fails, a read naming no version, or bytes whose store SHA-256 disagrees →
  `unverified`. A read in a `synthetic_buckets` bucket → `synthetic`. A write over the key's latest
  version names it (`StoreObject.overwrote`).
- **Hashes** are the runtime's, cached per process by (store, bucket, key, version id, size, last
  modified): an edit in the store's folder keeps the version id and changes size or time (probe P9),
  so it is hashed again; the client validates the store's checksum on the GET, and a stored
  full-object SHA-256 is compared with ours.
- **Flags across runs** (coordinator rulings 11-10). After a call's receipt is minted, the flags the
  call earned itself (`CallReceipts.own_flags`: `failed`, its own store records' `undeclared_write`,
  `unverified` and direct `synthetic`) are stamped on every product the call made; a flag it carried
  (from its reads, `CallIO.carried`, or its parents) is stamped only where the product's recipe inputs
  do not yield it through ancestry (`_derivable`: a read that is no recipe input, a parent outside the
  catalog), so a flag derivable upstream stays derived and a clear there reaches every descendant. They
  go (`stamp_flags` → `catalog.stamp_flags`,
  receipt `<run>/<handle>`), one stamp per (product, generation): the product and generation recording each
  of its writes (catalog `object` rows), and every product the
  unit's catalog login claimed, committed or failed in the bracket's window (`catalog.event` ids above
  the last id read before the call, up to the last id read after it; never clock times) at the generation
  its claim named at that event (`catalog.generation_at`), so a
  product stored but never committed (adopted later, at that generation), a production given up and
  writes the bracket could not attribute are stamped too (the call's close then gives a claim it left
  held up, at the same generation, its stamp unchanged; a runtime that died first and was not resumed
  within the lease leaves it to adoption, which inherits the stamp). A stamp that fails is retried with the next
  call's, still naming the generation the failed call made: a give-up's `failed` stays on its own
  production and the retry that commits reads clean (step 7, module flag_generation). Stamped through the
  runtime's reconciler login (`reconciler=`, `units.wiring.run_reconciler`; the admin role when none,
  a test or the CLI). Every read looks its version up (`_lineage_flags`: catalog `object` ∪ `retired_object`
  → (product, generation), then each recipe input version's (product, generation), transitively, so a
  retired ancestor's flags still reach a reader; `_stamp` and `_recorded_by` read both tables too) and
  carries onto the reading receipt the flags live on any of those productions (a flag stamped on another
  generation of the same product is not carried), `synthetic` when any of them wrote or read in a synthetic bucket, and
  `unverified` when one is `failed` or `nondeterministic` (the reconciler's check failed it). A lookup
  that fails marks the read `unverified`. The unit's keys are read through the same login.
- **Before a call.** `current_version` pins a record without a version (`provenance.inputs.CurrentVersion`);
  `version_problem` refuses a named version the store does not hold (HEAD; ruling d); both refuse a
  version a retire took out (`retired_object`), deleted yet or not, in the store's words (`retired`: "<store>
  <bucket>/<key> version <v> was retired by the human on <date>: <reason>; read another product …", or for a
  unit's retire "… was retired by <instance> of run <run> on <date>: <reason>; make it again with the tool
  that made it, or read another product …"; a `RetiredText`, or
  `RetiredRecord` from `current_version`), read from the catalog first (a catalog that does not answer
  raises `StoreUnreachable`, a run incident; a refusal it answered is raised as itself); before a call (`guard.inputs.call_context`) a
  pin or named version the store does not answer, or not within `store_confirm_timeout_s`, is
  `StoreUnreachable` (main's ruling 2026-12-03);
  `store_location_problem` refuses a `path` argument inside a local store's root, state or socket
  folder (ruling a). A store that does not answer the listing before a call (`unanswered`, once the
  client's attempts are spent) is `StoreUnreachable`, a run incident, as its catalog half is (D8, main's
  ruling 2026-12-03); a store that answers with a refusal refuses the call (`StoreRecordError`); either
  way the call does not run. After the call nothing raises: what is lost marks the record `unverified`.
- **Did not answer** (`records.unanswered(exc)`; user ruling 2026-12-03: the wheels' own signals, no
  classifier of ours): after botocore's standard-mode retries, its transport errors (`ConnectionError`,
  `HTTPClientError`: endpoint, connect or read timeout, connection closed, proxy, SSL) did not answer; HTTP
  draws the rest (main's ruling, review F1): a `ClientError` with a 5xx status is the store failing, an
  outage too, and a 4xx (a 403, a 404) its answer; anything else is not an outage. A catalog
  statement did not answer when psycopg marks its connection `broken`; a catalog connection, when libpq's
  ping says `NO_RESPONSE` or `REJECT` (`catalog.connect`). `agents.react.brief_records`, `guard.inputs`
  and `_begin` read it. Residual (main's ruling, review F1): an IAM outage reaches a run only as a tool's
  own error (pre-call reads use the admin key). Observed on versitygw 1.11.0 (2026-12-03): with its IAM
  service killed, a unit key's request is answered 500 once its client's attempts are spent (the store
  failing, by the line above), an unknown key with IAM up 403, and the admin key, which needs no IAM,
  still lists.
- **Log parsing.** The gateway writes AWS's server-access-log format with the key unescaped (spaces
  allowed) and the request URI escaped: `parse_access_line` reads the object from the URI and accepts
  it only where the key field says the same; the window starts at a line boundary and ends at the last
  complete line (a line being written is another request's).
- **Residuals.** A process that outlives its call writes into the next call's window (the reconciler's
  sweep is the check); listing cost grows with the writable area (whole buckets for a producer); a
  rotated log during a call marks it `unverified`; the hash cache is per process, so each run hashes
  a version it reads again once; an edit in the store's folder that keeps both size and the
  one-second modification time hits the cache (probe P9's edits change both); the summary line names
  at most 12 versions (the receipt names all); a stamp still failing when the run ends is lost (its
  note was shown); a store without a read record gives every listed change to the call, so a flagged
  call stamps a concurrent product of another unit too (over-flagging; only local stores today); a
  wrong stamp (a call that committed a good product and failed after it) stays until the human clears
  it (`clear-flag`); a clear is not undone by a retry of the same receipt's stamp (one row per (product,
  generation, flag, receipt)), only by a stamp from another receipt or of another generation; a clear covers every receipt's stamp of that
  flag (the output and the event name them); a clear of `unverified` or `synthetic` does not reach
  readers that derive the flag from a failed state or a synthetic bucket (said in the output); receipts
  already minted keep what they carried, so within the run that minted them a descendant linked in-run
  still carries a flag cleared since; a flag carried from a non-catalog parent (a `$ref`) is stamped
  on the product, so a clear upstream does not reach it; the v4 upgrade gives a version-3 stamp the
  generation its `stamp_flags` event was logged at, so a stamp that version 3 delayed past the next
  call's retry lands on the retry's generation (over-flagging, once, at the upgrade); `unverified`
  derived from a failed state reads the product's state now, not the generation the version came
  from (a retired generation's readers carry its re-made generation's failure, and lose a failure a
  re-made generation replaced); the runtime's admin role is the cluster's superuser and could
  still act as the human (it can set the human's password and then log in as it): the human login and
  the authenticated-login checks separate the record from the runtime's own acts, not the power.

## Reconciler
`reconcile.py` (item S6): the runtime's pass that keeps a store's catalog true to its bytes.

### Purpose
- It verifies what producers committed.
- It adopts what they stored but never committed.
- It finds objects that changed or vanished outside the gateway (the human ruling on out-of-band edits).
- It moves each (bucket, kind, subject)'s `current` pointer forward automatically (the human ruling on "current").

The pass knows no layout. Buckets, kinds, subjects and keys are opaque strings the toolkit chooses.

### Architecture
```
reconcile(store, run=…, conn=reconciler login)            the runtime: each run's launch step (S4); the CLI
  1 sweep    ListObjectVersions (admin key) − object rows → HEAD each → x-amz-meta-recipe-hash
               no product / no metadata           → flag orphan
               live claim                         → pending
               expired claim                      → adopt_orphan the objects a complete recipe.json lists (+ it)
               failed (the producer's fail: final) → flag
               committed/verified, recorded key    → other bytes: verify(nondeterministic)   same bytes: flag
  2 verify   committed: runtime GET + SHA-256 of every object (recorded in object_check), then
               metadata · the store's full-object SHA-256 (HEAD, ChecksumMode) as a second check
             verified: the cheap check (listed · size · size+LastModified of the last object_check;
               a disagreement is hashed again and recorded)
               → verify(verified | failed, reason); a failed current product moves its pointer back (catalog)
  3 promote  per (bucket, kind, subject), in the declared buckets: newest qualifying (claim event id) → move_current(CAS on seq), forward only
check_store_integrity()   preflight store_integrity: the cheap check only, admin credentials, no writes
```
- **Login.** The runtime's launch step passes its own `reconciler` login (S4 `keys.issue(store, "reconciler", "reconciler")`).
  - Without one, `reconciler_session` issues `ar_reconciler_<run>` through `catalog.issue_role` and ends it with `end_role`.
  - Sessions of one login are serialised within a process.
  - The S3 side signs with the reconciler's own keys when the runtime passes them (`s3=`, S4's `keys.issue(store, "reconciler", "reconciler")`, a reader-class policy: list and pinned `GetObjectVersion`; least privilege, main's ruling). The admin key signs only for the CLI and the preflight item. boto3's checksum handling is off: the pass compares and hashes the bytes itself.
- **Snapshot discipline.** The largest object row id is read before the listing (`_last_object`; an id, never a clock).
  - A row missing from the listing whose id is larger (recorded after the listing began) is skipped. It is never judged "missing", so a producer committing during the pass is left for the next pass, whatever time its row records. A row inserted earlier but committed later may carry a smaller id; its bytes were stored before its commit began, so before the listing.
  - In the sweep, a committed product's rows are read again before a version is called an orphan.
  - A verdict refused because the product changed meanwhile (another reconciler, the human) is flagged as `verdict_refused`; it is never raised.
- **Every product is hashed once by the runtime** (ruling 11-10), at its first verify, so an edit before that verify is found whatever its size and mtime. The hash, with the size and LastModified listed, is recorded in `object_check`.
- **Edits on disk after that.** An edit outside the gateway keeps its version id and stored checksum, but changes the size and LastModified (probe P9).
  - The cheap check compares the listing with the last `object_check` row of the version. Any difference is hashed again and recorded, so a touched file with the same bytes is hashed once. A second version at a recorded key is judged the same way (hashed once).
  - A size or hash that disagrees with the row is `edited` when the version changed after its row was written or after its last hash, and `mismatch` otherwise (the producer's row named other bytes).
- **Adoption needs the completeness marker** (ruling 11-10). The helper writes `recipe.json` (`RECIPE_FILE`) last in a production's folder (`RecipeFile`: recipe_hash, generation, recipe, objects `[{key, version_id, sha256, size}]` in the file's own bucket). An expired claim is adopted only when:
  - one of its unrecorded versions is such a file for this recipe, at the claim's generation (checked again by `adopt_orphan` under the row lock), by the claim's owner, carrying `toolkit-commit`, `env-fingerprint` and the sha256 of its own bytes;
  - every object the file lists is among the unrecorded versions, with the listed size and sha256 and the same provenance.

  The listed objects and the file itself are adopted. Every other version of the recipe is flagged, including an abandoned generation's folder. A refused adoption is flagged only when the product did not get committed meanwhile (two reconcilers, or the producer's own late commit).
- **Qualifying for "current"** (ruling 11-10, `_Qualifier`). The product must:
  - be verified;
  - have its recipe's tool be a manifest key of a declared toolkit (`toolkit_contract.toolkits()`, read as data by `ToolkitRegistry`);
  - have its `toolkit_commit` be reachable from that toolkit's authoring branch (a missing branch is flagged `unqualified` once per pass) (`git merge-base --is-ancestor <commit> refs/heads/<authoring_branch>`, run by application code as `merge_flow` does). The runtime never looks at the human's trusted branch (ruling 11-10);
  - not be synthetic: no object of it, and no recipe input of it or of any ancestor product, lies in a store's `synthetic_buckets`;
  - carry none of `BLOCKING_FLAGS` (every receipt flag) live (`live_flag`: stamped, not cleared) on its own generation (`product.generation`), nor on the generation of any ancestor that recorded an input version (`_producer_of` answers the object row's generation; the flags the runtime stamped from the calls that made them, S5), and have no ancestor `failed` or `nondeterministic` (`_Qualifier.flagged`, cached per (product, generation)). A stamp landing after the qualifier read the flags is caught by `move_current`'s refusal; one landing after the promotion demotes the pointer (`stamp_flags`).

  "Failed" is excluded because only verified products are candidates.
- **Promotion rules** (approved by main, 11-10):
  - "Newest" is the product's claim event id (`catalog.claim_seq_sql`), the start of its production. It stays stable under adoption, unlike `committed_at`; `claimed_at` is only a record (user ruling 2026-11-30).
  - A pointer the human's own login (`catalog.HUMAN_ROLE`, `ar_human`) moved with `move_current` is a human override: `current.human_override`, set from `catalog._as_human()` (the authenticated login, never an impersonation). It holds until a product claimed after that move (its claim event id above the move's, `catalog.move_seq`) qualifies. A move by the admin role or any runtime login, and every demotion (`_demote`, whoever's session ran it), is the runtime's and holds nothing (main's ruling 11-10).
  - The pointer only moves forward: candidates are claimed after the current product (and after a human's move). A current product newer than every qualifying one stays, even when this run's toolkits do not qualify it, so runs with different toolkits never flip pointers back; the query is bounded by it.
  - On a CAS mismatch, or a refusal because the chosen product was demoted meanwhile, the pass re-reads the pointer and decides again, at most `PROMOTE_ATTEMPTS` (3) times; then it flags `promotion_contended`.
  - Every move is logged by `move_current` with its reason.
- **Flags** are the event log's `flag.<action>` rows (`catalog.flag`, idempotent) plus `Report.flags`. The actions are:
  - `orphan`;
  - `nondeterministic`;
  - `missing`;
  - `edited`;
  - `mismatch`;
  - `unreachable` (a HEAD or GET that failed: no verdict);
  - `unchecked` (a row in a bucket the store does not declare: no verdict);
  - `adopt_refused`;
  - `verdict_refused`;
  - `promotion_contended`;
  - `unqualified` (a toolkit's authoring branch is missing: nothing it made can become current).

  None is ever logged about a retired product (`_flag` skips every finding naming one; the verify and
  the integrity item never read it): its objects are deleted on purpose, present or gone. A listed version
  `retired_object` records is never swept (`_retired_rows`), so it is no orphan, second version or
  nondeterministic finding, also once a unit's retired product is made again; the qualifier's lineage
  (`_producer_of`) reads `object` ∪ `retired_object`, so a retired ancestor's flag still blocks promotion.

### Interfaces / Contracts
- `async reconcile(store, *, run, conn=None, s3=None) -> Report`. One pass, as described above.
  - `conn` is an autocommit connection as a `reconciler` login.
  - `s3` is the reconciler's own store keys (an object with `access_key_id` and `secret_access_key`, S4's `keys.Credentials`); without it the admin key signs.
  - Raises when a bucket cannot be listed: nothing is concluded from a partial listing.
  - S4 calls it at launch, before preflight (coordinator ruling Q2).
- `reconciler_session(store, *, run)` is an async context manager that yields that connection, issued and then ended.
- `async integrity_problems(store) -> list[str]` and `async check_store_integrity()`: the preflight item `store_integrity`, registered after `store_catalog`.
  - Read-only, with the admin S3 key and the admin catalog role.
  - It covers the rows of committed and verified products in declared buckets.
  - It raises one `RuntimeError` naming each object, and says that a reconcile pass marks the product failed.
- `main(argv)`: `python -m auto_research.store.reconcile [store …]` runs one pass per store and prints the report as JSON (for the human).
- The immutable object metadata the toolkit's helper (S8) writes on every object (`x-amz-meta-*`):
  - `recipe-hash`;
  - `sha256` (64 lower-case hex);
  - `producer` (the agent's catalog login, the claim's owner);
  - `toolkit-commit`;
  - `env-fingerprint`.

  Adoption needs all five, and verify compares the first two when present.
- `RECIPE_FILE = "recipe.json"`, `RecipeFile`, `RecipeObject` (pydantic, `extra="forbid"`): the completeness marker's schema, which S8's helper mirrors (the toolkit imports nothing from `auto_research`):
  ```json
  {"recipe_hash": "<64 hex>", "generation": 1, "recipe": {"kind": "…", "subject": "…", "tool": "…",
   "algorithm_version": "…", "settings": {}, "inputs": []},
   "objects": [{"key": "<kind>/<subject>/<short hash>[.<n>]/out.dat", "version_id": "…", "sha256": "<64 hex>", "size": 123}]}
  ```
  Write it last, with the same five metadata entries as every object; commit it with the others. One bucket per product: the listed objects lie in the recipe file's bucket. Single PUTs carry `ChecksumAlgorithm="SHA256"`, so the store's own checksum is available for the second check (a CRC32 or multipart object has none, and is checked by the runtime's hash alone).
- **The toolkit's side (item S8).** The configured toolkit's helper is `storelib` (a support package of
  research_toolkit, outside its package glob): `produce` (claim, create-only uploads with the five
  entries, `recipe.json` last, commit or fail), `stage_in` (pinned GETs, a `recipe.json` record staging
  its whole product), `resolve`, `remote`/`open_remote`. It mirrors `META_*`, `RECIPE_FILE` and the
  `RecipeFile`/`RecipeObject` fields in `storelib/contract.py`; `tests/test_toolkit_store.py` checks the
  two are equal (read from the toolkit's source as data, never imported) and runs the toolkit's store
  tests against `ci.throwaway`, then reconciles what they stored. A product's record, as tools pass it,
  is the record of its `recipe.json`.

### Dictionary-level reference
| Symbol | Meaning |
|---|---|
| `META_RECIPE_HASH`, `META_SHA256`, `META_PRODUCER`, `META_TOOLKIT_COMMIT`, `META_ENV_FINGERPRINT` | The metadata names above, without the `x-amz-meta-` prefix (boto3's `Metadata` keys). |
| `PROMOTE_ATTEMPTS` | 3: decisions per (bucket, kind, subject) before `promotion_contended`. |
| `RECIPE_FILE`, `RECIPE_FILE_MAX` | `"recipe.json"`; 16 MiB, the largest recipe file read. |
| `RecipeFile`, `RecipeObject` | The recipe file's schema (above). |
| `SESSION_LIFETIME` | 1 h: how long a self-issued reconciler login may open new sessions. |
| `Finding(action, recipe_hash, detail, logged)` | One flag; `logged` is whether this pass wrote it to the event log first. |
| `Report(store, verified, failed, nondeterministic, adopted, pending, promoted, flags)` | One pass. `failed` and `nondeterministic` map hash → reason. `promoted` holds `{kind, subject, recipe_hash, previous, seq, reason}`. `.as_dict()` gives the form the runtime records. |
| `reconcile`, `reconciler_session`, `integrity_problems`, `check_store_integrity`, `main` | See Interfaces. |

### Residuals (accepted limits)
- **Recency by sequence (2026-11-30).** The toolkit's `data_catalog` spells the claim actions a second
  time (it imports nothing from the runtime); the runtime test of its query exercises a first claim only
  and runs the query as the admin role, not as a unit's login. Each call costs two catalog connections
  (the window's bounds). `move_seq`'s lookup reads the event log without its index (fine at today's size).
  The edited-vs-mismatch label compares S3's LastModified with a row's time (both fail the product).
- **An edit after the first verify that keeps both the size and the LastModified recorded at the last hash is not seen.** LastModified has 1 s precision, so this means an edit in the same second as the version's last write, or one that restores the old mtime (`cp -p`, `rsync -t`). A `GET` through boto3's checksum validation (the toolkit helper's read) still refuses it.
- **Every unrecorded version is read back (HEAD) at every pass.** Abandoned folders and stray uploads stay, so this grows with them; their flags are written once.
- **A producer still uploading after its lease expired** has its versions flagged as orphans ("no recipe.json") until it commits; the flags stay as history.
- **Synthetic ancestry is followed in this store's catalog only.** An input stored in another store, with its own catalog, is synthetic only when its own bucket is a synthetic one.
- **A toolkit commit reachable from the authoring branch is not thereby reviewed.** Merge to the trusted branch stays the human's.
- **The reconciler never clears a flag.** Only the human's own login (`ar_human`) clears one; a finding
  resolved later stays in the event log as history.
- **A later demotion of the human's chosen product** falls back through the history of "current" and may
  land on the product the human rejected.
- **On a remote store authenticated by cert, peer or ident**, `system_user` names the external identity, so
  a human move is not recognised as the human's (local stores use SCRAM).

## CI (the CI pipeline's throwaway store, item S7)
`ci.py`: a fresh local store for one CI test run, so the gate's network-denied test run judges a store
tool without ever reaching the real store (the hermetic rule: a CI run sees its throwaway store and
nothing else; the toolkit's data sets reach it as products seeded there).
```
gate process (host)                                    the CI test run (bwrap --unshare-net)
 throwaway(mirror)                                      sees the jail folder only (bound read-only)
   launch.start: versitygw IAM + gateway + Postgres, 127.0.0.1, temporary folders, fresh admin secrets
   buckets: the mirror's, versioning on; the catalog schema applied (launch)
   keys.issue: ci_producer (producer), ci_reader (reader)
   copy in: the brief's validation records, from the real store (admin key), before the run
   jail folder/ (/var/tmp/ar-ci-<uid>/<id>-j; the store's own socket_dir, <id>-s, with its IAM socket, stays out)
     s3.sock          host relay ──► gateway 127.0.0.1:<s3>   ◄── relay 127.0.0.1:<s3> in the jail (plugin ar_store)
     .s.PGSQL.<port>  a hard link to Postgres's socket          ◄── PGHOST=<jail folder>
     calls.sock       StoreRecords.bracket per watched call   ◄── the gate's return recorder (begin, end);
                      a refused or unanswered opening read answered {"ok": false, "error"} and recorded
     seed.sock        a pinned data set, or synthetic bytes    ◄── TOOLKIT_STORE_SEED (a toolkit test)
```
- **When.** The gate's runner starts one per pytest run (run 1, run 2, each regression run; never the
  live collection) whose packages include one declaring a store tool (`store_tools`: a manifest
  `writes` or `reads`, or a `record` argument; ruling C: a regression run of a package without one gets none)
  or one whose tests name a data set (`toolkit_contract.data_needs` over the tree under test; main's ruling Q6),
  when the configuration declares a store (`mirror_of`: the default store, else the first). Nothing
  carries over between runs, so the determinism compare sees two fresh stores.
- **What the test run gets** (the toolkit's tools read the same names in a real run): the producer's
  `keys.ENV_NAMES` (`PGHOST` is the jail folder: the jail has no network), `TOOLKIT_STORE` (the
  store's name, the one records give), the reader's `TOOLKIT_STORE_READER_{AWS_ACCESS_KEY_ID,
  AWS_SECRET_ACCESS_KEY, PGUSER, PGPASSWORD}`, `TOOLKIT_STORE_SEED`, `TOOLKIT_DATA_SETS` (`ENV_DATA_SETS`:
  the data sets it seeds, by name, space-separated and sorted; the toolkit's conftest skips a data test
  whose set it lacks), and, when the brief names validation data, `TOOLKIT_STORE_VALIDATION`. The servers' state (IAM,
  versions, access log, catalog cluster) and the admin secrets stay on the host; the admin secrets
  are held by the throwaway's own `AdminEnv` (`_HeldSecrets`), never in this process's environment,
  which an author harness or another jail could inherit.
- **The bracket.** The recorder brackets every call of every store tool of the tree (`ENV_TOOLS`:
  `{key: [module, fn]}`; an unchanged one only when a collected test imported its module), watched or
  not, and judges the watched ones. A store tool called while a bracket is open, from any thread,
  joins it (its writes are that call's). One connection per call: `{"call", "tool"}` opens
  `StoreRecords(agent=<producer>, run).bracket(declared=<the tool's writes>)` (answered once the store
  is listed; a `StoreRecordError` or `StoreUnreachable` at that read is answered `{"ok": false, "error"}` and
  recorded `{"call", "tool", "error"}`, a `StoreUnreachable` with `"unreachable": true`, which the gate reads as a fault
  outside the change, row G1); the next line closes it, and `CIStore.calls` gains what the store recorded: each version
  written (`StoreObject` fields), its metadata and, for a `recipe.json`, its text and
  `catalog.recipe_hash` of its recipe, the producer login, the call's pinned reads with the product
  each belongs to, and each written recipe hash's catalog row (state, owner, recipe inputs with their
  products; ruling A). `sandbox/returns.py` judges it (`layer_b.returns.store`).
- **The sweep** (ruling E). After each run `CIStore.sweep()` lists every version and delete marker in
  the store; one no bracketed call wrote and the pipeline did not seed or copy in (a test's own write,
  a tool's thread or process writing after its call returned) fails the run (`layer_b.returns.store`,
  "written outside a call"). A declared `ci.yaml` job's runs are not swept (R8-8, main's ruling A:
  storelib's tests write through `produce` by design); see `sandbox/DOCS.md`.
- **Validation data** (main's ruling after S9). The brief's `validation_data` records (`{store, bucket,
  key, version_id}`) are copied from the real store with its admin key, outside every jail, into each
  run's store before the run: the same bucket and key, the same metadata, a new version id; a
  `recipe.json` record brings every object it lists, and is rewritten to name the new versions and
  committed and verified in the run's catalog (`_copy_product`, which a data set's whole product shares). `TOOLKIT_STORE_VALIDATION` holds the records as the
  run's store holds them (a JSON list, in the brief's order). The bytes are fetched once per gate
  run (its one `cache` folder) and counted against `SEED_MAX_BYTES`; an `OSError` of the pipeline's own
  while copying them (a full disk while caching) raises `CopyFailed` (the gate's `infrastructure.ci_copy`). `validation_problems(mirror,
  records) -> (missing, unreachable)` is the gate's precheck: a record of another store, a bucket the
  store lacks, or an object version (or one its recipe file lists) the real store does not hold fails
  `layer_b.validation_data` before any test runs (as does a copy the brief causes to fail, too large or
  a recipe the run's catalog refuses: `ValidationRefused`); a real store that does not answer is a fault outside
  the change (`infrastructure.real_store`, ruling B). Records apply only to a run that has a store (the tree declares a store tool).
- **Seeding** (the one way a test stages store inputs, main's ruling 2; data sets by catalog entry,
  module data_sets). The data sets a run provides are the launch's pins of the target toolkit's
  `ci.yaml` `data_sets` (`DataPin`: bucket, kind, subject, recipe hash and the product's `recipe.json`
  record in the run's store; `toolkit_contract.declared_data_sets`), handed to `throwaway(data_sets=)`.
  A test sends one JSON line: `{"data": <data set>}` (the whole pinned product, copied from the run's
  store as validation records are: the same keys at new versions, its recipe as it is, committed and
  verified in the CI catalog; answered `{"record": <its recipe.json here>, "objects": [<each file's
  record>]}`), `{"data", "path": <file of it>}` (answered `{"record": <the file's record>}`) or `{"data",
  "paths": [<file>, ...]}` (answered `{"record": <its recipe.json's record>, "objects": [...]}`), a file
  named by its path relative to the product's folder (where its `recipe.json` lies) and stored as a
  product of kind `test_data` (`SEED_KIND`), subject the data set, at `test_data/<set>/<short hash>/<path>`
  beside its `recipe.json`, its recipe's `settings` naming the pin's record (`from`: the product the
  files were cut from, so two pins never share a recipe); `bucket` may be named and is the pin's; or `{"kind", "subject", "bucket",
  "files": {<name>: <base64 bytes>}}` (synthetic bytes, stored as a product of that kind and subject,
  `settings` naming each file's sha256; answered `{"record": <its recipe.json's record>, "objects":
  [<each file's record>]}`), at most `SEED_LINE_MAX` (64 MiB); a refusal is `{"error"}` naming the
  action. Bytes come from the run's store with its admin key, outside every jail, through the gate
  run's one `cache` (each object version a file named by the SHA-256 of bucket, key and version, its head
  beside it as `.head.json`; read from the run's store only when the cache lacks it), counted against
  `SEED_MAX_BYTES` (4 GiB per run). **Prefetch** (main's ruling M1): `prefetch(mirror, pins, cache, *,
  timeout_s, stopped=lambda: False)` keeps in `cache` every object of each pinned product (its
  `recipe.json` and every object it lists, with heads), before a run's pytest starts and outside its
  timeout, so a seed is a local copy; bounded by `timeout_s` (checked before each object and on each
  write, `_Bounded`; `stopped()` true ends it too), every request made once (`_prefetch_client`:
  `store.config.s3_client(attempts=1)`, botocore's `retries.total_max_attempts`, as `store.ingest.client`,
  `PREFETCH_READ_TIMEOUT_S` 30 s per read; `_transfer_config`: s3transfer's `num_download_attempts=1`), so
  it ends within one stalled request past the bound; raises `PrefetchFailed` (the run's store refused, did not answer, or not within the
  bound) or `CopyFailed` (an `OSError` of ours), each naming the set and its pin. A refusal whose code
  says the version is missing (`404`, `NoSuchKey`, `NoSuchVersion`: `_GONE`) adds "(that version is
  gone)". Names are
  checked before anything is claimed (`_check_names`: plain path parts, no file called `recipe.json` or
  lying under another, keys within 1024 bytes; kind and subject one plain word); a store failure after
  the claim fails the claim, so the same request can be sent again. Seeded objects are recorded as the
  pipeline's (outside every call window: the sweep passes them). A synthetic seed's product is stamped
  `synthetic` in the run's catalog (`catalog.stamp_flags`, main's ruling A), so every read of it carries
  `synthetic` whatever its bucket; a data-set seed is not flagged. Asked again in the same run, the same
  answer. Refused with the reason: a data set the run does not provide (naming those it does), a file
  the product lacks (naming its files), another bucket than the pin's (naming it), an unknown bucket
  for synthetic bytes, and more than `SEED_MAX_BYTES`. Each object of the run's store is copied once
  per run, whether a validation record names it alone or a product's `recipe.json` lists it, so a whole
  seed after a validation copy of one of its files reuses that copy. A read of the run's store that fails
  is answered as an error and appended to `CIStore.infrastructure`, one line naming the data set and the
  wheel's signal (`_run_store`, CLAUDE.md §1): botocore's `ClientError` (the store answered and refused,
  its error code named: each object version is read by its head first, and a HEAD's answer has no body, so
  its code is the status, `404` for a version the local gateway no longer holds), botocore's
  `BotoCoreError` or s3transfer's `RetriesExceededError` (no answer, after the client's standard retries),
  or a stored `recipe.json` that does not read as one. The pins are the run's, never the change's, so
  the gate stops the run as `infrastructure.real_store` (main's ruling Q5: a pinned product retired
  mid-run is this case). An `OSError` of the pipeline's own while it copies (a full disk while caching)
  is answered as an error and appended to `CIStore.copy_failures`, worded as the pipeline's copy (`the CI
  pipeline could not keep its copy (<type>: <message>)`), never as the store not answering; the gate stops
  the run as `infrastructure.ci_copy` (review L1's follow-up). Anything else (a fault of this code) is
  answered as itself (`the pipeline could not store the seed (<type>: <message>)`).
- **Interfaces.** `throwaway(mirror, *, data_sets: Mapping[str, DataPin] | None = None, writes=None,
  validation=(), cache=None, tools=None)` (context manager) → `CIStore` (`.env`, `.socket_dir` the jail
  folder, `.calls`, `.infrastructure`, `.copy_failures`, `.store`
  the `LocalStore`, `.records` its `StoreRecords`, `.sweep()`); `validation_problems(mirror, records)
  -> (missing, unreachable)`, `ENV_VALIDATION`, `ENV_TOOLS`; `CIStore.start()`, `.stop()` (idempotent:
  servers stopped, folders removed); `store_tools(root, target=None) -> StoreTools(packages, writes, entries)` (`target`: the toolkit the tree is of, the CI pipeline's; `None` only run by hand, `toolkit_contract.pipeline_toolkit`); `mirror_of(config) -> store | None`;
  `PLUGIN_NAME`, `PLUGIN_SOURCE` (the in-jail relay, standard library); `ENV_STORE`, `ENV_SEED`, `ENV_DATA_SETS`, `DataPin`,
  `READER_PREFIX`, `ENV_CALLS`, `ENV_S3_SOCKET`, `PRODUCER`, `READER`, `SEED_KIND`, `SEED_TOOL`,
  `SEED_MAX_BYTES`, `PARENT_ROOT`, `LIFE_LOCK`, `SWEEP_GRACE_S`; `ci_parent()`, `sweep_leftovers()`;
  `SeedRefused`.
- **Data set pins** (module data_sets, row DS1). `pin_data_sets(store, declared) -> (pins, missing)`:
  each declared data set (name → `toolkit_contract.DataSet`) pinned to the product `store` holds as
  "current" for its (bucket, kind, subject) and that product's latest `recipe.json` row in
  `catalog.object` (`DataPin {bucket, kind, subject, recipe_hash, record {store, bucket, key,
  version_id}}`, a record whose key is no `recipe.json` refused); a name with no current product (or none with a recorded `recipe.json`) is missing,
  sorted. One catalog read on the admin login through `catalog.connect`: a store that does not answer
  raises its client's error, a run incident at the launch. A pin is a value: "current" moved later is
  not followed. The launch pins through `toolkit_contract.resolve_data_pins` and records the pins on
  `run.start`; a resume binds the recorded ones.
- **Manifest store names** (main's ruling B). `undeclared_store_names(root, packages, declared)`: a
  `writes`/`reads` entry naming a store the configuration does not declare; refused by the gate's
  `structural.argument_kinds` (the touched packages) and by the launch item `store_config` (every declared
  toolkit's manifests, read as data; `health._toolkit_store_names`).
- **Life and leftovers** (S7 follow-up, after a store's folder vanished under a running full suite,
  2026-11-11: the cause stayed unconfirmed). Every throwaway store of a user lives in one fixed folder,
  `/var/tmp/ar-ci-<uid>/` (`ci_parent()`, mode 0700, the same whatever a process's `TMPDIR`): `<id>/` its
  work folder (root, state, its life lock `in-use`), `<id>-s` its socket folder, `<id>-j` the folder the
  jail binds. A store makes its work folder as `.new-…`, locks `in-use` (an exclusive `flock` the kernel
  lets go when its process ends, however it ends), and only then names it `<id>`, so a named folder's
  lock is always held while its store lives. `sweep_leftovers()` ends the servers (the processes
  holding a store's `server.lock`, also when its folder was removed; never a process that only names a
  store's path, nor the gate process starting a store, which holds its life lock too) of every store whose lock is free or whose work folder is gone, then removes those
  stores' folders, half-made `.new-…` folders whose lock is free, and socket folders with no work folder
  after `SWEEP_GRACE_S` (120 s). Every throwaway start runs it first, ending leftover servers only
  (`remove_folders=False`, main's ruling A: a removal can be gigabytes); **`python -m auto_research.store
  ci-sweep` is the one way to remove these folders**; the launch's preflight item `store_ci_leftovers`
  (`check_ci_leftovers`, a `PreflightWarning`, never a failure) names how many are left (`leftover_folders()`),
  their size and that command. Accepted residuals (main's rulings B, C): a start
  paused for more than 120 s before it takes its lock (Ctrl-Z, a debugger) loses its half-made folder
  and fails; a child forked without exec from a gate process would keep its dead store marked in use. A store's `stop` also
  ends its servers by the pids `launch.start` recorded (checked against each process's start time, so a
  reused pid is never signalled), so a store whose folder was removed under it leaves no server running.
  A start that `launch.start` refuses because a chosen port was taken meanwhile (below) is retried on
  fresh ports.
- **Residuals.** A nested manifest tool that only reads is not detected (ruling 3 is enforced through the
  products a call stores; main's ruling C, accepted). Ports are taken free and released before the servers bind them (three attempts on any start
  failure). A watched call that starts while another is bracketed waits for it (one bracket at a time
  per run; a watched call made from a second thread while the first waits for it stalls until the
  recorder's 600 s wait ends, then fails the check). A write a leftover thread or process makes after
  its call returned is caught by the sweep, unless a later call of the same run is bracketed when it
  lands (then it is that call's). Copied validation recipes keep the real store's version ids in their
  `inputs`. A validation record naming another generation's `recipe.json` of the very recipe a data set
  pins is refused when that set is seeded whole (the CI catalog answers its claim `reuse`; review L3's
  second case, not built). A cached object is never re-checked against its recipe's sha256 (its bytes
  and head are moved into place whole); a prefetch fetches whole products even when the tests seed a few
  of their files, so the cache can hold more than `SEED_MAX_BYTES` on disk; a set a test seeds without a
  data mark naming it is not prefetched and is fetched inside its pytest run, as before M1; a prefetch
  stopped mid-download ends at its next write, and its folder is removed while the last write may still
  land. `validation_problems` still reads the
  real store's answer by HTTP status (400, 404, 405: no such version; pre-existing, left as it is).
  **One store per CI run** (ruling D, accepted residual): the configured default store, else
  the first; a tool writing a second store, or a validation record from one, cannot pass the CI
  pipeline.

## Migration and ingest (item S11)
The human's two ways to fill a store from data already on disk (human rulings 2026-11-11: the old tree
enters a fresh store through the gateway, non-destructively; archive downloads become products exactly as
the toolkit's own tool makes them; the human's derived files become products of the human's recipe).
Domain-neutral: the astronomy (which files, which tool) lives in the human's mapping file and job script,
outside `src/` (S11's scratch copies were erased 2026-11-18).
```
start [--create-buckets]   launch.start (local, idempotent) · each declared bucket created, versioning Enabled
                           · health.ready_problems ("ready" or what the preflight would say)

ingest --mapping FILE      ingest.plan: each product's files (paths or globs below its folder), hashed
  (as ar_human: password      recipe {kind, subject, tool TOOL, "1", settings {<its own settings>, folder,
                                     files {path: sha256}}, inputs []}
   typed or --password-file) ingest.ingest_one: every file hashed again → catalog.claim (as ar_human)
                              → PUT each create-only (If-None-Match:*, ChecksumSHA256, the five metadata
                                entries; admin key signs) at <kind>/<subject>/<short hash>[.<n>]/<path>;
                                above 5 GiB in parts of 256 MiB, each part's SHA-256 checked by the store
                              → recipe.json last (reconcile.RecipeFile) → catalog.commit; any failure → catalog.fail
         --check           the plan only (no password, nothing written)

produce --unit U --env E [--toolkit NAME] [--readonly DIR ...] [--timeout S] -- COMMAND ...
  the toolkit (`--toolkit`, default the only declared one) on its authoring branch and clean (merge_flow.check_toolkit_branch_clean), else refused
  keys.issue(store, U, "producer", run cli-produce-<time>-<pid>)
  runner.run_in_environment(env E, COMMAND, store_env=its keys, readonly=DIRs): jailed one-shot, the
     toolkit commit (AR_TOOLKIT_COMMIT) and the environment fingerprint (AR_ENV_FINGERPRINT) beside the keys
  output printed (a timeout's partial output too, exit 124) · keys.revoke on every way out
```
- **An ingested product** is verified by the reconciler like any other and never made `current` by it (its
  tool, `ingest.TOOL`, is no manifest key); a tool reads it by its record (`data_catalog` lists
  it); the human may point `current` at it (`move-current`). Its provenance fields (toolkit commit,
  environment) read `ingest.PROVENANCE`. The settings name every file with its SHA-256, so other bytes
  under the same names make another product; the same files again are answered `reused`. A product's own
  `settings` (text only: a YAML `1.0` or `yes` is refused, never coerced) are facts the human records about the files (S11: the versions a kept
  archive download carries) and are part of its identity; `folder` and `files` are the ingest's own names.
  Refused before anything is claimed: a bucket the store lacks, a pattern matching no regular file, a file
  outside its folder (a link included), a file named `recipe.json`, the same files listed twice, a setting
  named `folder` or `files`, a file changed since the plan. A file above `SINGLE_PUT_MAX` goes up in parts,
  each with its SHA-256, the whole file's SHA-256 compared before the upload completes (create-only); an
  interrupt stops it at the next part. The ingest's own S3 client (`client(store)`, the admin key, through
  `config.s3_client`) waits `READ_TIMEOUT_S` per request and makes one attempt, no retry: the gateway assembles a large upload's parts during its
  completion (33 s for 9.7 GB on `/xray02`, measured), and a retried completion is answered without its
  version id; an answer without one, or a 412, is read back from the key (same bytes: that version).
- **A producer job** is how a run runs a toolkit tool, for a command the human names (S11: the migration
  driver running `heasarc_utils.acquire` with its download replaced by a copy of the old tree). Its keys
  live for the job: revoked at its end, on its timeout, an exception, and SIGTERM or SIGHUP to the CLI.
  Its jail (the probe policy, step 3 L1c) reads every configured root, the runs folder too, and writes
  none of them (only its own home and `/tmp`), so every `--readonly` folder stays read-only and an analyst's
  output under the runs folder can be produced from.
- Interfaces (`store/ingest.py`): `TOOL = "auto_research.store.ingest"`, `ALGORITHM_VERSION = "1"`,
  `PROVENANCE = "human-ingest"`, `SHORT_HASH = 8`, `SINGLE_PUT_MAX` (5 GiB), `PART_SIZE` (256 MiB),
  `RESERVED_SETTINGS`, `READ_TIMEOUT_S` (3600); `client(store)`; `IngestError`; `IngestProduct(bucket, kind,
  subject, folder, files, settings={})` (settings `{name: text}`), `IngestMapping(products)` (pydantic, `extra="forbid"`; kind and subject
  one plain word, folder absolute, files relative); `load_mapping(path)`; `Planned(bucket, kind, subject,
  folder, files {path: (file, sha256, size)}, recipe)`; `plan(store, mapping) -> [Planned]`; async
  `ingest_one(store, planned, *, conn, s3) -> {status: stored | reused, recipe_hash, record, objects}`
  (`conn`: an autocommit connection as the login the product is recorded under); `describe(planned)`.
- **Residuals.** A CLI job's run records no runtime process, so a CLI killed by SIGKILL leaves its keys
  until `revoke --run cli-produce-…` (the run id is printed when the keys are issued; the Postgres login
  expires after `keys.ROLE_VALID_FOR`). `produce` checks no relation between `--env` and the environment
  the command's package names (the runbook names it). Output is printed when the job ends, not streamed.
  Two concurrent ingests of one mapping as `ar_human` share one claim: the second one raises though the
  product is stored (run it again: `reused`). A multipart upload left open by a SIGKILLed ingest keeps
  its parts in the gateway's temporary area; the reconciler lists versions, not open uploads
  (`ListMultipartUploads` shows them; `AbortMultipartUpload` removes them).

## Retiring a product
The human frees disk space while the catalog keeps the trail (user ruling 2026-11-30; main's rulings 1–4);
a unit may retire too (module retire: the reviewer, user ruling 2026-11-30 option A; main's rulings Q1–Q7,
2026-12-08), through the same core, `store.retire.retire_product`:
```
python -m auto_research.store retire --store S --recipe HASH --reason TEXT   (as ar_human: password typed or --password-file)
a unit's retire (agents.retire_tools, row RT3)                                (the runtime's reconciler login, unit={run, instance})
  1 catalog.retire           replacement = reconcile._newest_qualifying(..., exclude=HASH) when HASH is current
                             (the reconciler's own rule: verified, a declared toolkit's tool at a reachable commit,
                             not synthetic, unflagged); state retired, `retire` event (`by`: the unit or null),
                             its object rows moved into retired_object, pointer moved (CAS; a pointer moved or a
                             replacement refused meanwhile is decided again, RETIRE_ATTEMPTS = 3 tries)
  2 delete (admin S3 key)    every version the retire moved + every version no row records (object, or another
                             recipe's retired_object row) in the store's buckets whose x-amz-meta-recipe-hash names
                             it (an abandoned production's, an earlier retire's left over, also of a product that
                             recorded none); already gone → absent; a version whose metadata does not read, or a
                             delete the store refuses, is named (`left`) and leaves step 3 undone
  3 catalog.retire_done      `retire.deleted` event {deleted, absent}, as the same kind of caller
```
- Run again on a retired product whose deletion is not recorded (a run cut short), it does steps 2–3
  (`Retired.completed`); on one whose deletion is recorded it is refused (`RetireRefused("retired")`, "… is
  already retired: retired by <the human | instance of run run> on <date> (<reason>) and its bytes are deleted;
  nothing is left to do"), as is a completion by the other kind of caller (a unit's retire is completed by the
  next run's launch; a human's by the human's command). Refused before anything changes: a blank reason, an
  unknown recipe (`unknown`), a product being made (`claimed`: a live claim; an abandoned, expired claim is
  retired, main's ruling Q4), for a unit a product the human ingested (`ingested`) or the reconciler found
  nondeterministic (`nondeterministic`, review F3; the catalog refuses it too, 22023); a pointer contended
  under every attempt (`contended`). A refusal `catalog.retire` raises on a race after the core read the
  product (another retire, a claim taken again) is read again from the product and raised as its rule
  (`_refusal_now`, review F4), never as a raw `psycopg` error. A store that does not answer the deletion's
  listing or a delete (`records.unanswered`) raises `records.StoreUnreachable` (a run incident for a unit;
  the CLI prints it): the retire stands, its deletion unrecorded until completed. Agents keep their `DeleteObject` deny: the admin key deletes, and a unit's own
  login cannot retire (the catalog checks the caller).
- **A unit's retire** runs as the runtime's reconciler login acting for `{run, instance}` (main's ruling Q6):
  the `retire` event's actor is that login, its `by` the unit. A retire cut short is completed at the next
  run's launch (`complete_unit_retires`, after the reconcile pass in `graph.runtime.start_run_stores`, each a
  ledger line `store.retire.completed {store, recipe, unit, deleted, absent, left}`). Until its deletion is
  recorded `claim` answers its recipe `retired` (review F1): the deletion lists the store for every version
  naming the recipe, so a production started before it ended would lose its uploads.
- After a retire: the toolkit's `data_catalog` lists only committed and verified products, so it drops out;
  the catalog records it as `retired` with its reason; every pinned read of a retired version is refused in
  the store's words (`records.retired`, naming the human, or the unit and its run with the way back); the
  reconciler flags nothing about it; receipts that cite it are untouched (append-only; the lineage walk reads
  receipts). The human's retire is final: `claim` answers `retired`, so the toolkit's helper refuses the
  recipe ("a human decides"). A unit's is not (user ruling Q1): `claim` makes the recipe again
  (`claim.reproduce`), the same tool writes it into a new generation folder, the reconciler verifies and
  promotes it with no finding (its retired versions are no orphans), and `reuse` names only the new versions.
- Interfaces (`store/retire.py`):
  - `RETIRE_ATTEMPTS = 3`; `RetireRefused(rule, text)`, `.rule` ∈ {`unknown`, `claimed`, `retired`,
    `ingested`, `nondeterministic`, `contended`}; `Retired(recipe_hash, store, bucket, kind, subject, size, reason,
    previous_state, pointer, deleted, absent, left, completed, unit)` (`size` the moved versions' bytes).
  - `async retire_product(store, recipe, reason, *, conn, unit=None) -> Retired` (above);
    `_retire_in_catalog(conn, store, product, reason, unit)`, `_unit_rules(store, product, unit)` (a unit's
    ingested and nondeterministic refusals), `_refusal_now(conn, store, recipe, unit, exc)` (a raced catalog
    refusal's rule), `_delete_retired(store, recipe, objects, rows) -> (deleted, absent, left)` (raises
    `StoreUnreachable` for an unanswered listing or delete); `async complete_unit_retires(store, *, conn) -> [Retired]` (every product
    whose latest retire names a unit and whose deletion after it is unrecorded).
  - What a unit reads before it retires (row RT3's tools, RT4's floor): `free_space(store) -> (free, total) |
    None` (bytes of the disk holding a local store's `root`, `shutil.disk_usage`; None for a remote store;
    coordinator's call C2); `retire_settings() -> RetireSettings(min_free_gib=10.0, space_lines=50)` (keys
    `store_min_free_gib`, `store_space_lines`, read at each call; a missing, malformed or non-positive value
    takes its default); `space_refusal(store, retirers, *, own=False) -> str | None` ("not run: store <s> has
    <free> GiB free on the disk holding its data, under the floor of <floor> GiB (store_min_free_gib). <a, b>
    may retire products to free space: message it." / "message one of them." / "no unit of this run may
    retire products; the human frees space with python -m auto_research.store retire."; `own`, a caller that
    holds `retire` itself: "you may retire products to free space: call store_space, then retire_product.",
    review F6); `async products_in_use(conn,
    versions) -> {recipe_hash: runs}` (every product recording one of the versions, in `object` or
    `retired_object`, and recursively its recipe inputs' products, each with the runs); `async
    products_being_made_from(conn) -> {recipe_hash: claimed recipe hashes}` (`products_in_use` seeded with
    the recipe inputs of every product under a live claim, `state = 'claimed'` and its lease unexpired:
    what a production under way reads, before any receipt names it; review F2(a)); `async
    reproducible_problem(conn, product, tools) -> str | None` (the human ingested it, the reconciler found it
    nondeterministic (review F3), its tool is no manifest tool of `tools`, or a recipe input version is not
    in `object`; main's ruling Q4); `async
    run_retirements(conn, run_id) -> [{instance, recipe_hash, bucket, kind, subject, size, reason, at}]`
    (every unit retire of the run, in event order); `retirements(run_id) -> [schemas.report.Retirement]`
    (the same, sync, over every configured store with its admin login through `catalog.connect`, a `store_statement_timeout_s`
    statement timeout; a catalog that does not answer raises `StoreUnreachable`: the report's list, row RT5);
    `size_text(n)` (the one size printer of the retire tools and the report).
  - The CLI (`__main__._retire`) is a client of `retire_product`; its lines and refusals are unchanged; a
    store that does not answer exits with `StoreUnreachable`'s text (review F4).
    Dates are UTC in the CLI and in the read refusal.
- Residuals. A remote store (no read record) gives a unit's call bracketed during a retire every removed
  version as its own (`undeclared_write`); local stores attribute by the access log. The unrecorded
  versions are found by a HEAD of each unrecorded version of the bucket (as the reconciler's sweep does).
  The pointer's replacement is chosen with this process's toolkit contract; a product the run's toolkits
  would qualify but this one does not is promoted by the next reconciler pass (the pointer is no override).
  A producer still uploading after its lease expired and the retire completed leaves versions no rerun
  deletes and no pass flags (the retire is recorded done). A call pinned before a retire, or a coding link whose brief's records were
  accepted before it, meets the deleted version as the store's plain 404, not the retired text. Each pin
  and named-version check opens one catalog session per record (`store_statement_timeout_s` statement timeout). A finding the
  reconciler computed just before a retire commits can be logged once (the state read and the flag are two
  statements). The upgrade advice of `check_schema` ("start the store") applies to local stores only.
  `reproducible_problem` checks every recipe input in this
  store's catalog, so an input naming another store reads as not held. The `catalog.retiring` setting is
  transaction-local and any session may set it; only `owner` holds DELETE on `object`, so it opens nothing
  for an agent (the human's own login could delete a retired product's moved rows by hand; owner can drop
  the trigger anyway).

## Dependencies
- External: `versitygw` (1.11.0, pinned), `postgresql` (`initdb`, `pg_ctl`, `postgres`), `psycopg` 3, `tenacity`,
  `boto3`/`botocore`, `pyyaml`, `pydantic` (all conda-forge, `environment.yml`); `moto` for client tests.
- Internal: `config_paths.orchestration_yaml`, `env._orch_config`, `env.runtime_data_dir`, `env._ENV_FILE`,
  `store.catalog.apply_schema` (`launch`) and `check_schema` (`health`), item S2; `keys` uses
  `catalog.issue_role`/`end_role`/`record_credential`/`revoke_credential`. Used by:
  `preflight.build_default_preflight`; `graph.runtime` (launch step, teardown), `units.wiring` (unit keys;
  `run_control.RunControl.credentials`); `sandbox.runner`/`persistent` (the keys' environment); receipts
  (`records`, used by `agents.react.SandboxToolProvider` and `units.wiring`, and by the `resolve` job
  `agents.react.brief_records`, row RC0: `StoreRecords.version_problem` per brief record, a store that does not answer
  raised as `StoreUnreachable`, a run incident), the reconciler (S6), the CI
  pipeline's throwaway store (`ci`, S7: uses `launch`, `keys`, `records`, `reconcile`'s recipe file and
  metadata names, `sandbox.registry.manifest_literal`, `provenance.inputs.declared_kinds`; used by
  `sandbox.gate`). `records` uses `provenance.inputs.NoSuchRecord` and `schemas.artifacts`.
  `reconcile` (S6) uses `catalog`, `config.stores`, `toolkit_contract.toolkits`, `sandbox.registry.ToolkitRegistry`
  and `git`; it is called by `graph.runtime.start_run_stores` and registered as preflight `store_integrity`.

## Dictionary-level reference
- `config.DEFAULT_STORE = "db"` — the store a unit uses unless it names another (ruling 2026-11-10).
- `config.LOCAL_REGION = "us-east-1"`; `config.SOCKET_PATH_MAX = 107`.
- `config.AdminEnv(s3_access_key, s3_secret_key, catalog_password)` — environment variable NAMES;
  `.values()` → `{field: secret}`, raising naming every unset variable.
- `config.Ports(s3, iam, catalog)` — three distinct unprivileged (≥ 1024) 127.0.0.1 ports.
- `config.CatalogSettings(database="db", admin_user="ar_admin")` — lowercase Postgres names.
- `config.LocalStore(name, kind="local", root, state_dir, socket_dir, ports, buckets, catalog, admin_env)` —
  absolute paths, none inside another; sockets ≤ 107 bytes; buckets 3–63 of `[a-z0-9-]`, unique.
- `config.RemoteStore(name, kind="remote", endpoint, region="us-east-1", buckets, catalog_dsn, admin_env)` —
  `catalog_dsn` names host, dbname and user and no password.
- `_Store.synthetic_buckets` (default `()`, a subset of `buckets`) — buckets holding synthetic data; a
  result that read there is marked `synthetic`.
- `records.StoreRecords(*, agent, run, writable=(), stores=None, reconciler=None, producer=None)` — `.current_version(store, bucket, key)`,
  `.version_problem(argument, record) -> str | None`, `async with .bracket(declared=(), given=()) as io`;
  `.client(store)` (the admin S3 client), `.stores`, `.writable`.
- `records.StoreRecords._release()` — at each call's open and close, every product still `claimed` by the
  producer login's principal given up as that login (`catalog.fail`, `records.RELEASE_REASON`); raises
  `StoreUnreachable` when the catalog does not answer, else the refusal, unless the product is no longer claimed
  or this login's; the open refuses the call (`StoreRecordError`) or raises the outage, the close notes it.
- `records.Area(store, bucket, prefix="")`; `records.writable_area(store_names, stores=None) -> [Area]`
  (every bucket of each store, whole).
- `records.CallIO(reads, writes, flags, notes)`, `.summary()` (the `[store] wrote … · read …` line).
- `records.LogLine(requester, bucket, op, key, version_id, status, parsed)`; `records.parse_access_line(line)`;
  `records.WRITE_OPS`, `records.READ_OPS`; `records.StoreRecordError`.
- `records.unanswered(exc) -> bool` — the store did not answer once botocore's own retries were spent:
  botocore's transport errors (`ConnectionError`, `HTTPClientError`), or a `ClientError` whose status is a
  5xx (the store failing); a 4xx is the store's answer, and anything else (a checksum mismatch, our own
  exception) → False.
- `records.store_location_problem(arguments, names, cwd, stores=None) -> str | None`.
- `records.StoreRecords(..., reconciler=None)`; `.stamp_flags(writes, flags, receipt, window=None) -> [note]`;
  `CallIO.window` (`({store: last event id before the call}, {store: last event id after it})`, the stores
  the unit writes). Read before the call through `catalog.connect` (retried within `store_catalog_retry_s`), a
  catalog that does not answer is raised as `records.StoreUnreachable("the catalog of store <name> did not answer
  before a call (…)")`, a run incident (row RC0's outage rule; a statement that breaks is never re-run, raised as
  `StoreUnreachable` too when psycopg marks the connection `broken`); a refusal it answered (libpq's ping
  `OK`, or a statement on an unbroken connection) is `StoreRecordError` ("the catalog of store <name> refused
  the call's opening read (<error type>); state the store fault in your report") and the call does not run;
  read after it, the call is marked `unverified` and that store's products are found by their objects only (an
  open-ended window would reach the next call). Each catalog read of a call's close connects through
  `catalog.connect`, so a dead catalog costs each such read one retry budget. The
  window is searched for the unit's `records.WINDOW_ACTIONS` (every claim kind, commit, fail), so a retried,
  taken-over or restarted claim that dies before its commit is stamped too. The id read after the call cannot miss the call's own claim, commit or
  fail: each is one autocommit SQL call that commits before it returns, and the read follows the call's
  return.
- `catalog.stamp_flags(conn, recipe_hash, flags, receipt, generation) -> int`; `catalog.product_flags(conn,
  recipe_hash)` (the history); `catalog.live_flags(conn, recipe_hash, generation) -> set[str]` (live on that
  production); `catalog.clear_flag(conn, recipe_hash, flag, reason)`.
- `reconcile.BLOCKING_FLAGS = {"failed", "synthetic", "undeclared_write", "unverified"}`.
- `config.stores`, `store`, `bind`, `reset` — above.
- `config.admin_env_names(config=None) -> frozenset[str]` — every variable naming a declared store's admin
  secret (none without a `stores:` block); `config.without_admin_secrets(env) -> dict` — `env` without them.
  No process acting for a model holds one: the jail launcher drops each (`jail.launcher`), `jail.command`
  refuses one in a child's environment, both
  author harnesses blank them in the env their SDK overlays, the LaTeX compile runs without them (S5,
  2026-11-10). Two stores may share no name, folder or port.
- `launch.HEALTH_PATH = "/health"` — the gateway's and the IAM service's health path. The start-up budget is the setting
  `store_ready_timeout_s`, the stop budget `store_stop_timeout_s` (`env.runtime_timeouts()`, read at
  each use).
- `launch.template_root() -> Path` — the folder of the catalog cluster templates (`$XDG_CACHE_HOME`, else
  `~/.cache`, `/auto_research/pg-template`), one `<key>/` cluster per Postgres version and admin user; made
  mode 0700, refused when not the user's alone. Safe to delete while no store is starting.
- `launch.start`, `stop`, `status`, `serving`, `down`, `holders` — above.
- `health.config_defects() -> list[str]` — what `store_config` refuses that no host fixes by
  providing the store: no default store, a folder a jail may bind, a toolkit manifest naming an
  undeclared store (a block that does not parse raises `ValueError`); unset admin variables are left
  out (an absent store). The live cells fail on a defect and skip an absent store
  (`tests/live_store`, S13a).
- `health.check_store_config()` — the block parses and declares the default store (`DEFAULT_STORE`,
  named in the refusal with the names declared), admin variables set, no folder a jail may bind meets
  root, state_dir or socket_dir (the host `/tmp` itself excepted: each jail gets a private one).
- `health.refusals(store)` — why `store` may not be started (`store_config`'s reasons for it); the
  launch step starts only a store with none.
- `health.ready_problems(store)` — what keeps a store from serving a run, each prefixed by the preflight
  item that would say it (`store_servers`, `store_admin`, `store_buckets`, `store_catalog`: the admin role
  refused, no answer, or another schema, `catalog.check_schema`); the launch step asks before it sweeps,
  issues or reconciles. `check_store_admin`/`check_store_buckets`/`check_store_catalog` run the same
  per-store checks.
- `health.check_store_servers()` — every local store `store_config` accepts answers on all three servers
  (the launch step started it; this check starts nothing, ruling B); a remote S3 endpoint must answer
  HTTP.
- `keys.POLICY_NAME = "ar-role"`; `keys.ROLE_VALID_FOR = 7 days` (the Postgres VALID UNTIL backstop; the
  run's end revokes first); `keys.ENV_NAMES` (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
  `AWS_ENDPOINT_URL_S3`, `AWS_REGION`, `PGHOST`=127.0.0.1, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`, `PGCONNECT_TIMEOUT` (`ceil(store_connect_s)`, at least 1: libpq bounds a tool's catalog connection),
  and `TOOLKIT_STORE` = `keys.STORE_NAME_VARIABLE`, the store's name, which a tool writes into its records
  and which the CI pipeline's throwaway store sets too, `ci.ENV_STORE`);
  `keys.ROLE_CLASSES = ("reader", "producer", "reconciler")`.
- `keys.Credentials` (frozen; secrets hidden from `repr`): `store, unit, run, role_class, principal,
  access_key_id, secret_access_key, pg_password, s3_endpoint, region, pg_port, pg_database`; `.env()`,
  `.dsn()` (libpq conninfo over 127.0.0.1).
- `keys.principal(run, unit)` — the one name, `[a-z_][a-z0-9_]{0,62}`; `keys.policy(store, role_class)` —
  the inline policy document.
- `health.check_store_admin()` — the admin key lists buckets (and, local, IAM users); an endpoint that
  does not answer is named apart from one that refuses the key.
- `health.check_store_buckets()` — every bucket exists with versioning `Enabled`.
- `health.check_store_catalog()` (async) — the admin role connects to the catalog database through
  `catalog.aconnect` (a refusal it answered: "the catalog refuses the admin role: …"; `StoreUnreachable` once
  `store_catalog_retry_s` is spent: "the catalog does not answer: …"; told apart by PQping, never by the error's
  text) and `catalog.check_schema(dsn)` passes.

## Changelog
Compacted 2026-11-21 (D1), 2026-11-30 and 2026-12-02 (by period); detail in git history. The rulings are stated in the body where they set
current behaviour; this list keeps each one-line.
- 2026-11-10 -> 2026-11-12 — Phase 3 step 0b, S1–S13: the package (the `stores:` block, the local
  server set under one `server.lock`, versitygw + IAM + Postgres), the catalog (`catalog.sql`,
  SECURITY DEFINER functions, roles), per-agent keys and the run's store lifecycle (S4), receipts from
  the store's records (S5), the reconciler and "current" per (bucket, kind, subject) (S6), the CI
  pipeline's throwaway store (S7), the toolkit side of the product contract (S8), the catalog query
  (S9), the human's ingest and the live migration (S11), docs (S12), live cells (S13). Rulings
  (coordinator or main, each in force): a recipe input has the object-record shape (S2); `__main__`
  `status|stop` and the preflight items only check (A, B); every committed product hashed by the runtime
  at its first verify and the reconciler signs with its own reader-class keys (S6, rulings 1–5 and
  least privilege); dead runs' keys revoked at launch (S4, rulings 1–4); flags survive across runs
  through the catalog, and only the human's login clears one (S5); the lead is a reader, producers are
  `analyst_worker_*` (S9, rulings 5–6); a call stamps only the flags it earned itself (S5); the
  bracket's facts carry products and pinned reads, synthetic seeds stamped `synthetic`, undeclared
  store names refused (S7, rulings A–F, 1–3, A–D); `TOOLKIT_STORE` in the unit's env (S8, R3/R5);
  only a move by `ar_human` is a human override (S6, point 3); an ingest product carries the human's
  `settings` (S11, human ruling: preserve old, fetch new later); `launch.start` confirms its servers
  are its own and the preflight notices CI leftovers (S7, rulings A–D, 1, 3); `config_defects` split
  from `store_config` (S13a, ruling 1).
- 2026-11-18 — Purpose and the S11 entry no longer point into the erased Phase 3 scratch folder.
- 2026-11-21 — Step 4a (4a-7b, ruling R4): a new store's catalog cluster is a copy of a per-user
  template (`launch.template_root`), its password reset; `launch.stop` waits until `server.lock` can be
  taken (a flake under load), and a Postgres that misses its stop bound leaves no other server
  running; tests copy the repository's unit definitions and `models.yaml` into a store's
  configuration (`tests.fixtures.toolkit.copy_repo_config`).
- 2026-11-22 — Phase 3 step 3 (L1a, L1b, L1c, L1d, L1g-a, L1g-b and their reviews): a unit's store role
  comes from its definition's `reach.stores` (`StoreRoles`, the `roles:` key and `role_of` removed, a
  store block naming `roles:` refused by `extra="forbid"`; `RunKeys.issue` takes the role); the
  admin-secret entry names `jail.launcher` (drops each) and `jail.command` (refuses one), replacing
  `jail.write_launcher`; `produce` no longer refuses a `--readonly` folder inside a configured root (the
  job's jail writes none of them and reads the runs folder too); `health._jail_mounts` reads the place
  resolver (`units.reach.standing_roots`: runs, papers, software) in place of `agent_fs_allow`, the
  papers folder now among them; `reconcile._registered_tools` builds each toolkit's registry from its
  contract, so a second toolkit's keys read under its own name and glob. `ci.store_tools` and `produce`
  read `toolkit_contract.pipeline_toolkit()` (L1g-b; outside a run the contract's one toolkit, refused
  when several are declared), `produce` also reading the coding pipeline toolkit's environments (L1g-a
  review); the L1g-b review settled `produce --toolkit NAME` (default the
  only declared toolkit; several and none named exits naming them), `produce` no longer reading the
  pipeline's target; the docs review added `--toolkit` to its synopsis.
- 2026-11-22 → 11-28 — Step 5 W1, rows BR, RC6 and step 6 K1: a unit's keys issued by `units.wiring.wire_unit`
  (`issue_unit_keys(..., stores=)`, `store_records`, `run_reconciler` moved from `graph.runtime`); `records`' refusal of
  a store-folder path names "a tool_request brief"; `StoreRecords.version_problem` read by the brief-record job (docs
  only); `ci.store_tools(root, target=None)` reads the gate's target toolkit.
- 2026-11-30 — **Store retire and recency by sequence**. Retire (user ruling 2026-11-30; main's rulings 1–4):
  `python -m auto_research.store retire`, the human's act (`catalog.retire`, `retire_done`; state `retired`, final);
  catalog schema 2 (`catalog_2.sql`, `UPGRADES`, an in-place upgrade under an advisory lock); the reconciler logs no
  flag about a retired product; `records` refuses a retired product's object in the store's words (`RetiredText`,
  `RetiredRecord`); `query.STATES` gains `retired`; review fixes (every declared bucket searched, an unreadable or
  undeletable version named and the deletion left unrecorded for a rerun, a refused replacement decided again, UTC
  dates, a `store_statement_timeout_s` statement timeout); `catalog.retire` accepts an expired claim (main's ruling Q4). Recency by sequence
  (user ruling 2026-11-30, main approving the sites and the mechanism): promotion, forward-only and the human override
  compare claim and move event ids (`claim_seq_sql`, `claim_seq`, `move_seq`, `PRODUCTION_ACTIONS`); snapshots are
  object ids (`_clock` removed); a call's window a range of event ids (`CallIO.window`, `WINDOW_ACTIONS`); `query`
  lists by claim event id; `catalog.products(state)` removed; no schema change. Main's rulings on the recency review:
  `move_seq` raises naming the pointer when no event records it; a catalog silent before a call retried
  (`CATALOG_ATTEMPTS`) then a run incident (`StoreUnreachable`). Main's layering ruling: `StoreUnreachable` lives in
  `store.records`, `store` importing nothing from `agents`. Main's ruling: `tests/test_toolkit_store.py` runs the
  toolkit's store tests with `-m "not live"` (a live test deselected, never skipped).
- 2026-12-01 — Row 6a D (docs): keys and the catalog login named by the seat that holds them (the analyst template
  `producer`, the coordinating seat `reader`); one shell server per executing unit.
- 2026-12-03 — Store liveness row S1: every S3 client through `config.s3_client` (botocore standard mode named,
  `store_s3_attempts` in all, `store_connect_timeout_s`; ingest one attempt); `records.unanswered` (the store's own
  classifier, botocore's standard-mode lists; `agents.react._unanswered` deleted); D8 (main's ruling): an
  unanswered opening listing before a call is `StoreUnreachable`, a run incident; `ci.CIStore._on_call` answers and
  records a `StoreUnreachable` at the opening read as it does a `StoreRecordError` (main's ruling); the guard's
  pin and named-version reads before a call follow D8 (review F1, main's ruling).
- 2026-12-03 — Store liveness row T1: `Credentials.env` and `ENV_NAMES` carry `PGCONNECT_TIMEOUT`
  (`ceil(store_connect_s)`, at least 1); toolkit `storelib` (branch `store-liveness-t1`) pins botocore standard mode
  (client 3 attempts, completion client 1) and relies on libpq for the catalog wait (tested with a silent listener).
- 2026-12-03 — Store liveness row L1: `liveness` asks each server itself (`SERVING`, `NOT_SERVING`, `NOT_RUNNING`;
  gateway 200, IAM any HTTP answer, Postgres PQping, its socket read on NO_RESPONSE) and `down` reads it; `start`
  decides a held set by the record and `liveness` under `launch.lock`, never by `holders` (D1), which is kept for
  stopping, tolerant per descriptor (Q1 a); the record is written before the first spawn and completed with the
  pids (D2); `_stop_postgres` runs `pg_ctl stop` whenever `postmaster.pid` exists (D3); new IAM starts pass
  `--health /health` (Q3 a); `READY_TIMEOUT_S` replaced by `store_ready_timeout_s` and, for stops,
  `store_stop_timeout_s` (main's ruling); `store status` prints one line per server; the xattr placement probe
  names its own attribute (a concurrent-launch race found by the race test).
- 2026-12-03 — Row L1 review: the record's completion inside the start's cleanup scope; `_read_record` raises on an unreadable record instead of reading it as absent; the share wait's bound stated with its last probe round.
- 2026-12-03 — Row L1, main's rulings on the review: a stale `postmaster.pid` (Postgres not running by `liveness`) is never signalled and is renamed aside at a fresh start, its pid logged; a failed start keeps its record while a server still holds `server.lock`.
- 2026-12-03 — Store liveness row C1 (D7): every catalog connection of the store and of the run's launch step
  opens through `catalog.connect`/`aconnect` (the connect timeout `ceil(store_connect_timeout_s)`, at least 1;
  only the establishment retried, by tenacity within `store_catalog_retry_s`, while the server does not answer:
  a timed-out connect by its type, any other failure by PQping `NO_RESPONSE`/`REJECT`; a refusal and
  `NO_ATTEMPT` raised at once; then `StoreUnreachable`); `records.CATALOG_ATTEMPTS`/`CATALOG_RETRY_S` and
  `query._CONNECT_TIMEOUT_S` deleted; `retired` raises `StoreUnreachable`, not `ConnectionError`;
  `health._catalog_problem` tells a refusal from no answer by exception, not text; a call's close asks a silent
  catalog once (`_close_connect`); `tenacity` in `environment.yml`.
- 2026-12-03 — Store liveness row C1, main's rulings: a catalog refusal at a call's opening read is
  `StoreRecordError` (the call not run); `agents.react.execute_catalog_query` raises `StoreUnreachable`.
- 2026-12-03 — Store liveness row G1 (main's ruling, S1 review F2): `CIStore._on_call` records a `StoreUnreachable`
  at a watched call's opening read with `"unreachable": true` (a `StoreRecordError` unmarked, the socket answer
  unchanged); the gate stops that run as `infrastructure.store_unanswered`.
- 2026-12-03 — Store liveness, the lean cut (user ruling: the wheels' own signals, minimal maintenance surface):
  `records.unanswered` is botocore's transport classes only (a `ClientError`, a 503 included, is the store's
  answer; botocore's private retry tables no longer read); a catalog statement did not answer when psycopg marks
  its connection `broken`; no exception text in the outage and refusal messages; `StoreRecords._close_connect`
  and its memo removed (`_catalog` connects); row G2 (an unanswered close as infrastructure) not built.
- 2026-12-03 — Store liveness, two signals (main's size ruling: "L1 has grown into a hand-built process supervisor"):
  alive is `server.lock` (the kernel), serving each server's own answer (`serving` → bool, `down` names the rest);
  a held set is shared once every server serves, else refused naming them, never restarted (the "start that died"
  and "server not running" restarts cut); `NOT_SERVING`, `NOT_RUNNING`, `liveness`, `_described`, `_probes`,
  Postgres's socket fallback, the stale-pid probe (a fresh start sets the file aside unconditionally) and
  `pg_ctl status`'s exit-3 branch deleted; `pg_ctl stop` only when `postmaster.pid`'s pid holds `server.lock`.
- 2026-12-03 — Store liveness review fixes (F2–F7): `launch.status` returns `{}` for a held set without a
  record (the CLI reports it, `store stop` stops it); `query.run` raises `StoreUnreachable` on a broken
  connection; the catalog retry stays tenacity's `stop_after_delay` (main's ruling: an overshoot of one backoff
  accepted); tests for the pin and named-version outages, `_last_events`' broken connection, the ready wait
  and an unreadable record; the `unanswered` and `_confirm_own` entries corrected.
- 2026-12-03 — Store liveness review F1, F9 (main's rulings): `records.unanswered` reads a `ClientError` with a 5xx
  status as the store failing (an outage, a run incident), a 4xx as its answer; residual: an IAM outage reaches a
  run only as a tool's own error. One race test kept (8 launchers on a stopped store); the RunLaunch race test
  deleted.
- 2026-12-03 — Row ST (store liveness tests): `store status` on a local store whose servers are not running asks no catalog (`live keys: catalog not read (its servers are not running)`; it waited `store_catalog_retry_s`, 30 s); `store stop` answers `not running` without it, as before. The versitygw dead-IAM observation moved here from its deleted test.
- 2026-12-03 — Row ST review: residuals recorded: `aconnect` runs PQping in a worker thread, which no test pins since the event-loop gap test was replaced (a ping after a timed-out connection is pinned absent). Main's ruling on review item 2: `store status`/`store stop` ask the catalog only of a running set whose Postgres serves (`launch.serving`), else `catalog not read (its Postgres does not serve)`, `stop` refusing it without `--force`.
- 2026-12-04 — Row S1 (module unit_repl): every agent key's refusals pinned by the servers (S3 destructive and
  reconfiguring calls per class, Postgres DDL, row changes, functions outside the grant, role switches, another's
  claim); no gap found, no policy or grant changed. Residuals recorded: unconditional overwrite adds a version
  (user ruling Q16: no server deny, it would block multipart on versitygw v1.11.0), copy of a pinned version
  refused by versitygw, abort of another's multipart upload, temporary tables and large objects.
- 2026-12-04 — Row D1 (module unit_repl, user ruling 2026-12-04 3): `query.py` deleted with the `catalog_query` tool (the catalog is read by the toolkit's catalog tool); its tests deleted (`tests/test_store_query.py`, the liveness and recency cases), the retire test reads the product row; `tests/live_store.product_record` reads the catalog through `store.catalog`'s readers.
- 2026-12-07 — Row L (module ui_runtime): a run is dead when its lock file exists and no process holds it
  (`run_lock.gone`); `revoke --run` refuses only a run holding its lock (`run_lock.held`); `runtime.json` retired.
- 2026-12-08 — Module retire, rows RT1 and RT2 (user ruling 2026-11-30 option A; main's rulings Q1–Q7; coordinator's calls C1, C2): catalog version 3 (`catalog_3.sql`): `retired_object` (append-only, SELECT for reader), every retire moving its product's `object` rows there under its `retire` event (`object`'s DELETE passes only inside `catalog.retire`, `catalog.retiring`); `catalog.retire`/`retire_done` gain `unit` (the runtime's reconciler login acting for `{run, instance}`, `by` on the event and the answer; a unit's retire of a human ingest refused; the 4-/3-argument forms dropped); `claim` makes a unit-retired recipe again (`claim.reproduce`, in `PRODUCTION_ACTIONS` and `records.WINDOW_ACTIONS`); the v2 → v3 upgrade moves already retired products' rows; `apply_schema` records each upgraded version. `store/retire.py`: the shared core (`retire_product`, `complete_unit_retires`; `RETIRE_ATTEMPTS`, `_retire_in_catalog`, `_delete_retired` moved from `__main__`, whose `_retire` is its client) and what a unit reads (`free_space`, `retire_settings`, `space_refusal`, `products_in_use`, `reproducible_problem`, `run_retirements`). `records.retired` reads `retired_object` (a unit's text names it, its run and the way back); `_lineage_flags`, `_recorded_by`, `_stamp` read `object` ∪ `retired_object`. The reconciler never sweeps a retired version and its qualifier's lineage reads both tables. The launch step completes a unit's cut-short retire (`store.retire.completed`). Tests adapted for C1: the human's cut-short retire reads `retired_objects`; the record check's liveness guard locks `retired_object`.
- 2026-12-08 — Module retire, row RT5: `retirements(run_id)` (sync, `Retirement` records for the report) and `size_text`; one query shared with `run_retirements`.
- 2026-12-08 — Module retire, review fixes F1, F2a, F3, F4, F6 (`logs/dev/reviews/retire.md`): `claim` answers a unit-retired recipe `retired` until its deletion is recorded (`_retire_deleted`; F1); a unit's retire of a nondeterministic product refused by the catalog and by `reproducible_problem` and the core (`nondeterministic`; F3); `products_being_made_from` (a live claim's recipe inputs, F2a); a raced `catalog.retire` refusal raised as its rule (`_refusal_now`), an unanswered listing or delete as `StoreUnreachable`, the CLI printing it (F4); `space_refusal(..., own=)` (F6). The residual of a cut-short unit retire claimed again is closed by F1.
- 2026-12-08 — Module retire, main's ruling F2(b): `products_in_use` takes a version `None` as every version of its key (an open call's unpinned record).
- 2026-12-09 — Module data_sets, row DS1: `ci.pin_data_sets` (a toolkit's declared data sets pinned to their current products' `recipe.json` versions); DS3: the placement check no longer reads config `test_data` (retired).
- 2026-12-09 — Module data_sets, row DS2: the CI store seeds the launch's pinned data sets
  (`throwaway(data_sets={name: DataPin})`): `{"data"}` copies the whole product from the run's store
  (`_copy_product`, shared with the validation copy), `{"data", "path"|"paths"}` named files of it as a
  seeded product, `bucket` optional (the pin's); `TOOLKIT_DATA_SETS` (`ENV_DATA_SETS`) names the sets; a read
  of the run's store that fails is an error and a line on `CIStore.infrastructure`; the folder route
  (`data_sets={name: folder}`) removed; a package whose tests name a data set gets a store (Q6).
- 2026-12-15 — Module data_sets, review fixes (`logs/dev/reviews/data_sets.md`): `CIStore._run_store` reads
  the wheel's signal (botocore's `ClientError` named by its code, `BotoCoreError` and s3transfer's
  `RetriesExceededError` as no answer; anything else raised as itself; L1); a seeded subset's recipe names
  the pin's record (`settings.from`; L2); an object copied once whether named alone or listed by a product
  (L3); `DataPin` refuses a record that is no `recipe.json` (L7).
- 2026-12-15 — Module data_sets, main's rulings: `prefetch` (the pinned products of the data sets the tree's
  tests name, kept in the gate run's one cache before any pytest starts, outside its timeout, heads beside
  the bytes; `PrefetchFailed`, `CopyFailed`; M1); the CI store reads a cached object's head and a recipe's
  listing from the cache (`_head`, `_members_of`); an `OSError` of the pipeline's own while copying (a full
  disk while caching) is `CIStore.copy_failures` (a seed) or `CopyFailed` (the prefetch, a validation copy),
  worded as such (L1's follow-up, closing the residual that charged it to the change); `_read_run_store` the
  one reading of the run's store's answer.
- 2026-12-15 — R8-8: a declared job's store tests get a CI store, its runs unswept (main's ruling A).
- 2026-12-15 — Re-review M2, L2: the prefetch's client and downloads make one attempt each
  (`_prefetch_client`, `_transfer_config`), `prefetch(stopped=)` in place of `abort`; a missing version's
  refusal adds "(that version is gone)".
- 2026-12-17 — Module flag_generation, rows G1 and G2 (step 7: a give-up's `failed` outlived the generation
  that committed; main's rulings A(1) one `live_flag` with a generation, B(1) a clear covers every generation;
  coordinator's calls C1 an old generation's stamp never demotes, C2 the upgrade raises on a row no event
  explains): catalog version 4 (`catalog_4.sql`): `product_flag.generation`, `object.generation`,
  `retired_object.generation`, `generation_at`, `stamp_flags(hash, flags, receipt, generation)`, `live_flag`
  per (product, generation, flag); the pointer rules read the product's own generation; the upgrade backfills
  from the events. `records._stamp` stamps per (product, generation) (window events through `generation_at`),
  `_lineage_flags` walks (product, generation); the qualifier reads the candidate's and each input version's
  generation; the CI seed stamps its claim's generation.
- 2026-12-17 — Module flag_generation G3 (main's ruling: a claim does not outlive the call that opened it): `StoreRecords(producer=)` (the unit's own catalog login, passed by `units.wiring.store_records` for a producer) and `_release`: each call's close gives up every claim the unit's login still holds (`catalog.fail`, `RELEASE_REASON`), so a call the sandbox killed leaves no live claim a retry would renew; a release the catalog could not record is noted on the call's text and retried at the next close. Cost: a killed call's uncommitted bytes are never adopted.
- 2026-12-17 — Module flag_generation G3 review fixes: the release runs at each call's open too (F1: a retry as the next call after a release the catalog could not record no longer renews the failed generation; a failed release at the open refuses the call, `StoreUnreachable` or `StoreRecordError`); held claims filtered on the producer login's principal (F7); its connection bounded by `statement_timeout`, which bounds a row-lock wait too (F6); docs say adoption of a killed call's production survives only a runtime not resumed within the lease, and a view without a producer login releases nothing (F2, F8).
- 2026-12-17 — Module small_defects, row 3: the catalog statement timeout is the setting `store_statement_timeout_s` (default 10), read at each use through `catalog.statement_options()` (libpq `options`, milliseconds) by `StoreRecords.retired`, `_last_events`, `_release` and `retire.retirements`.
- 2026-12-17 — Module small_defects, row 6: `python -m auto_research.store start` turns the launch's refusal (`RuntimeError`: a socket folder others can enter, a taken port, another host) into `SystemExit(<its message>)`, exit 1 with no traceback, as the other actions do.
