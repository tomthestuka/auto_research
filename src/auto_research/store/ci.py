"""The CI pipeline's throwaway store (Phase 3 step 0b, S7): a fresh local store for one test run.

The gate's test run is jailed with no network and never reaches the real store. When the tested
toolkit declares a store tool (a manifest ``writes`` or ``reads``, or a ``record`` argument), a test run gets
a store of its own, started on this host for that run and stopped after it:

```
gate process (host)                                    the CI test run (bwrap --unshare-net)
 throwaway(mirror)                                      sees socket_dir only (bound read-only)
   launch.start: versitygw IAM + gateway + Postgres, 127.0.0.1, temporary folders
   buckets: the mirrored store's, versioning on; the catalog schema applied
   keys.issue: ci_producer (producer), ci_reader (reader)
   socket_dir/
     s3.sock          host relay ──► gateway 127.0.0.1:<s3>  ◄── relay 127.0.0.1:<s3> in the jail
                                                                  (pytest plugin ``ar_store``)
     .s.PGSQL.<port>  Postgres                               ◄── PGHOST=<socket_dir>
     calls.sock       StoreRecords.bracket per watched call  ◄── the return recorder (begin, end)
     seed.sock        a pinned data set, or synthetic bytes  ◄── TOOLKIT_STORE_SEED (a toolkit test)
```
The test process reaches the store with the producer's keys in the standard variables (``AWS_*``,
``PG*``), the reader's under :data:`READER_PREFIX`, the store's name in :data:`ENV_STORE` and the data
sets it can seed in :data:`ENV_DATA_SETS`: each a product the launch pinned in the run's store
(:class:`DataPin`), copied in on a test's request with the run's admin key (module data_sets). The
servers' own state (IAM, versions, the access log, the catalog cluster, the admin key) stays on the
host, outside the jail. What each watched call wrote is read from the store's records by the
runtime's own :class:`~auto_research.store.records.StoreRecords` and handed to the return check.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import socket
import re
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel, ConfigDict, PrivateAttr, field_validator

from auto_research.store.config import AdminEnv

#: Where every throwaway store's folders are made, in ``ar-ci-<uid>/`` (one per user): ``<id>/`` its work
#: folder (root, state and its life lock), ``<id>-s`` its own socket folder, ``<id>-j`` the one the jail
#: binds. A fixed local place outside the temp root (``launch`` refuses a socket folder there), the same
#: for every process of the user whatever its ``TMPDIR``, outside every folder a jail binds otherwise.
PARENT_ROOT = Path("/var/tmp")
#: A store's work folder holds this file locked for the store's life; the kernel lets go when its
#: process ends, however it ends, so a free lock marks a leftover (:func:`sweep_leftovers`).
LIFE_LOCK = "in-use"
#: Seconds a socket folder with no work folder, or a half-made ``.new-…`` folder, is left alone (a store
#: being made or being removed).
SWEEP_GRACE_S = 120
_ID = re.compile(r"^[0-9a-f]{12}$")
#: The units the run's two keys are issued to.
PRODUCER, READER = "ci_producer", "ci_reader"
#: The variable naming the store a CI test run has (unset: none): the name records give.
ENV_STORE = "TOOLKIT_STORE"
#: The unix socket a toolkit test asks for a data set, or stages synthetic bytes, through (see
#: :meth:`CIStore._seed`).
ENV_SEED = "TOOLKIT_STORE_SEED"
#: The data sets the run can seed, by name, space-separated and sorted (the launch's pins of the toolkit's
#: ``ci.yaml`` ``data_sets``); the toolkit's conftest skips a ``data("<name>")`` test whose name it lacks.
ENV_DATA_SETS = "TOOLKIT_DATA_SETS"
#: The prefix of the reader's variables (``AWS_ACCESS_KEY_ID``, ``AWS_SECRET_ACCESS_KEY``, ``PGUSER``,
#: ``PGPASSWORD``); endpoint, region, socket folder, port and database are the producer's.
READER_PREFIX = "TOOLKIT_STORE_READER_"
#: The gate's own variables: the bracket socket the return recorder calls, the S3 relay socket.
ENV_CALLS, ENV_S3_SOCKET = "AR_STORE_CALLS", "AR_STORE_S3_SOCKET"
#: Every store tool of the tree (``{key: [module, fn]}``): the recorder brackets each call, watched or
#: not, so the final sweep can tell a tool's write from one made outside every call.
ENV_TOOLS = "AR_STORE_TOOLS"
#: The brief's validation records as this run's store holds them (a JSON list of ``{store, bucket, key,
#: version_id}``, in the brief's order): the same keys, the versions the copy made.
ENV_VALIDATION = "TOOLKIT_STORE_VALIDATION"
#: The pytest plugin that relays the store's S3 endpoint into the jail's own loopback.
PLUGIN_NAME = "ar_store"
#: A seeded file's product: its kind, the tool named in its recipe.
SEED_KIND, SEED_TOOL = "test_data", "auto_research.ci.seed"
#: The most bytes one test run may seed or copy in (a single PUT each).
SEED_MAX_BYTES = 4 << 30
#: The longest seed request line (synthetic bytes travel base64-encoded in it).
SEED_LINE_MAX = 64 << 20
#: Ports are taken free and released before the servers bind them: tries before giving up.
_START_ATTEMPTS = 3
_CHUNK = 1 << 20


class StoreTools(NamedTuple):
    """The store tools of a toolkit tree (:func:`store_tools`): the packages declaring one, every
    tool's ``writes``, and each store tool's ``(module, fn)``, which the recorder brackets."""

    packages: frozenset[str]
    writes: dict[str, list[str]]
    entries: dict[str, tuple[str, str]]


def store_tools(root: Path, target: Any = None) -> StoreTools:
    """The store tools of the toolkit tree at ``root``, a tree of the toolkit ``target`` (a
    ``ToolkitContract``: the CI pipeline's, its authoring session's; ``None`` only run by hand, the
    unbound default ``toolkit_contract.pipeline_toolkit``): a tool whose manifest entry declares
    ``writes`` or ``reads``, or an argument of kind ``record``. Manifests are read as data
    (``registry.manifest_literal``)."""
    from auto_research.provenance.inputs import declared_kinds
    from auto_research.sandbox.registry import manifest_literal
    from auto_research.toolkit_contract import pipeline_toolkit

    target = target if target is not None else pipeline_toolkit()
    packages, writes, entries = set(), {}, {}
    for package in target.packages(root):
        path = Path(root) / package / "skills" / "__init__.py"
        try:
            manifest = manifest_literal(path.read_text(encoding="utf-8")) if path.is_file() else None
        except (OSError, UnicodeDecodeError):
            manifest = None
        for key, spec in (manifest or {}).items():
            if not isinstance(spec, dict):
                continue
            declared = spec.get("writes")
            writes[str(key)] = [str(w) for w in declared] if isinstance(declared, list) else []
            schema = spec.get("args_schema")
            kinds = declared_kinds(schema) if isinstance(schema, dict) else {}
            if writes[str(key)] or spec.get("reads") or "record" in kinds.values():
                packages.add(package)
                if isinstance(spec.get("module"), str) and isinstance(spec.get("fn"), str):
                    entries[str(key)] = (spec["module"], spec["fn"])
    return StoreTools(frozenset(packages), writes, entries)


def undeclared_store_names(root: Path, packages, declared) -> list[str]:
    """One line per manifest ``writes``/``reads`` entry of ``packages`` (under ``root``) naming a store
    ``declared`` (store names) does not hold: what the structural job and the launch check refuse."""
    from auto_research.sandbox.registry import manifest_literal

    known, out = set(declared), []
    for package in packages:
        path = Path(root) / package / "skills" / "__init__.py"
        try:
            manifest = manifest_literal(path.read_text(encoding="utf-8")) if path.is_file() else None
        except (OSError, UnicodeDecodeError):
            manifest = None
        for key, spec in (manifest or {}).items():
            for field in ("writes", "reads"):
                names = spec.get(field) if isinstance(spec, dict) else None
                for name in names if isinstance(names, list) else []:
                    if isinstance(name, str) and name not in known:
                        out.append(f"{key}: {field} names the store {name!r}, which the configuration does not "
                                   f"declare; name one of {', '.join(sorted(known)) or '(none: declare a store)'}")
    return out


def mirror_of(config: Mapping[str, Any]):
    """The store a CI test run mirrors: the configured default store (``db``), else the first one
    declared; ``None`` when ``config`` declares no store."""
    from auto_research.store import config as store_config

    try:
        declared = store_config.stores(dict(config))
    except ValueError:
        return None
    return next((s for s in declared if s.name == store_config.DEFAULT_STORE), declared[0])


def ci_parent() -> Path:
    """This user's folder of throwaway stores: ``PARENT_ROOT/ar-ci-<uid>``, mode 0700, refused unless it
    is a plain folder of this user's alone."""
    from auto_research.sandbox.jail import _owned_private_dir

    return _owned_private_dir(PARENT_ROOT / f"ar-ci-{os.getuid()}")


def _start_time(pid: int) -> int | None:
    """``pid``'s start time in clock ticks (``/proc/<pid>/stat`` field 22), ``None`` when it is gone,
    exited (a zombie, collected here when it is this process's child) or another user's: with the pid,
    it names one process, never a later one given the same pid."""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return None
        stat = Path(f"/proc/{pid}/stat").read_text()
        fields = stat[stat.rindex(")") + 2:].split()
        if fields[0] in ("Z", "X"):
            with contextlib.suppress(ChildProcessError, OSError):
                os.waitpid(pid, os.WNOHANG)
            return None
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _end(processes: Mapping[int, int | None], wait_s: float = 15.0) -> list[int]:
    """End each ``{pid: start time}`` that is still that process: SIGTERM, then SIGKILL after
    ``wait_s``; the pids it signalled."""
    alive = [pid for pid, started in processes.items() if started is not None and _start_time(pid) == started]
    for pid in alive:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + wait_s
    while any(_start_time(pid) == processes[pid] for pid in alive) and time.monotonic() < deadline:
        time.sleep(0.1)
    for pid in alive:
        if _start_time(pid) == processes[pid]:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
    return alive


def _lock_free(folder: Path) -> bool:
    """Whether ``folder``'s store has ended: its life lock is free. A store's work folder gets its name
    only once its lock is held (:meth:`CIStore._declare`), so a named folder without a held lock is a
    leftover."""
    import fcntl

    try:
        fd = os.open(folder / LIFE_LOCK, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    finally:
        os.close(fd)
    return True


def _server_holders(parent: Path) -> dict[int, tuple[str, bool, int]]:
    """``{pid: (store id, folder removed, start time)}`` of this user's processes holding a store's
    ``server.lock`` under ``parent`` (every server ``launch`` starts inherits it), also one whose folder
    was removed: the servers, never a process that only names a store's path, nor one holding a store's
    life lock (a gate process starting its store holds both). The start time is read before and after,
    so a pid reused meanwhile is left out."""
    root = re.escape(str(parent.resolve()))  # /proc shows resolved paths
    held = re.compile(rf"^{root}/([0-9a-f]{{12}})/state/server\.lock(?: \(deleted\))?$")
    life = re.compile(rf"^{root}/(?:[0-9a-f]{{12}}|\.new-[^/]+)/{re.escape(LIFE_LOCK)}(?: \(deleted\))?$")
    found = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        pid = int(entry.name)
        started = _start_time(pid)
        if started is None:
            continue
        links = []
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            with contextlib.suppress(OSError):  # a file closed during the scan
                links.append(os.readlink(fd))
        match = next((m for link in links if (m := held.match(link))), None)
        if match is None or any(life.match(link) for link in links):
            continue
        if _start_time(pid) == started:
            found[pid] = (match.group(1), match.group(0).endswith(" (deleted)"), started)
    return found


def leftover_folders() -> list[Path]:
    """The folders this user's throwaway stores left behind, read only: an ended store's work and socket
    folders (its life lock free), socket folders with no work folder and a half-made ``.new-…`` folder
    whose lock is free, both past :data:`SWEEP_GRACE_S`. What ``ci-sweep`` removes."""
    try:
        parent = ci_parent()
        entries = {e.name for e in parent.iterdir()}
    except (OSError, RuntimeError):
        return []
    ids = {name for name in entries if _ID.match(name) and (parent / name).is_dir()}
    found: list[Path] = []
    for name in sorted(n for n in entries if n.startswith(".new-")):  # a store that died while being made
        making = parent / name
        try:
            if making.is_dir() and not making.is_symlink() and _lock_free(making) \
                    and time.time() - making.lstat().st_mtime > SWEEP_GRACE_S:
                found.append(making)
        except FileNotFoundError:  # named or removed meanwhile
            continue
    ended = {i for i in ids if _lock_free(parent / i)}
    orphans = {name[:12] for name in entries if _ID.match(name[:12]) and name[12:] in ("-s", "-j")} - ids
    for ident in sorted(ended | orphans):
        targets = [parent / ident, parent / f"{ident}-s", parent / f"{ident}-j"]
        try:
            if ident not in ended and any(time.time() - t.lstat().st_mtime <= SWEEP_GRACE_S
                                          for t in targets if os.path.lexists(t)):
                continue  # a store being made (its socket folders come after its work folder) or removed
        except FileNotFoundError:
            continue
        found += [t for t in targets if os.path.lexists(t)]
    return found


def sweep_leftovers(remove_folders: bool = True) -> list[str]:
    """Clean up what this user's throwaway stores left behind (a gate process killed outright, a folder
    removed under a running store): every server of a store whose life lock is free or whose work folder
    is gone is ended, then those stores' folders are removed (:func:`leftover_folders`). A store in use
    (its lock held) is never touched, nor any process but a store's servers. What it did, one line each.
    Every throwaway start runs it with ``remove_folders=False`` (ending leftover servers only: a removal
    can be gigabytes); ``python -m auto_research.store ci-sweep`` runs it whole, the one way to clean the
    folders, and the launch's preflight item ``store_ci_leftovers`` says when there are some."""
    parent, done = ci_parent(), []
    # Each server judged now, by its own store's lock: a store named meanwhile (another process's)
    # holds its lock, so its servers are left alone.
    servers = _server_holders(parent)
    done += [f"ended leftover server pid {pid}" for pid in _end(
        {pid: started for pid, (ident, removed, started) in servers.items()
         if removed or not (parent / ident).is_dir() or _lock_free(parent / ident)})]
    if not remove_folders:
        return done
    for target in leftover_folders():
        try:
            if target.is_symlink():
                target.unlink()
            elif target.exists():
                shutil.rmtree(target, ignore_errors=True)
            else:
                continue
        except FileNotFoundError:  # removed meanwhile (another sweep)
            continue
        done.append(f"removed {target}")
    return done


def check_ci_leftovers() -> None:
    """Preflight item ``store_ci_leftovers``: a notice (``PreflightWarning``, never a failure) naming how many
    folders the CI pipeline's throwaway stores left behind and their size, and the command that removes
    them."""
    from auto_research.preflight import PreflightWarning

    found = leftover_folders()
    if not found:
        return
    size = 0
    for folder in found:
        for root, _dirs, files in os.walk(folder):
            for name in files:
                with contextlib.suppress(OSError):
                    size += os.lstat(os.path.join(root, name)).st_size
    raise PreflightWarning(f"{len(found)} folder(s) left by the CI pipeline's throwaway stores in {ci_parent()} "
                           f"({size / 2**20:.1f} MiB); run `python -m auto_research.store ci-sweep` to remove them")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _free_ports(n: int) -> list[int]:
    sockets = [socket.socket() for _ in range(n)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def _members(client, record: Mapping[str, str]) -> list[tuple[str, str]]:
    """The object versions a validation record brings: itself, and for a recipe file every object it
    lists (same bucket). Raises ``ValueError`` for a recipe file that does not read as one."""
    from auto_research.store.reconcile import RECIPE_FILE, RECIPE_FILE_MAX, RecipeFile

    members = [(record["key"], record["version_id"])]
    if record["key"].rsplit("/", 1)[-1] == RECIPE_FILE:
        body = client.get_object(Bucket=record["bucket"], Key=record["key"],
                                 VersionId=record["version_id"])["Body"].read(RECIPE_FILE_MAX + 1)
        listed = RecipeFile.model_validate_json(body)
        members += [(o.key, o.version_id) for o in listed.objects]
    return members


def validation_problems(mirror, records) -> tuple[list[str], list[str]]:
    """Why the brief's validation ``records`` cannot reach the CI run, one line each, as ``(missing,
    unreachable)``: missing — a record of a store other than the mirrored one, a bucket it lacks, or an
    object version (or one its recipe file lists) the real store does not hold, the brief's fault;
    unreachable — the real store did not answer, a fault outside the change. Read with the real
    store's admin key, outside every jail."""
    problems, unreachable, client = [], [], None
    for record in records:
        r = dict(record)
        where = f"{r['store']} {r['bucket']}/{r['key']} version {r['version_id']}"
        if mirror is None or r["store"] != mirror.name:
            problems.append(f"{where}: the CI pipeline mirrors the store "
                            f"{mirror.name if mirror is not None else '(none is configured)'} only")
            continue
        if r["bucket"] not in mirror.buckets:
            problems.append(f"{where}: store {mirror.name} has no bucket {r['bucket']}")
            continue
        try:
            client = client or mirror.admin_client("s3")
            for key, version in _members(client, r):
                client.head_object(Bucket=r["bucket"], Key=key, VersionId=version)
        except ValueError as exc:
            problems.append(f"{where}: does not read as a recipe file ({str(exc).splitlines()[0]})")
        except Exception as exc:  # noqa: BLE001 — named to the lead and the coder, with the store's answer
            status = (getattr(exc, "response", None) or {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status in (400, 404, 405):
                problems.append(f"{where}: the store holds no such object version")
            else:
                unreachable.append(f"{where}: the store did not answer ({type(exc).__name__}: {exc})")
    return problems, unreachable


def _keep(o: Mapping[str, Any]) -> dict[str, str]:
    """A record's four fields (``store``, ``bucket``, ``key``, ``version_id``)."""
    return {k: o[k] for k in ("store", "bucket", "key", "version_id")}


def _check_names(store: str, kind: Any, subject: Any, files: Mapping[str, Any]) -> None:
    """Refuse, before anything is claimed, a seed whose kind, subject or file names the store would not
    keep as written: each a plain path of parts (no empty, ``.`` or ``..`` part, no surrounding space or
    control character), no file named ``recipe.json``, no file under another one, keys within 1024 bytes."""
    import unicodedata

    def plain(part: str) -> bool:
        return (bool(part) and part not in (".", "..") and part == part.strip()
                and not any(unicodedata.category(c).startswith("C") for c in part))

    if not (isinstance(kind, str) and isinstance(subject, str) and plain(kind) and plain(subject)
            and "/" not in kind and "/" not in subject):
        raise SeedRefused("name the product's kind and subject, each one plain word with no '/'")
    for name in files:
        parts = name.split("/") if isinstance(name, str) else [""]
        if not all(plain(p) for p in parts) or parts[-1] == "recipe.json":
            raise SeedRefused(f"name each file as plain path parts joined by '/', and none recipe.json ({name!r} "
                              "is not)")
        if any(other != name and other.startswith(name + "/") for other in files):
            raise SeedRefused(f"name files that are no folder of another ({name!r} holds a file below it)")
        if len(f"{kind}/{subject}/xxxxxxxx/{name}".encode()) > 1024:
            raise SeedRefused(f"name each file in under 1000 bytes ({name[:40]!r}… is longer)")


class _HeldSecrets(AdminEnv):
    """A throwaway store's admin secrets, held by the object itself: never in this process's
    environment, which an author harness or a jail started meanwhile could inherit."""

    _held: dict[str, str] = PrivateAttr(default_factory=dict)

    def values(self) -> dict[str, str]:
        return dict(self._held)


class DataPin(BaseModel):
    """A toolkit data set as the launch pinned it (module data_sets): the catalog entry its ``ci.yaml``
    declares (``bucket``, ``kind``, ``subject``), the current product the run's store held for it at the
    launch (``recipe_hash``) and that product's ``recipe.json`` version (``record``: ``{store, bucket,
    key, version_id}``; a record of any other object is refused, as :func:`pin_data_sets` pins only
    recipe files). Recorded on ``run.start``; a resume binds the recorded pins."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bucket: str
    kind: str
    subject: str
    recipe_hash: str
    record: dict[str, str]

    @field_validator("record")
    @classmethod
    def _a_recipe_file(cls, record: dict[str, str]) -> dict[str, str]:
        from auto_research.store.reconcile import RECIPE_FILE

        if not str(record.get("key", "")).endswith("/" + RECIPE_FILE):
            raise ValueError(f"a data set pins its product's {RECIPE_FILE} version: name a record whose key "
                             f"ends in /{RECIPE_FILE}, not {record.get('key')!r}")
        return record


def pin_data_sets(store, declared: Mapping[str, Any]) -> tuple[dict[str, DataPin], list[str]]:
    """``(pins, missing)``: each data set ``declared`` (name → ``toolkit_contract.DataSet``) pinned to the
    product ``store`` holds as "current" for its (bucket, kind, subject) and that product's latest
    ``recipe.json`` version in the catalog; the names with no current product (or none with a recorded
    ``recipe.json``) are ``missing``, sorted. One catalog read with the store's admin login
    (``catalog.connect``): a store that does not answer raises its client's error, a run incident at
    the launch (module data_sets)."""
    from auto_research.store import catalog
    from auto_research.store.reconcile import RECIPE_FILE

    pins: dict[str, DataPin] = {}
    with catalog.connect(store.admin_dsn(), autocommit=True) as conn:
        for name, entry in declared.items():
            row = conn.execute(
                "SELECT o.store, o.bucket, o.key, o.version_id, c.recipe_hash FROM catalog.current c "
                "JOIN catalog.object o ON o.recipe_hash = c.recipe_hash "
                "WHERE c.bucket = %s AND c.kind = %s AND c.subject = %s AND o.key LIKE %s "
                "ORDER BY o.id DESC LIMIT 1",
                (entry.bucket, entry.kind, entry.subject, "%/" + RECIPE_FILE)).fetchone()
            if row is not None:
                pins[name] = DataPin(bucket=entry.bucket, kind=entry.kind, subject=entry.subject, recipe_hash=row[4],
                                     record=dict(zip(("store", "bucket", "key", "version_id"), row[:4])))
    return pins, sorted(set(declared) - set(pins))


class _RunStoreUnread(Exception):
    """A read of the run's (mirrored) store failed: it did not answer, or no longer holds the version.
    A fault outside the change (:func:`_read_run_store`)."""


class PrefetchFailed(RuntimeError):
    """The run's store did not serve a pinned data set to :func:`prefetch` (it refused, did not answer,
    or not within the bound): a fault outside the change (its message names the set and why)."""


class CopyFailed(RuntimeError):
    """The CI pipeline could not keep its own copy of the run's bytes (an ``OSError`` of ours: a full
    disk while caching): a fault outside the change and outside the run's store (main's follow-up to
    review L1). Its message names what was being copied and the error."""


class _PastDeadline(Exception):
    """A prefetch past its bound (or stopped): raised from inside its download (:class:`_Bounded`)."""


#: The error codes botocore names a missing object version by: a HEAD's status, a GET's S3 codes.
_GONE = frozenset({"404", "NoSuchKey", "NoSuchVersion"})
#: The prefetch client's per-read timeout: the admin client's (``store.config._Store.admin_client``).
PREFETCH_READ_TIMEOUT_S = 30


def _transfer_config():
    """s3transfer's config for the prefetch's downloads: one attempt at the stream (its own retries, 5 by
    default, would wait past the prefetch's bound; ``s3transfer.manager.TransferConfig``)."""
    from boto3.s3.transfer import TransferConfig

    return TransferConfig(num_download_attempts=1)


def _prefetch_client(mirror):
    """The prefetch's S3 client: the admin key, :data:`PREFETCH_READ_TIMEOUT_S` per read and **one
    attempt** (``store.config.s3_client(attempts=1)``: botocore's ``retries.total_max_attempts``, as the
    ingest's client, ``store.ingest.client``), so a stalled request ends within one read timeout and the
    prefetch's bound holds (the re-review's M2)."""
    from auto_research.store.config import s3_client

    return s3_client(mirror, read_timeout=PREFETCH_READ_TIMEOUT_S, attempts=1)


def _read_run_store(client, read):
    """``read(client)`` with the run's (mirrored) store's admin S3 client. Whether the store answered
    is the wheel's signal (CLAUDE.md §1), never ours: botocore's ``ClientError`` (it answered and
    refused; its error code named: a HEAD's answer has no body, so its code is the status, ``404``
    for a version it no longer holds), botocore's
    ``BotoCoreError`` (a connection or read error, after the client's standard retries) and
    s3transfer's ``RetriesExceededError`` (a download's stream cut past its retries: it did not
    answer) are each :class:`_RunStoreUnread`, the run's store's fault. Anything else (an ``OSError``
    writing the cache, a fault of this code) is raised as itself."""
    from botocore.exceptions import BotoCoreError, ClientError
    from s3transfer.exceptions import RetriesExceededError

    try:
        return read(client)
    except ClientError as exc:
        error = exc.response.get("Error") or {}
        gone = " (that version is gone)" if str(error.get("Code")) in _GONE else ""
        raise _RunStoreUnread(f"the run's store refused the read ({error.get('Code') or 'no error code'}: "
                              f"{error.get('Message') or exc}){gone}") from exc
    except (BotoCoreError, RetriesExceededError) as exc:
        raise _RunStoreUnread(f"the run's store did not answer ({type(exc).__name__}: {exc})") from exc


class _Bounded(io.FileIO):
    """A cache file being written, refusing a write once ``past()`` is true (:func:`prefetch`'s bound),
    so a download in flight ends there."""

    def __init__(self, path: Path, past) -> None:
        super().__init__(path, "wb")
        self._past = past

    def write(self, data) -> int:
        if self._past():
            raise _PastDeadline()
        return super().write(data)


def _cache_file(cache: Path, bucket: str, key: str, version: str) -> Path:
    """Where ``cache`` keeps one object version of the run's store (its head beside it, ``.head.json``)."""
    return cache / hashlib.sha256(f"{bucket}\0{key}\0{version}".encode()).hexdigest()


def _head(read, path: Path, bucket: str, key: str, version: str) -> dict:
    """The object version's head (``ContentLength``, ``Metadata``): kept beside ``path``, else read
    (``read``: :func:`_read_run_store` over the run's store's client)."""
    kept = path.with_suffix(".head.json")
    if kept.is_file():
        return json.loads(kept.read_text(encoding="utf-8"))
    head = read(lambda c: c.head_object(Bucket=bucket, Key=key, VersionId=version))
    return {"ContentLength": int(head["ContentLength"]), "Metadata": dict(head.get("Metadata") or {})}


def _download(read, path: Path, bucket: str, key: str, version: str, head: dict, past=lambda: False,
              transfer=None) -> None:
    """Keep the object version's bytes at ``path`` (its head first, then the bytes, each moved into place
    whole), unless ``path`` holds them already; ``transfer``: s3transfer's config, else its default."""
    if path.is_file():
        return
    kept, partial = path.with_suffix(".head.json"), path.with_suffix(".part")
    if not kept.is_file():
        kept.with_suffix(".tmp").write_text(json.dumps(head), encoding="utf-8")
        os.replace(kept.with_suffix(".tmp"), kept)
    with _Bounded(partial, past) as handle:
        read(lambda c: c.download_fileobj(bucket, key, handle, ExtraArgs={"VersionId": version},
                                          **({"Config": transfer} if transfer is not None else {})))
    os.replace(partial, path)


def _recipe_listing(path: Path):
    """The ``recipe.json`` cached at ``path`` as its :class:`RecipeFile`; one that does not read as one
    (pydantic's ``ValidationError``) is :class:`_RunStoreUnread`, the run's store's fault."""
    from pydantic import ValidationError

    from auto_research.store.reconcile import RECIPE_FILE_MAX, RecipeFile

    with open(path, "rb") as handle:
        body = handle.read(RECIPE_FILE_MAX + 1)
    try:
        return RecipeFile.model_validate_json(body)
    except ValidationError as exc:
        raise _RunStoreUnread(f"its recipe.json does not read as one ({str(exc).splitlines()[0]})") from exc


def prefetch(mirror, pins: Mapping[str, DataPin], cache: Path, *, timeout_s: float,
             stopped=lambda: False) -> None:
    """Keep in ``cache`` every object of each pinned product in ``pins`` (``{name: DataPin}``): its
    ``recipe.json`` version and every object it lists, each with its head, read from the run's store
    ``mirror`` with its admin key, outside every jail (module data_sets, main's ruling M1). The gate
    calls it once per gate run, before any pytest starts and outside its timeout, so a test's seed is
    a local copy into its throwaway store (:class:`CIStore` reads ``cache`` first). Bounded by
    ``timeout_s``, checked before each object and on each write of one (``stopped()`` true ends it too),
    its requests made once each (:func:`_prefetch_client`, :func:`_transfer_config`), so it ends within
    one stalled request (connect and read timeouts) past the bound.
    Raises :class:`PrefetchFailed` when the run's store did not serve a set (its answer read by
    :func:`_read_run_store`, or not within ``timeout_s``) and :class:`CopyFailed` for an ``OSError`` of
    our own (a full disk while caching), each naming the set and its pin; both lie outside the change."""
    until = time.monotonic() + timeout_s

    def past() -> bool:
        return time.monotonic() > until or bool(stopped())

    client, transfer = None, _transfer_config()

    def read(fn):
        nonlocal client
        client = client or _prefetch_client(mirror)
        return _read_run_store(client, fn)

    def keep(bucket: str, key: str, version: str) -> Path:
        if past():
            raise _PastDeadline()
        path = _cache_file(cache, bucket, key, version)
        if not path.is_file():
            _download(read, path, bucket, key, version, _head(read, path, bucket, key, version), past, transfer)
        return path

    for name, pin in sorted(pins.items()):
        where = (f"data set {name!r}, pinned at the launch as {pin.record['bucket']}/{pin.record['key']} version "
                 f"{pin.record['version_id']}")
        try:
            for o in _recipe_listing(keep(pin.bucket, pin.record["key"], pin.record["version_id"])).objects:
                keep(pin.bucket, o.key, o.version_id)
        except _RunStoreUnread as exc:
            raise PrefetchFailed(f"{where}: {exc}") from None
        except _PastDeadline:
            raise PrefetchFailed(f"{where}: the run's store did not serve it within {timeout_s:g} s"
                                 + (" (the run was stopped)" if stopped() else "")) from None
        except OSError as exc:
            raise CopyFailed(f"{where}: the CI pipeline could not keep its copy ({type(exc).__name__}: {exc})") from None


class ValidationRefused(RuntimeError):
    """The brief's validation data cannot be copied for a reason of the brief's own (too large, a
    recipe the run's catalog refuses): the lead's to fix, never a fault outside the change."""


class SeedRefused(ValueError):
    """A seed request this run cannot serve (its message is the test's)."""


class CIStore:
    """One throwaway store for one CI test run (:func:`throwaway`). ``env``: the test process's
    variables; ``socket_dir``: the folder the jail binds read-only; ``calls``: what the store recorded
    of each bracketed call (``{call, tool, flags, notes, writes}`` or ``{call, tool, error}``);
    ``infrastructure``: one line per seed the run's store could not serve (it did not answer, or no
    longer holds a pinned version); ``copy_failures``: one line per seed the pipeline could not copy
    (an ``OSError`` of its own, a full disk while caching); both faults outside the change the gate
    does not judge."""

    def __init__(self, mirror, *, data_sets: Mapping[str, DataPin] | None = None, validation=(),
                 writes: Mapping[str, list[str]] | None = None, cache: Path | None = None,
                 tools: Mapping[str, tuple[str, str]] | None = None) -> None:
        self.mirror = mirror
        self.data_sets = {name: DataPin.model_validate(pin) for name, pin in (data_sets or {}).items()}
        self.infrastructure: list[str] = []
        self.copy_failures: list[str] = []
        self.writes = dict(writes or {})
        self.validation = [dict(r) for r in validation]
        self.cache = Path(cache) if cache is not None else None
        self.tools = dict(tools or {})
        self._made: set[tuple[str, str, str]] = set()  # (bucket, key, version) seeded or copied in
        # What was copied in from the run's store, by its (bucket, key, version) there: each object's copy,
        # and each record's (its copy, its listed objects' copies).
        self._copied: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._products: dict[tuple[str, str, str], tuple[dict[str, Any], list[dict[str, Any]]]] = {}
        self._real = None  # the run's store's admin S3 client
        self.run = f"ci-{secrets.token_hex(4)}"
        self.calls: list[dict[str, Any]] = []
        self.env: dict[str, str] = {}
        self.store = None
        self._dirs: list[Path] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._servers: list[asyncio.AbstractServer] = []
        self._seed_lock = threading.Lock()
        self._seeded_bytes = 0
        self.records = None
        self._jail_dir: Path | None = None
        self._life = None  # the open, locked LIFE_LOCK file
        self._pids: dict[int, int] = {}  # the store's server processes (pid: start time)

    @property
    def socket_dir(self) -> Path:
        """The folder the jail binds: the relay, bracket and seed sockets and a link to Postgres's
        socket, apart from the store's own socket folder (its IAM socket stays out of the jail)."""
        return self._jail_dir

    # -- start and stop ----------------------------------------------------------------------------

    def start(self) -> CIStore:
        from auto_research.store import launch

        with contextlib.suppress(Exception):  # best effort: a leftover never keeps a store from starting
            sweep_leftovers(remove_folders=False)  # its servers only; `ci-sweep` removes folders
        for attempt in range(_START_ATTEMPTS):
            self.store, self._pids = self._declare(), {}
            try:
                record = launch.start(self.store)
                self._pids = {pid: _start_time(pid) for pid in (record.get("pids") or {}).values() if pid}
                break
            except BaseException as exc:
                # A port taken between choosing it and binding it shows as a server that exits or
                # does not answer: tried again on new ports, the last failure raised.
                with contextlib.suppress(Exception):
                    launch.stop(self.store)
                _end(self._pids)
                self._remove_folders()
                if attempt == _START_ATTEMPTS - 1 or not isinstance(exc, RuntimeError):
                    raise
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name=f"ci-store-{self.run}", daemon=True)
        self._thread.start()
        self._call(self._serve())
        if self.validation:
            self.env[ENV_VALIDATION] = json.dumps(self._copy_validation())
        return self

    def _declare(self):
        """A local store in fresh temporary folders on free ports, named and bucketed like the mirror;
        its admin secrets are fresh and held by the store object alone (:class:`_HeldSecrets`)."""
        from auto_research.store.config import LocalStore

        import fcntl

        ident, parent = secrets.token_hex(6), ci_parent()
        # Made under a name no sweep reads, locked, then named: a named folder's lock is always held.
        making = Path(tempfile.mkdtemp(prefix=".new-", dir=parent))
        self._dirs = [making]
        self._life = open(making / LIFE_LOCK, "w")
        fcntl.flock(self._life, fcntl.LOCK_EX)
        os.rename(making, work := parent / ident)
        self._dirs = [work]
        for suffix in ("-s", "-j"):
            (folder := parent / f"{ident}{suffix}").mkdir(mode=0o700)
            self._dirs.append(folder)
        sockets, self._jail_dir = self._dirs[1], self._dirs[2]
        (work / "root").mkdir()
        admin = _HeldSecrets(s3_access_key="AR_CI_S3_KEY", s3_secret_key="AR_CI_S3_SECRET",
                             catalog_password="AR_CI_PG_PASSWORD")
        admin._held = {"s3_access_key": f"ci{secrets.token_hex(8)}", "s3_secret_key": secrets.token_urlsafe(24),
                       "catalog_password": secrets.token_urlsafe(24)}
        s3, iam, catalog = _free_ports(3)
        return LocalStore(name=self.mirror.name, kind="local", root=work / "root", state_dir=work / "state",
                          socket_dir=sockets, ports={"s3": s3, "iam": iam, "catalog": catalog},
                          buckets=self.mirror.buckets, synthetic_buckets=self.mirror.synthetic_buckets,
                          admin_env=admin)

    async def _serve(self) -> None:
        from auto_research.store import keys
        from auto_research.store.records import StoreRecords, writable_area

        client = self.store.admin_client("s3")
        for bucket in self.store.buckets:
            await asyncio.to_thread(client.create_bucket, Bucket=bucket)
            await asyncio.to_thread(client.put_bucket_versioning, Bucket=bucket,
                                    VersioningConfiguration={"Status": "Enabled"})
        producer = await keys.issue(self.store, PRODUCER, "producer", self.run)
        reader = await keys.issue(self.store, READER, "reader", self.run)
        self.records = StoreRecords(agent=producer.principal, run=self.run, stores=[self.store],
                                    writable=writable_area([self.store.name], stores=[self.store]))
        where = self._jail_dir
        # A hard link reaches the same socket from the jail's folder (connect resolves the inode).
        os.link(self.store.catalog_socket, where / self.store.catalog_socket.name)
        self._servers = [
            await asyncio.start_unix_server(self._relay, path=str(where / "s3.sock")),
            await asyncio.start_unix_server(self._on_call, path=str(where / "calls.sock")),
            await asyncio.start_unix_server(self._on_seed, path=str(where / "seed.sock"), limit=SEED_LINE_MAX),
        ]
        reader_env = reader.env()
        self.env = {
            **producer.env(), "PGHOST": str(where), ENV_STORE: self.store.name, ENV_SEED: str(where / "seed.sock"),
            **{READER_PREFIX + name: reader_env[name]
               for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "PGUSER", "PGPASSWORD")},
            ENV_CALLS: str(where / "calls.sock"), ENV_S3_SOCKET: str(where / "s3.sock"),
            ENV_TOOLS: json.dumps({key: list(entry) for key, entry in self.tools.items()}),
            ENV_DATA_SETS: " ".join(sorted(self.data_sets)),
        }

    def _call(self, coro, timeout: float | None = None):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def stop(self) -> None:
        """Stop the servers and remove every folder the store used; idempotent."""
        from auto_research.store import launch

        try:
            if self._loop is not None:
                with contextlib.suppress(Exception):
                    self._call(self._close(), timeout=30)
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join(timeout=30)
                if not self._loop.is_running():  # a stalled loop thread dies with the process (daemon)
                    self._loop.close()
                self._loop = None
        finally:
            try:
                if self.store is not None:
                    with contextlib.suppress(Exception):  # a folder removed under the store: by pid below
                        launch.stop(self.store)
                    _end(self._pids)  # what is still running of its servers (their folder gone, say)
                    self._pids = {}
            finally:
                self._remove_folders()

    async def _close(self) -> None:
        for server in self._servers:
            server.close()
        # A connection still open (a client that died mid-call) ends with the loop, not after it.
        for task in [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]:
            task.cancel()
        for server in self._servers:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 5)

    def _remove_folders(self) -> None:
        for folder in reversed(self._dirs):  # the work folder (and its life lock) last
            shutil.rmtree(folder, ignore_errors=True)
        self._dirs = []
        if self._life is not None:
            self._life.close()
            self._life = None

    def _copy_validation(self) -> list[dict[str, str]]:
        """Copy each validation record into this store (:meth:`_copy_product`); the records as this store
        holds them, in the brief's order."""
        out = []
        for r in self.validation:
            try:
                marker, _objects = self._copy_product(r, lambda why, r=r: ValidationRefused(
                    f"validation record {r['bucket']}/{r['key']}: {why}; name fewer records, one per recipe"))
            except OSError as exc:  # our own copy (a full disk while caching), never the brief's or the store's
                raise CopyFailed(f"validation record {r['bucket']}/{r['key']} version {r['version_id']}: the CI "
                                 f"pipeline could not keep its copy ({type(exc).__name__}: {exc})") from None
            out.append({k: marker[k] for k in ("store", "bucket", "key", "version_id")})
        return out

    def _run_store(self, read):
        """``read(client)`` with the run's store's admin S3 client, its answer read by
        :func:`_read_run_store`."""
        self._real = self._real or self.mirror.admin_client("s3")
        return _read_run_store(self._real, read)

    def _fetch(self, bucket: str, key: str, version: str, refuse, *, count: bool = True) -> tuple[Path, dict]:
        """One object version of the run's store, as a file of :attr:`cache` and its head, read from the
        run's store only when the cache lacks it (:func:`prefetch` filled it before the run; else fetched
        once per gate run); refused (``refuse(why)``) past :data:`SEED_MAX_BYTES`, counted unless ``count``
        is false (its caller counts it when it stores it)."""
        path = _cache_file(self.cache or Path(self._dirs[0]), bucket, key, version)
        head = _head(self._run_store, path, bucket, key, version)
        if self._seeded_bytes + int(head["ContentLength"]) > SEED_MAX_BYTES:
            raise refuse(f"copying it would take this run past {SEED_MAX_BYTES >> 30} GiB")
        if count:
            self._seeded_bytes += int(head["ContentLength"])
        _download(self._run_store, path, bucket, key, version, head)
        return path, head

    def _members_of(self, record: Mapping[str, str], refuse) -> list[tuple[str, str]]:
        """The object versions ``record`` brings (:func:`_members`), its ``recipe.json`` read through the
        cache (:meth:`_fetch`, uncounted)."""
        from auto_research.store.reconcile import RECIPE_FILE

        members = [(record["key"], record["version_id"])]
        if record["key"].rsplit("/", 1)[-1] == RECIPE_FILE:
            path, _head_ = self._fetch(record["bucket"], record["key"], record["version_id"], refuse, count=False)
            members += [(o.key, o.version_id) for o in _recipe_listing(path).objects]
        return members

    def _put(self, bucket: str, key: str, body, meta: dict) -> dict[str, Any]:
        done = self.records.client(self.store.name).put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*",
                                                               Metadata=meta)
        self._made.add((bucket, key, done["VersionId"]))
        return {"store": self.store.name, "bucket": bucket, "key": key, "version_id": done["VersionId"]}

    def _copy_product(self, record: Mapping[str, str], refuse) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Copy ``record``'s object version (for a recipe file, every object it lists too) from the run's
        store into this one, at the same bucket and key with the same metadata; a recipe file becomes a
        committed, verified product here, its recipe as it is, its listing naming the new versions.
        ``(the record's copy, its listed objects' copies)``, once per record; each object is copied once,
        whether a record names it alone or a recipe file lists it. ``refuse(why)``: the
        exception for a copy this run cannot take (past :data:`SEED_MAX_BYTES`, a recipe the catalog
        refuses); a failed read of the run's store raises :class:`_RunStoreUnread`."""
        from psycopg.types.json import Jsonb

        from auto_research.store import catalog
        from auto_research.store import reconcile as rc

        bucket, where = record["bucket"], (record["bucket"], record["key"], record["version_id"])
        if where in self._products:
            return self._products[where]
        if where in self._copied:  # one object a product copied earlier listed (review L3)
            self._products[where] = (self._copied[where], [])
            return self._products[where]
        members = self._members_of(record, refuse)
        listed_copies = []
        for key, version in members[1:]:  # a recipe file's objects
            if (bucket, key, version) not in self._copied:
                path, head = self._fetch(bucket, key, version, refuse)
                with open(path, "rb") as handle:
                    self._copied[(bucket, key, version)] = {
                        **self._put(bucket, key, handle, head.get("Metadata") or {}),
                        "sha256": _sha256(path), "size": path.stat().st_size}
            listed_copies.append(self._copied[(bucket, key, version)])
        path, head = self._fetch(*where, refuse)
        meta = dict(head.get("Metadata") or {})
        if len(members) == 1:  # one object, kept in `_copied` too: a later product listing it reuses it (L3)
            with open(path, "rb") as handle:
                self._copied[where] = {**self._put(bucket, record["key"], handle, meta), "sha256": _sha256(path),
                                       "size": path.stat().st_size}
            self._products[where] = (self._copied[where], [])
            return self._products[where]
        listed = rc.RecipeFile.model_validate_json(path.read_bytes())
        listed.objects = [rc.RecipeObject(key=o.key, version_id=c["version_id"], sha256=o.sha256, size=o.size)
                          for o, c in zip(listed.objects, listed_copies)]
        rewritten = listed.model_dump_json().encode()
        meta[rc.META_SHA256] = hashlib.sha256(rewritten).hexdigest()
        marker = {**self._put(bucket, record["key"], rewritten, meta), "sha256": meta[rc.META_SHA256],
                  "size": len(rewritten)}
        with catalog.connect(self.store.admin_dsn(), autocommit=True) as conn:
            answer = conn.execute("SELECT catalog.claim(%s)", (Jsonb(listed.recipe),)).fetchone()[0]
            if answer["status"] != "claimed":
                raise refuse(f"its recipe could not be recorded in the CI store ({answer['status']})")
            conn.execute("SELECT catalog.commit(%s, %s, %s, %s)",
                         (answer["recipe_hash"], Jsonb([*listed_copies, marker]),
                          meta.get(rc.META_TOOLKIT_COMMIT) or "ci-copy", meta.get(rc.META_ENV_FINGERPRINT) or "ci-copy"))
            conn.execute("SELECT catalog.verify(%s)", (answer["recipe_hash"],))
        self._products[where] = (marker, listed_copies)
        return self._products[where]

    # -- the S3 relay ------------------------------------------------------------------------------

    async def _relay(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One connection from the jail, carried byte for byte to the gateway on 127.0.0.1."""
        try:
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.store.ports.s3)
        except OSError:
            writer.close()
            return

        async def pump(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
            try:
                while data := await source.read(_CHUNK):
                    sink.write(data)
                    await sink.drain()
                if sink.can_write_eof():
                    sink.write_eof()
            except (ConnectionError, OSError):
                pass

        try:
            await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))
        finally:
            for w in (up_writer, writer):
                w.close()

    # -- the bracket around each watched call ------------------------------------------------------

    async def _on_call(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One watched call: ``{"call", "tool"}`` opens the bracket (answered ``{"ok": true}`` once the
        store is listed); the next line, or the connection's end, closes it. What the store recorded
        is kept in :attr:`calls`; the second answer follows. A store that refuses or does not answer
        the opening read (``StoreRecordError``, ``StoreUnreachable``) is answered with its own error,
        recorded for the call; one that did not answer (``StoreUnreachable``) is recorded
        ``"unreachable": True``, a fault outside the change the gate does not judge (row G1)."""
        from auto_research.store.records import StoreRecordError, StoreUnreachable

        try:
            begin = json.loads(await reader.readline() or b"{}")
            call, tool = str(begin.get("call", "")), str(begin.get("tool", ""))
            try:
                async with self.records.bracket(declared=self.writes.get(tool, ())) as io:
                    writer.write(b'{"ok": true}\n')
                    await writer.drain()
                    await reader.readline()
            except (StoreRecordError, StoreUnreachable) as exc:
                self.calls.append({"call": call, "tool": tool, "error": str(exc),
                                   **({"unreachable": True} if isinstance(exc, StoreUnreachable) else {})})
                writer.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
            else:
                self.calls.append(await asyncio.to_thread(self._facts, call, tool, io))
                writer.write(b'{"ok": true}\n')
            await writer.drain()
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            writer.close()

    def _facts(self, call: str, tool: str, io) -> dict[str, Any]:
        """What the return check judges of one call's writes: each version as recorded, its metadata,
        and for a recipe file its text and the catalog's hash of the recipe it holds."""
        import psycopg
        from psycopg.types.json import Jsonb

        from auto_research.store import catalog
        from auto_research.store.reconcile import RECIPE_FILE, RECIPE_FILE_MAX
        from auto_research.store.records import StoreUnreachable

        client = self.records.client(self.store.name)
        writes = []
        for written in io.writes:
            entry = written.model_dump(mode="json")
            if not written.delete_marker:
                where = dict(Bucket=written.bucket, Key=written.key, VersionId=written.version_id)
                try:
                    entry["metadata"] = client.head_object(**where).get("Metadata") or {}
                    body = (client.get_object(**where)["Body"].read(RECIPE_FILE_MAX + 1)
                            if written.key.rsplit("/", 1)[-1] == RECIPE_FILE else None)
                except Exception as exc:  # noqa: BLE001 — named to the coder as a write that could not be read
                    entry["read_error"] = f"{type(exc).__name__}: {exc}"
                    body = None
                if body is not None:
                    entry["recipe_file"] = body.decode("utf-8", "replace") if len(body) <= RECIPE_FILE_MAX else None
                    try:
                        parsed = json.loads(body) if entry["recipe_file"] else None
                    except ValueError:
                        parsed = None  # judged as no recipe file by the return check
                    recipe = parsed.get("recipe") if isinstance(parsed, dict) else None
                    if isinstance(recipe, dict):
                        try:
                            with catalog.connect(self.store.admin_dsn(), autocommit=True) as conn:
                                entry["recipe_hash_computed"] = conn.execute(
                                    "SELECT catalog.recipe_hash(%s)", (Jsonb(recipe),)).fetchone()[0]
                        except (psycopg.Error, StoreUnreachable) as exc:
                            entry["read_error"] = f"the catalog did not hash its recipe ({type(exc).__name__}: {exc})"
            writes.append(entry)
        facts = {"call": call, "tool": tool, "flags": sorted(io.flags), "carried": sorted(io.carried),
                 "notes": list(io.notes), "writes": writes, "producer": self.records.agent}
        # Ruling A: each product's catalog row (state, owner, recipe inputs), and the product each pinned
        # read and each recipe input belongs to (an object row), so the check can tell whether the
        # recipes name what the call read.
        reads = [r.object for r in io.reads if r.object is not None]
        hashes = sorted({(w.get("metadata") or {}).get("recipe-hash") for w in writes} - {None})
        try:
            with catalog.connect(self.store.admin_dsn(), autocommit=True) as conn:
                def product_of(o: Mapping[str, Any]) -> str | None:
                    row = conn.execute("SELECT recipe_hash FROM catalog.object WHERE store = %s AND bucket = %s "
                                       "AND key = %s AND version_id = %s",
                                       (o.get("store"), o.get("bucket"), o.get("key"), o.get("version_id"))).fetchone()
                    return row[0] if row else None

                facts["reads"] = [{**(o := r.model_dump(include={"store", "bucket", "key", "version_id"})),
                                   "product": product_of(o)} for r in reads]
                products = {}
                for recipe_hash in hashes:
                    row = conn.execute("SELECT state, owner, recipe FROM catalog.product WHERE recipe_hash = %s",
                                       (recipe_hash,)).fetchone()
                    products[recipe_hash] = None if row is None else {
                        "state": row[0], "owner": row[1],
                        "inputs": [{**i, "product": product_of(i)} for i in (row[2] or {}).get("inputs", [])
                                   if isinstance(i, dict)]}
                facts["products"] = products
        except (psycopg.Error, StoreUnreachable) as exc:
            facts["catalog_error"] = f"{type(exc).__name__}: {exc}"
        return facts

    def sweep(self) -> list[dict[str, str]]:
        """Ruling E, after the run: every version in the store that no bracketed call wrote and the
        pipeline did not seed or copy in (a test's own write, a tool's leftover thread or process
        writing after its call returned)."""
        client = self.records.client(self.store.name)
        attributed = set(self._made) | {(w["bucket"], w["key"], w["version_id"])
                                        for c in self.calls for w in c.get("writes", [])}
        outside = []
        for bucket in self.store.buckets:
            for page in client.get_paginator("list_object_versions").paginate(Bucket=bucket):
                for v in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]:
                    if (bucket, v["Key"], v["VersionId"]) not in attributed:
                        outside.append({"bucket": bucket, "key": v["Key"], "version_id": v["VersionId"]})
        return outside

    # -- seeding a data set, or synthetic bytes -----------------------------------------------------

    async def _on_seed(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                request = json.loads(await reader.readline() or b"{}")
                answer = await asyncio.to_thread(self._seed, request)
            except SeedRefused as exc:
                answer = {"error": str(exc)}
            except ValueError:  # past the line limit, or no JSON
                answer = {"error": f"send one JSON line of at most {SEED_LINE_MAX >> 20} MiB"}
            except Exception as exc:  # noqa: BLE001 — the test reads why its seed was not stored
                answer = {"error": f"the pipeline could not store the seed ({type(exc).__name__}: {exc})"}
            writer.write((json.dumps(answer) + "\n").encode())
            await writer.drain()
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            writer.close()

    def _seed(self, request: Mapping[str, Any]) -> dict[str, Any]:
        """One seed request, answered ``{"record": ...}`` (or ``{"record", "objects"}``):

        * ``{"data": <data set>}`` — the product the launch pinned for it (:class:`DataPin`), copied in
          from the run's store (:meth:`_copy_product`): the same keys at new versions, its recipe as it
          is; the record is its ``recipe.json``, ``objects`` each file's;
        * ``{"data", "path": <file of the product>}`` — that file (a path relative to the product's
          folder, where its ``recipe.json`` lies), as a product of kind :data:`SEED_KIND`, subject the
          data set; the record is the file's own;
        * ``{"data", "paths": [<file>, ...]}`` — those files as one such product; the record is its
          ``recipe.json``, ``objects`` each file's (either form's recipe names the pin's record in its
          settings, ``from``: the product the files were cut from);
        * ``{"kind", "subject", "bucket", "files": {<name>: <base64 bytes>}}`` — synthetic bytes a test
          stages (main's ruling 2), as a product of that kind and subject; answered as ``paths``.

        A data request may name ``bucket``, the pin's. Each product is stored with the admin key as a
        committed, verified product (create-only, recorded as seeded: outside every call window, so the
        sweep passes it). The same request again answers the same. A read of the run's store that fails
        is answered as an error and recorded in :attr:`infrastructure`."""
        forms = ('send {"data": "<data set>"} for its whole product, with "path": "<file of it>" or "paths": '
                 '[<file>, ...] for some of its files; or {"kind", "subject", "bucket", "files": '
                 '{"<name>": "<base64>"}}')
        if not isinstance(request, Mapping):
            raise SeedRefused(forms)
        if "files" in request:
            bucket = request.get("bucket")
            if not isinstance(bucket, str) or bucket not in self.store.buckets:
                raise SeedRefused(f"name a bucket of store {self.store.name}: {', '.join(self.store.buckets)}")
            return self._seed_synthetic(request, bucket)
        name = request.get("data")
        rels = [request.get("path")] if "path" in request else request.get("paths") if "paths" in request else None
        if not (isinstance(name, str) and name.strip() and (rels is None or (
                isinstance(rels, list) and rels and all(isinstance(r, str) and r.strip() for r in rels)))):
            raise SeedRefused(forms)
        if name not in self.data_sets:
            raise SeedRefused(f"name a data set this CI pipeline provides: {', '.join(sorted(self.data_sets)) or 'none'}")
        pin = self.data_sets[name]
        if request.get("bucket", pin.bucket) != pin.bucket:
            raise SeedRefused(f"data set {name!r} lies in bucket {pin.bucket}: name {pin.bucket} or leave \"bucket\" out")

        def refuse(why: str) -> SeedRefused:
            return SeedRefused(f"data set {name!r}: {why}; seed the files a test reads, "
                               f'{{"data": "{name}", "paths": [...]}}')

        try:
            with self._seed_lock:
                if rels is None:
                    marker, objects = self._copy_product(pin.record, refuse)
                    return {"record": _keep(marker), "objects": [_keep(o) for o in objects]}
                members = self._members_of(pin.record, refuse)
                folder = pin.record["key"].rsplit("/", 1)[0] + "/"
                held = {key[len(folder):]: (key, version) for key, version in members[1:] if key.startswith(folder)}
                for rel in rels:
                    if rel not in held:
                        listed = sorted(held)
                        raise SeedRefused(f"data set {name!r} holds no file {rel!r}; name one of its files: "
                                          + ", ".join(listed[:50]) + (f" and {len(listed) - 50} more" if len(listed) > 50 else ""))
                files = {rel: self._fetch(pin.bucket, *held[rel], refuse, count=False)[0] for rel in dict.fromkeys(rels)}
        except _RunStoreUnread as exc:
            line = (f"data set {name!r}, pinned at the launch as {pin.record['bucket']}/{pin.record['key']} version "
                    f"{pin.record['version_id']}: {exc}")
            self.infrastructure.append(line)
            raise SeedRefused(f"{line}. This lies outside the change; the CI pipeline does not judge this run.") from None
        except OSError as exc:  # our own copy (a full disk while caching): neither the store's nor the change's
            line = (f"data set {name!r}, pinned at the launch as {pin.record['bucket']}/{pin.record['key']} version "
                    f"{pin.record['version_id']}: the CI pipeline could not keep its copy ({type(exc).__name__}: {exc})")
            self.copy_failures.append(line)
            raise SeedRefused(f"{line}. This lies outside the change; the CI pipeline does not judge this run.") from None
        _check_names(self.store.name, SEED_KIND, name, files)
        # The pin's record names the product the files were cut from (review L2): one recipe per pin.
        recipe = {"kind": SEED_KIND, "subject": name, "tool": SEED_TOOL, "algorithm_version": "1",
                  "settings": {"bucket": pin.bucket, "from": dict(pin.record),
                               **({"path": next(iter(files))} if "path" in request else {"paths": sorted(files)})},
                  "inputs": []}
        objects, marker = self._store_seeded(pin.bucket, recipe, files)
        return {"record": objects[0]} if "path" in request else {"record": marker, "objects": objects}

    def _seed_synthetic(self, request: Mapping[str, Any], bucket: str) -> dict[str, Any]:
        import base64
        import binascii

        kind, subject, files = request.get("kind"), request.get("subject"), request.get("files")
        if not isinstance(files, dict) or not files or not all(isinstance(b, str) for b in files.values()):
            raise SeedRefused('send "files": {"<name inside the product>": "<base64 bytes>"}, at least one')
        _check_names(self.store.name, kind, subject, files)
        try:
            data = {name: base64.b64decode(body, validate=True) for name, body in files.items()}
        except (binascii.Error, ValueError):
            raise SeedRefused("encode each file's bytes with standard base64 (base64.b64encode)") from None
        recipe = {"kind": kind, "subject": subject, "tool": SEED_TOOL, "algorithm_version": "1",
                  "settings": {"bucket": bucket, "files": {n: hashlib.sha256(b).hexdigest() for n, b in data.items()}},
                  "inputs": []}
        # Synthetic bytes (main's ruling A): every read of them carries `synthetic`, in any bucket.
        objects, marker = self._store_seeded(bucket, recipe, data, flags=("synthetic",))
        return {"record": marker, "objects": objects}

    def _store_seeded(self, bucket: str, recipe: dict, files: Mapping[str, Path | bytes],
                      flags: tuple[str, ...] = ()) -> tuple[list[dict], dict]:
        """Store ``files`` (a path or bytes each) as the committed, verified product of ``recipe``, its
        catalog row stamped with ``flags`` (``catalog.stamp_flags``); ``(each file's record, the recipe
        file's record)``. Counted against :data:`SEED_MAX_BYTES`."""
        import io

        from psycopg.types.json import Jsonb

        from auto_research.store import catalog
        from auto_research.store import reconcile as rc

        with self._seed_lock, catalog.connect(self.store.admin_dsn(), autocommit=True) as conn:
            answer = conn.execute("SELECT catalog.claim(%s)", (Jsonb(recipe),)).fetchone()[0]
            if answer["status"] == "reuse":
                prefix = f"{recipe['kind']}/{recipe['subject']}/{answer['recipe_hash'][:8]}"
                by_key = {o["key"]: o for o in answer["objects"]}
                return ([_keep(by_key[f"{prefix}/{name}"]) for name in files],
                        _keep(by_key[f"{prefix}/{rc.RECIPE_FILE}"]))
            if answer["status"] != "claimed":
                raise SeedRefused(f"the seed could not be stored ({answer['status']}: {answer.get('reason', '')})")
            size = sum(f.stat().st_size if isinstance(f, Path) else len(f) for f in files.values())
            if self._seeded_bytes + size > SEED_MAX_BYTES:
                conn.execute("SELECT catalog.fail(%s, %s)", (answer["recipe_hash"], "past the seed limit"))
                raise SeedRefused(f"the seed would take this run past {SEED_MAX_BYTES >> 30} GiB of seeded "
                                  "data; seed the few files a test reads")
            self._seeded_bytes += size
            recipe_hash = answer["recipe_hash"]
            prefix = f"{recipe['kind']}/{recipe['subject']}/{recipe_hash[:8]}"
            client = self.records.client(self.store.name)
            meta = {rc.META_RECIPE_HASH: recipe_hash, rc.META_PRODUCER: self.store.catalog.admin_user,
                    rc.META_TOOLKIT_COMMIT: "ci-seed", rc.META_ENV_FINGERPRINT: "ci-seed"}

            def put(key: str, body, sha: str, length: int) -> dict[str, Any]:
                done = client.put_object(Bucket=bucket, Key=key, Body=body, IfNoneMatch="*",
                                         ChecksumAlgorithm="SHA256", Metadata={**meta, rc.META_SHA256: sha})
                self._made.add((bucket, key, done["VersionId"]))
                return {"store": self.store.name, "bucket": bucket, "key": key, "version_id": done["VersionId"],
                        "sha256": sha, "size": length}

            objects = []
            try:
                for name, source in files.items():
                    if isinstance(source, Path):
                        with open(source, "rb") as handle:
                            objects.append(put(f"{prefix}/{name}", handle, _sha256(source), source.stat().st_size))
                    else:
                        objects.append(put(f"{prefix}/{name}", io.BytesIO(source),
                                           hashlib.sha256(source).hexdigest(), len(source)))
                listed = rc.RecipeFile(recipe_hash=recipe_hash, generation=answer["generation"], recipe=recipe,
                                       objects=[{k: o[k] for k in ("key", "version_id", "sha256", "size")}
                                                for o in objects])
                body = listed.model_dump_json().encode()
                marker = put(f"{prefix}/{rc.RECIPE_FILE}", body, hashlib.sha256(body).hexdigest(), len(body))
                conn.execute("SELECT catalog.commit(%s, %s, %s, %s)",
                             (recipe_hash, Jsonb([*objects, marker]), "ci-seed", "ci-seed"))
                conn.execute("SELECT catalog.verify(%s)", (recipe_hash,))
                if flags:
                    conn.execute("SELECT catalog.stamp_flags(%s, %s, %s, %s)",
                                 (recipe_hash, list(flags), "ci-seed", answer["generation"]))
            except Exception as exc:  # noqa: BLE001 — the claim fails, so the same request may be tried again
                with contextlib.suppress(Exception):
                    conn.execute("SELECT catalog.fail(%s, %s)", (recipe_hash, f"seed not stored: {exc}"[:500]))
                raise SeedRefused(f"the store refused the seed ({type(exc).__name__}: {exc}); send it again, and "
                                  "when it repeats, name the files more plainly") from None
        return [_keep(o) for o in objects], _keep(marker)


@contextlib.contextmanager
def throwaway(mirror, *, data_sets: Mapping[str, DataPin] | None = None,
              writes: Mapping[str, list[str]] | None = None, validation=(),
              cache: Path | None = None, tools: Mapping[str, tuple[str, str]] | None = None) -> Iterator[CIStore]:
    """A started :class:`CIStore` mirroring ``mirror`` (its name, buckets and synthetic buckets),
    stopped and removed on exit. ``data_sets``: the data sets a test may seed (``{name: DataPin}``, the
    launch's pins of the target toolkit; read from ``mirror``, the run's store);
    ``writes``: each manifest key's declared stores, for the bracket; ``validation``: the brief's
    validation records, copied in from the real store before the run (:meth:`CIStore._copy_validation`);
    ``cache``: a folder (outside every jail) keeping the fetched bytes for the gate's later runs;
    ``tools``: every store tool of the tree (``StoreTools.entries``), each call bracketed."""
    store = CIStore(mirror, data_sets=data_sets, writes=writes, validation=validation, cache=cache, tools=tools)
    try:
        yield store.start()
    finally:
        store.stop()


#: The pytest plugin the gate loads into a test run that has a store: it listens on the store's S3
#: port on the jail's own loopback and carries each connection to the relay socket bound in.
PLUGIN_SOURCE = '''\
import os
import socket
import threading


def _pump(source, sink):
    try:
        while True:
            data = source.recv(1 << 16)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    finally:
        try:
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _pair(client, path):
    try:
        up = socket.socket(socket.AF_UNIX)
        up.connect(path)
    except OSError:
        client.close()
        return
    back = threading.Thread(target=_pump, args=(up, client), daemon=True)
    back.start()
    _pump(client, up)
    back.join()
    client.close()
    up.close()


def _serve(listener, path):
    while True:
        try:
            client, _ = listener.accept()
        except OSError:
            return
        threading.Thread(target=_pair, args=(client, path), daemon=True).start()


def pytest_configure(config):
    path = os.environ.get("%(socket)s")
    endpoint = os.environ.get("AWS_ENDPOINT_URL_S3", "")
    if not path or ":" not in endpoint:
        return
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", int(endpoint.rsplit(":", 1)[1])))
    listener.listen(64)
    threading.Thread(target=_serve, args=(listener, path), daemon=True).start()
''' % {"socket": ENV_S3_SOCKET}


__all__ = ["CIStore", "DataPin", "ENV_DATA_SETS", "LIFE_LOCK", "check_ci_leftovers", "leftover_folders", "PARENT_ROOT", "ValidationRefused", "ci_parent", "sweep_leftovers", "ENV_CALLS", "ENV_S3_SOCKET", "ENV_SEED", "ENV_STORE", "ENV_TOOLS", "ENV_VALIDATION",
           "StoreTools",
           "validation_problems", "PLUGIN_NAME", "PLUGIN_SOURCE",
           "PRODUCER", "READER", "READER_PREFIX", "SEED_KIND", "SEED_MAX_BYTES", "SEED_TOOL",
           "SeedRefused", "mirror_of", "pin_data_sets", "store_tools", "throwaway"]
