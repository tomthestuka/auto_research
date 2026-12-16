"""The toolkit contract: what the orchestration knows about a toolkit, read from one place.

Every fact the orchestration relies on about a toolkit (its declared name, where it lives, which
top-level folders are its packages, the package an author mirrors, the branch the runtime commits
onto, how its fast tests are selected) is a field of :class:`ToolkitContract`. The contracts come
from the ``toolkits:`` block of ``orchestration.yaml``, a list of one or more toolkits (CLAUDE.md
§9.5). Code reads these facts through this module only. Each unit runs the toolkits its definition
names (``UnitDefinition.toolkits``, :func:`unit_toolkits`, the first its default); the first
declared toolkit is :func:`toolkit` (the coding pipeline's target travels with its session; a
pipeline function run by hand takes :func:`pipeline_toolkit`).
Toolkits side by side share no name,
root, top-level package or environment definition (refused when the contract is built and at
launch, ``check_toolkit_contract``).

The declared name is the trust boundary's input: a receipt records, when minted, the toolkit whose
tool produced it (``owner``; the registry serves only manifest keys ``<name>.<package>.<tool>``),
and it is a toolkit result, and so evidence, when that toolkit is declared in this run's contract
and the receipt stamps the toolkit commit it ran at (``is_toolkit_receipt``). A resume whose stored
receipts recorded a toolkit the contract no longer declares is refused (``check_resumed_toolkits``).
A name that equals or prefixes a producer the harness mints would widen evidence to what a role
only read (CLAUDE.md §2b), so such a name is refused when the contract is built.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from auto_research.config_paths import load_yaml, orchestration_yaml

if TYPE_CHECKING:
    from auto_research.store.ci import DataPin


#: The toolkit's top-level folder of environment definitions (``envs/<name>/``): never a package.
RESERVED_FOLDER = "envs"


#: A data set's name, as ``data("<name>")`` marks a test with it and ``ci.yaml`` ``data_sets`` declares it.
_DATA_NAME = re.compile(r"[a-z][a-z0-9_]*")


class ToolkitTestClasses(BaseModel):
    """The toolkit's test classes, by the markers its root ``conftest.py`` declares: unmarked (fast),
    ``slow``, ``live`` and ``data("<name>")``. The gate runs a change's own tests of every class but
    ``live``, and the earlier ``fast`` ones; a ``data`` test it skips fails the change."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    fast: str = Field("not slow and not live", min_length=1,
                      description="The tests the gate reruns on every change, for regression (a pytest -m "
                                  "expression).")
    live: str = Field("live", min_length=1,
                      description="The tests that reach the network (a pytest -m expression); the gate's test "
                                  "run has none, so it deselects them.")
    data: str = Field("data", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
                      description="The marker of a test that reads a named data set, data(\"<name>\"): a catalog "
                                  "entry the toolkit's ci.yaml data_sets declares, read by record from the CI "
                                  "store; a set the run does not provide → skipped with the reason.")


class ToolkitContract(BaseModel):
    """One toolkit, as the orchestration pairs with it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(description="The toolkit's declared name: the first segment of every manifest key "
                                  "and of every producer its tools mint.")
    root: Path = Field(description="The toolkit checkout.")
    package_glob: str = Field("*_utils", min_length=1,
                              description="Which top-level folders of the root are tool packages.")
    template_package: str = Field(description="The package an author is shown as the layout to mirror.")
    authoring_branch: str = Field(min_length=1,
                                  description="The branch the runtime commits authored tools onto.")
    default_env: str = Field(description="The environment (a folder under the toolkit's envs/) a unit's own "
                                         "REPL and shell run in, and where a package naming none runs and "
                                         "is tested.")
    test_classes: ToolkitTestClasses = Field(default_factory=ToolkitTestClasses)

    @field_validator("root")
    @classmethod
    def _expand(cls, root: Path) -> Path:
        return root.expanduser()

    @field_validator("default_env")
    @classmethod
    def _env_is_a_definition_name(cls, env: str) -> str:
        from auto_research.sandbox.env_build import _NAME

        if not _NAME.fullmatch(env):
            raise ValueError(f"default_env {env!r} is not an environment name (a folder under envs/)")
        return env

    @field_validator("name")
    @classmethod
    def _name_grounds_only_toolkit_tools(cls, name: str) -> str:
        if not (name.isascii() and name.isidentifier()):
            raise ValueError(f"toolkit name {name!r} is not an ASCII Python identifier")
        reserved = harness_names()
        if name in reserved:
            raise ValueError(f"toolkit name {name!r} is a producer the harness mints (one of "
                             f"{', '.join(sorted(reserved))}); name the toolkit otherwise")
        return name

    @model_validator(mode="after")
    def _template_is_a_package(self) -> "ToolkitContract":
        glob = self.package_glob
        if "/" in glob or "**" in glob or glob == "*" or fnmatch.fnmatchcase(RESERVED_FOLDER, glob):
            raise ValueError(f"package_glob {glob!r} names top-level package folders only: no '/' or "
                             f"'**', not every folder, and not the environment definitions folder "
                             f"{RESERVED_FOLDER!r}")
        if not self.is_package(self.template_package):
            raise ValueError(f"template_package {self.template_package!r} does not match "
                             f"package_glob {self.package_glob!r}")
        return self

    def is_package(self, name: str) -> bool:
        """Whether a top-level folder name is one of this toolkit's packages."""
        return name.isascii() and name.isidentifier() and fnmatch.fnmatchcase(name, self.package_glob)

    def packages(self, root: Path | None = None) -> list[str]:
        """The package folders under ``root`` (default: the toolkit's): top-level folders matching
        ``package_glob``."""
        root = Path(root) if root is not None else self.root
        if not root.is_dir():
            return []
        return sorted(p.name for p in root.glob(self.package_glob) if p.is_dir() and self.is_package(p.name))

    def owns(self, produced_by: str) -> bool:
        """Whether a producer is a tool of this toolkit: it starts ``<name>.`` (the registry serves
        only keys ``<name>.<package>.<tool>``, ``key_problem``)."""
        return produced_by.startswith(f"{self.name}.")

    def key_problem(self, key: str, package: str) -> str | None:
        """Why a manifest key ``package`` declares is not ``<name>.<package>.<tool>``; None if it is."""
        parts = key.split(".")
        if (len(parts) == 3 and parts[0] == self.name and parts[1] == package
                and parts[2].isascii() and parts[2].isidentifier()):
            return None
        return f"{key} (declared by {package}; a key there reads {self.name}.{package}.<tool>)"


def harness_names() -> frozenset[str]:
    """The first segment of every producer the harness mints (``provenance.store.HARNESS_PRODUCERS``):
    the names a toolkit may not take."""
    from auto_research.provenance.store import HARNESS_PRODUCERS

    return frozenset(p.split(".", 1)[0].split(":", 1)[0] for p in HARNESS_PRODUCERS)


def _parse(config: dict, where: str) -> list[ToolkitContract]:
    block = config.get("toolkits")
    if not isinstance(block, list) or not block:
        raise ValueError(f"{where}: `toolkits:` is a list of one or more toolkits "
                         f"(found {type(block).__name__ if not isinstance(block, list) else 'an empty list'})")
    contracts = [ToolkitContract.model_validate(entry) for entry in block]
    problems = _overlaps(contracts)
    if problems:
        raise ValueError(f"{where}: `toolkits:` " + "; ".join(problems))
    return contracts


def _overlaps(contracts: list[ToolkitContract]) -> list[str]:
    """Why the declared toolkits cannot run side by side, read from the configuration alone: a name
    declared twice (a receipt names its toolkit by name), or two roots that are one folder or nest
    (a checkout would hold another's packages, and its commit would stamp the other's tools)."""
    problems = [f"declares the name {name!r} more than once"
                for name in sorted({c.name for c in contracts if [d.name for d in contracts].count(c.name) > 1})]
    roots = [(c.name, c.root.resolve()) for c in contracts]
    for i, (name, root) in enumerate(roots):
        for other, folder in roots[i + 1:]:
            if root == folder:
                problems.append(f"{name} and {other} share the root {root}")
            elif root.is_relative_to(folder) or folder.is_relative_to(root):
                problems.append(f"the roots of {name} ({root}) and {other} ({folder}) nest")
    return problems


#: The contract this process runs on: bound by the first successful load from the configured
#: ``orchestration.yaml`` (the launch preflight, in a run) and kept for the process's life, so the
#: evidence predicate and every reader see one contract. ``reset`` unbinds it.
_BOUND: list[ToolkitContract] | None = None


def toolkits(config: dict | None = None) -> list[ToolkitContract]:
    """The declared toolkits. Without ``config``: the process's bound contract, bound on first use
    from the configured ``orchestration.yaml``. With ``config``: that configuration's block, parsed
    and never bound (a reader of another configuration, e.g. a benchmark's trial). Raises when the
    block is absent or a field is invalid."""
    global _BOUND
    if config is not None:
        return _parse(config, "orchestration config")
    if _BOUND is None:
        path = orchestration_yaml()
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = load_yaml(handle) or {}
        except OSError as exc:
            raise ValueError(f"{path}: cannot read the toolkit contract ({exc})") from exc
        _BOUND = _parse(data, str(path))
    return _BOUND


def toolkit(config: dict | None = None) -> ToolkitContract:
    """The first declared toolkit: what a reader needing one toolkit and no unit takes (a unit's own
    are its definition's, :func:`unit_toolkits`; the coding pipeline's target, its session's)."""
    return toolkits(config)[0]


def unit_toolkits(definition) -> list[ToolkitContract]:
    """The toolkits a unit runs: the ones its definition names (``UnitDefinition.toolkits``), in order;
    the first is its default (its shell, default REPL and agent process start in that toolkit's
    ``default_env``). Each runs in REPLs of its own (``sandbox.persistent.PersistentSandbox``), so each
    process stamps its own toolkit's commit. Raises ``ValueError`` for a name the contract does not
    declare (:func:`toolkit_named`), for an executing unit naming none (its REPL and shell run on its
    default toolkit) and for a name given twice (one REPL per toolkit)."""
    if definition.execution and not definition.toolkits and "submission" not in definition.reach.read:
        # Row C1: a unit whose reach reads a submission (the co-lead) runs that tree's code, as navigation.
        raise ValueError(f"unit {definition.name} runs its tools in its toolkits' processes; name at least "
                         "one toolkit under toolkits (the first is its default)")
    twice = sorted({name for name in definition.toolkits if list(definition.toolkits).count(name) > 1})
    if twice:
        raise ValueError(f"unit {definition.name} names {', '.join(twice)} more than once under toolkits; "
                         "name each toolkit once")
    return [toolkit_named(name) for name in definition.toolkits]


def toolkit_named(name: str, config: dict | None = None) -> ToolkitContract:
    """The declared toolkit called ``name`` (``toolkits`` read as above). Raises ``ValueError`` naming
    the declared toolkits when the contract declares none by that name."""
    contracts = toolkits(config)
    for contract in contracts:
        if contract.name == name:
            return contract
    raise ValueError(f"toolkit {name!r} is not declared in the toolkit contract (declared: "
                     f"{', '.join(c.name for c in contracts)})")


def bind(config: dict) -> list[ToolkitContract]:
    """Bind the process to ``config``'s ``toolkits:`` block (validated) and return it, with each
    toolkit's own CI declaration read from its checkout's ``HEAD`` (:func:`read_ci`, step 6 K3), and no
    data set pinned yet (:func:`bind_data_pins`): the
    launch's binding (``graph.runtime.bind_run_contract``), and a caller that holds the configuration
    as data, e.g. a test that stands a configuration in for the file. A first read without a bind
    (:func:`toolkits`) binds the contract and no CI declaration."""
    global _BOUND, _CI, _PINS, _MISSING
    _BOUND = _parse(config, "orchestration config")
    _CI = {contract.name: read_ci(contract) for contract in _BOUND}
    _PINS, _MISSING = None, {}
    return _BOUND


def reset() -> None:
    """Unbind the process's contract and its CI declarations; the next read binds the configured
    contract again. For a process whose configuration changed (a test pointing
    ``AUTO_RESEARCH_CONFIG_DIR`` elsewhere). Its data set pins go with it."""
    global _BOUND, _CI, _PINS, _MISSING
    _BOUND = None
    _CI = None
    _PINS, _MISSING = None, {}


# ----------------------------------------------------------------------------
# The toolkit's own CI jobs (step 6 K3, CLAUDE.md §9.5)
# ----------------------------------------------------------------------------

#: The toolkit's CI declaration, at its root: the jobs the CI pipeline runs after its own required
#: ones (``schemas.merge.GATE_JOBS``), each reported as ``toolkit.<name>``, and the data sets its
#: ``data("<name>")`` tests read, each one catalog entry of the run's store (``data_sets``). Outside
#: the coder's change scope (only package files and environment definitions are), read once at the
#: launch from the launch commit and bound for the run (:func:`bind`).
CI_FILE = "ci.yaml"

#: The prefix of a declared job's name on the CI pipeline's report.
CI_JOB_PREFIX = "toolkit."


class CiJob(BaseModel):
    """One job the toolkit declares in its ``ci.yaml``: pytest over ``tests`` (paths relative to the
    root, outside every package and ``envs/``: preflight ``toolkit_ci``), selecting ``marks`` (a
    pytest ``-m`` expression; default the contract's fast class), in the environment ``env`` (a folder
    under ``envs/``; default the contract's ``default_env``). :func:`read_ci` fills both defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$",
                      description="The job's name; the CI pipeline reports it as toolkit.<name>.")
    tests: tuple[str, ...] = Field(min_length=1, description="The test paths pytest runs, relative to the root.")
    marks: str | None = Field(None, min_length=1, description="A pytest -m expression selecting the tests.")
    env: str | None = Field(None, description="The environment (a folder under envs/) the tests run in.")

    @field_validator("tests")
    @classmethod
    def _relative_paths(cls, paths: tuple[str, ...]) -> tuple[str, ...]:
        out = []
        for path in paths:
            norm = str(path).strip().rstrip("/")
            while norm.startswith("./"):
                norm = norm[2:]
            parts = norm.split("/")
            if not norm or norm.startswith("/") or "\\" in norm or any(p in ("", ".", "..") for p in parts):
                raise ValueError(f"test path {path!r} is a path below the toolkit root, written with '/' "
                                 "(no '..', not absolute, not the root itself)")
            out.append(norm)
        return tuple(out)

    @property
    def report_name(self) -> str:
        """The job's name on the CI pipeline's report."""
        return CI_JOB_PREFIX + self.name


class DataSet(BaseModel):
    """One data set the toolkit's ``data("<name>")`` tests read, declared in its ``ci.yaml``
    ``data_sets`` by catalog entry (user ruling 2026-12-08: the store's catalog, never a host folder):
    the product the run's store holds as "current" for (``bucket``, ``kind``, ``subject``), pinned at
    the launch (:func:`bind_data_pins`). Each a plain name written as a string: an ObsID left unquoted
    in YAML reads as a number and is refused, never converted."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bucket: str = Field(description="The store bucket holding the product.")
    kind: str = Field(description="The product's kind, as its recipe names it.")
    subject: str = Field(description="The product's subject, as its recipe names it.")

    @field_validator("bucket", "kind", "subject")
    @classmethod
    def _plain(cls, value: str) -> str:
        if not value or value != value.strip() or "/" in value or value in (".", ".."):
            raise ValueError(f"{value!r} is not a plain name (non-empty, no '/', no surrounding spaces, "
                             "not '.' or '..'); quote it as a string")
        return value


class ToolkitCi(BaseModel):
    """A toolkit's CI declaration as the launch read it: its ``jobs`` (defaults filled), its
    ``data_sets`` by name, the SHA-256 of the file's bytes at the launch commit (``None``: the commit
    holds no ``ci.yaml``), or the ``problem`` that kept it from reading (preflight ``toolkit_ci``
    refuses it)."""

    model_config = ConfigDict(frozen=True)

    jobs: tuple[CiJob, ...] = ()
    data_sets: dict[str, DataSet] = Field(default_factory=dict)
    sha256: str | None = None
    problem: str | None = None


#: The CI declarations a launch bound (:func:`bind`), by toolkit name; ``None`` outside a launch.
_CI: dict[str, ToolkitCi] | None = None


def read_ci(contract: ToolkitContract) -> ToolkitCi:
    """``contract``'s CI declaration as its checkout's ``HEAD`` commit holds it (never the working
    tree, which a coding session may be editing): the root's ``ci.yaml``, a mapping whose ``jobs`` is a
    list of :class:`CiJob`, names unique, and whose optional ``data_sets`` maps a data set name
    (``[a-z][a-z0-9_]*``) to its :class:`DataSet`; no other key. Never raises: a commit that does not
    read, a file that does not parse or a job or data set that does not validate is the result's
    ``problem``."""
    import hashlib
    import subprocess

    def git(*args: str) -> bytes:
        return subprocess.run(["git", "-C", str(contract.root), *args], capture_output=True, check=True).stdout

    try:
        if not git("ls-tree", "HEAD", "--", CI_FILE).strip():
            return ToolkitCi()
        data = git("show", f"HEAD:{CI_FILE}")
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = (getattr(exc, "stderr", b"") or b"").decode("utf-8", "replace").strip() or str(exc)
        return ToolkitCi(problem=f"toolkit {contract.name}: its {CI_FILE} could not be read from the HEAD "
                                 f"commit of {contract.root} ({detail[:300]})")
    sha = hashlib.sha256(data).hexdigest()
    where = f"toolkit {contract.name}: {contract.root / CI_FILE}"
    try:
        block = load_yaml(data.decode("utf-8"))
        if not isinstance(block, dict) or not isinstance(block.get("jobs"), list):
            raise ValueError("the file holds one key, `jobs:`, a list of jobs {name, tests, marks, env}, beside "
                             "an optional `data_sets:`")
        unknown = sorted(str(key) for key in block if key not in ("jobs", "data_sets"))
        if unknown:
            raise ValueError(f"the file holds `jobs:` and `data_sets:` only; remove {', '.join(unknown)}")
        jobs = [CiJob.model_validate(entry) for entry in block["jobs"]]
        sets = block.get("data_sets") or {}
        if not isinstance(sets, dict):
            raise ValueError("`data_sets:` is a mapping of data set name to its catalog entry {bucket, kind, subject}")
        data_sets = {}
        for name, entry in sets.items():
            if not (isinstance(name, str) and _DATA_NAME.fullmatch(name)):
                raise ValueError(f"data_sets: {name!r} is not a data set name (lowercase letters, digits and '_', "
                                 "starting with a letter)")
            try:
                data_sets[name] = DataSet.model_validate(entry)
            except ValueError as exc:
                raise ValueError(f"data_sets.{name}: {exc}") from exc
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:  # pydantic's ValidationError is a ValueError
        return ToolkitCi(sha256=sha, problem=f"{where}: {exc}")
    names = [job.name for job in jobs]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        return ToolkitCi(sha256=sha, problem=f"{where}: the job name(s) {', '.join(twice)} appear more than once")
    filled = tuple(job.model_copy(update={"marks": job.marks or contract.test_classes.fast,
                                          "env": job.env or contract.default_env}) for job in jobs)
    return ToolkitCi(jobs=filled, data_sets=data_sets, sha256=sha)


def declared_ci(contract: ToolkitContract) -> ToolkitCi:
    """The CI declaration the launch bound for ``contract`` (:func:`bind`): what the CI pipeline runs
    after its own jobs. A gate or CI test run outside a launch (by hand: a test, a benchmark) has none
    bound and runs the required jobs only. Raises ``ValueError`` for a bound declaration that did not
    read (the launch's ``toolkit_ci`` item refuses it first), and inside a launch for a toolkit it did
    not bind (another name or root): a gate never runs without its toolkit's declaration."""
    if _CI is None:
        return ToolkitCi()
    bound = {c.name: c for c in (_BOUND or [])}
    if (contract.name not in _CI or contract.name not in bound
            or bound[contract.name].root.resolve() != contract.root.resolve()):
        raise ValueError(f"toolkit {contract.name} ({contract.root}) is not one the launch bound ("
                         + (", ".join(f"{c.name} at {c.root}" for c in bound.values()) or "none")
                         + "); its CI declaration is unknown")
    ci = _CI[contract.name]
    if ci.problem:
        raise ValueError(ci.problem)
    return ci


def bound_ci() -> dict[str, ToolkitCi] | None:
    """Every toolkit's CI declaration the launch bound, by name; ``None`` outside a launch."""
    return dict(_CI) if _CI is not None else None


def ci_record(declarations: dict[str, ToolkitCi] | None) -> dict[str, dict] | None:
    """What ``run.start`` records of the toolkits' CI declarations, and what a resume compares
    (:func:`ci_resume_problem`): per toolkit, the file's SHA-256 at the launch commit (``None``: no
    file) and its job names."""
    if declarations is None:
        return None
    return {name: {"sha256": ci.sha256, "jobs": [job.name for job in ci.jobs]}
            for name, ci in sorted(declarations.items())}


def ci_resume_problem(recorded: dict | None, contracts: list[ToolkitContract]) -> str | None:
    """Why a resume cannot run on ``contracts``' CI declarations, or ``None``: the run's launch
    recorded none (it predates the toolkits' declared CI), or a toolkit's ``ci.yaml`` at its HEAD now
    differs from the one the launch recorded (by SHA-256), or the declared toolkits differ from the
    recorded ones. A resume runs on what its launch recorded."""
    if not isinstance(recorded, dict):
        return ("the run recorded no toolkit CI declaration (it was launched before a toolkit declared its "
                "own CI jobs); start it again as a new run")
    now = ci_record({c.name: read_ci(c) for c in contracts}) or {}
    changed = sorted(name for name in set(recorded) | set(now)
                     if (name in recorded) != (name in now)
                     or (recorded.get(name) or {}).get("sha256") != (now.get(name) or {}).get("sha256"))
    if not changed:
        return None
    return (f"the {CI_FILE} of toolkit(s) {', '.join(changed)} differs from the one the run was launched with; "
            "a resume runs on the CI its launch recorded: restore that file, or start a new run")


# ----------------------------------------------------------------------------
# The toolkit's data sets, pinned at the launch (module data_sets)
# ----------------------------------------------------------------------------

#: The data sets the launch pinned (:func:`bind_data_pins`), by toolkit name, then data set name, each a
#: ``store.ci.DataPin``; ``None`` outside a launch.
_PINS: "dict[str, dict[str, DataPin]] | None" = None
#: The declared data sets the launch found no current product for, by toolkit name (preflight
#: ``toolkit_data_sets`` refuses each).
_MISSING: dict[str, list[str]] = {}


def bind_data_pins(pins: "dict[str, dict[str, DataPin]]", missing: dict[str, list[str]] | None = None) -> None:
    """Bind the run's data set pins, by toolkit then name (``graph.runtime.bind_run_data_sets``: a fresh
    launch's :func:`resolve_data_pins`, a resume's recorded ones), and the declared sets the store held
    no current product for (``missing``)."""
    global _PINS, _MISSING
    _PINS = {toolkit_name: dict(sets) for toolkit_name, sets in pins.items()}
    _MISSING = {toolkit_name: sorted(names) for toolkit_name, names in (missing or {}).items() if names}


def release_data_pins() -> None:
    """Unbind the data set pins and the missing sets (the last run holding the contract ended,
    ``graph.runtime.release_run_contract``): :func:`declared_data_sets` is empty again."""
    global _PINS, _MISSING
    _PINS, _MISSING = None, {}


def bound_data_pins() -> "dict[str, dict[str, DataPin]] | None":
    """Every toolkit's data set pins the launch bound; ``None`` outside a launch."""
    return {name: dict(sets) for name, sets in _PINS.items()} if _PINS is not None else None


def declared_data_sets(contract: ToolkitContract) -> "dict[str, DataPin]":
    """The data sets the launch pinned for ``contract``, by name: what the CI pipeline's test runs may
    seed. Empty outside a launch (a gate run by hand: a test, a benchmark), as it has no declared CI."""
    return dict((_PINS or {}).get(contract.name) or {})


def resolve_data_pins(config: dict | None = None) -> "tuple[dict[str, dict[str, DataPin]], dict[str, list[str]]]":
    """``(pins, missing)``: each declared toolkit's ``ci.yaml`` data sets (the bound declaration, else
    read from its HEAD; one that does not read is ``toolkit_ci``'s) pinned to the current products of
    the store a CI test run mirrors (``store.ci.mirror_of(config)``, ``config`` default the configured
    ``orchestration.yaml``; ``store.ci.pin_data_sets``, one catalog read per toolkit declaring any). With
    no store configured every declared set is missing. A store that does not answer raises its client's
    error (``store.records.StoreUnreachable``)."""
    from auto_research.store.ci import mirror_of, pin_data_sets

    if config is None:
        with orchestration_yaml().open("r", encoding="utf-8") as handle:
            config = load_yaml(handle) or {}
    store = mirror_of(config)
    pins: dict = {}
    missing: dict[str, list[str]] = {}
    for contract in toolkits():
        ci = (_CI or {}).get(contract.name) or read_ci(contract)
        declared = {} if ci.problem else ci.data_sets
        if not declared:
            pins[contract.name] = {}
        elif store is None:
            pins[contract.name], missing[contract.name] = {}, sorted(declared)
        else:
            pins[contract.name], missing[contract.name] = pin_data_sets(store, declared)
    return pins, missing


def data_sets_record(declarations: "dict[str, ToolkitCi] | None") -> dict[str, dict] | None:
    """What ``run.start`` records of the toolkits' CI: :func:`ci_record` and, per toolkit, its bound
    data set pins (``data_sets``: ``{name: DataPin}`` as data), which a resume binds again
    (:func:`recorded_data_pins`). Kept apart from :func:`ci_record`, which a resume compares."""
    record = ci_record(declarations)
    if record is None:
        return None
    pins = _PINS or {}
    return {name: {**entry, "data_sets": {set_name: pin.model_dump(mode="json")
                                          for set_name, pin in sorted((pins.get(name) or {}).items())}}
            for name, entry in record.items()}


def recorded_data_pins(recorded: dict | None) -> "dict[str, dict[str, DataPin]]":
    """The data set pins a launch recorded on ``run.start`` (``toolkit_ci``, :func:`data_sets_record`), by
    toolkit; a toolkit recorded without any (a run launched before data sets) has none."""
    from auto_research.store.ci import DataPin

    return {name: {set_name: DataPin.model_validate(pin)
                   for set_name, pin in ((entry or {}).get("data_sets") or {}).items()}
            for name, entry in (recorded or {}).items()}


def _top_level_test_folders(contract: ToolkitContract) -> list[str]:
    """The test folders of ``contract``'s checkout outside every package: a ``tests/`` at the root and
    in each other top-level folder (a support package such as the store helper), hidden and private
    folders left out."""
    root = contract.root
    folders = ["tests"] if (root / "tests").is_dir() and not (root / "tests").is_symlink() else []
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if (d.is_dir() and not d.is_symlink() and not d.name.startswith((".", "_"))
                and not contract.is_package(d.name) and (d / "tests").is_dir() and not (d / "tests").is_symlink()):
            folders.append(f"{d.name}/tests")
    return folders


def check_toolkit_ci() -> None:
    """Launch-time preflight ``toolkit_ci`` (no LLM, step 6 K3): each declared toolkit's CI declaration
    (the one the launch bound, else read from its HEAD) reads, and holds no job a coder could weaken
    or that could never run: a test path inside a package or ``envs/`` (the coder's change scope), a
    name equal to one of the CI pipeline's own jobs, an environment the toolkit does not define, a
    test path the checkout lacks; and no test folder outside the packages (a ``tests/`` at the root or
    in a top-level folder) is left to no job, so a toolkit cannot lose a root-level check by leaving
    it out of its ``ci.yaml``."""
    from auto_research.schemas.merge import GATE_JOBS

    problems: list[str] = []
    for contract in toolkits():
        ci = (_CI or {}).get(contract.name) or read_ci(contract)
        if ci.problem:
            problems.append(ci.problem)
            continue
        where = f"toolkit {contract.name} ({contract.root / CI_FILE})"
        envs = environment_names(contract)
        for job in ci.jobs:
            if job.name in GATE_JOBS:
                problems.append(f"{where}: job {job.name!r} takes the name of one of the CI pipeline's own jobs "
                                f"({', '.join(GATE_JOBS)}); name it otherwise")
            try:
                # The expression pytest compiles for `-m` (the toolkit's own pytest reads the same grammar).
                from _pytest.mark.expression import Expression

                Expression.compile(job.marks or "")
            except Exception as exc:  # noqa: BLE001 — pytest's ParseError, or an empty expression
                problems.append(f"{where}: job {job.name!r} selects its tests by marks {job.marks!r}, which is "
                                f"not a pytest -m expression ({exc}); write one, such as \"not slow and not live\"")
            if job.env not in envs:
                problems.append(f"{where}: job {job.name!r} runs in env {job.env!r}; name one the toolkit defines "
                                f"(envs/: {', '.join(envs) or 'none'})")
            for path in job.tests:
                top = path.split("/", 1)[0]
                if contract.is_package(top) or top == RESERVED_FOLDER:
                    problems.append(f"{where}: job {job.name!r} runs {path}, inside "
                                    f"{'envs/' if top == RESERVED_FOLDER else 'the package ' + top}, which a coding "
                                    "session may edit; a declared job runs checks outside the packages and envs/ "
                                    "(each package's own tests run in the regression job)")
                elif not (contract.root / path).exists():
                    problems.append(f"{where}: job {job.name!r} runs {path}; name a path {contract.root} holds")
        covered = [p for job in ci.jobs for p in job.tests]
        for folder in _top_level_test_folders(contract):
            if not any(folder == p or folder.startswith(p + "/") for p in covered):
                problems.append(f"toolkit {contract.name}: {contract.root / folder} holds tests outside every "
                                f"package that no job of its {CI_FILE} runs; declare a job naming {folder}/")
    if problems:
        raise RuntimeError("; ".join(problems))


def is_toolkit_producer(produced_by: str) -> bool:
    """Whether a producer is a tool of a declared toolkit."""
    return owner(produced_by) is not None


def owner(produced_by: str) -> str | None:
    """The name of the declared toolkit whose tool ``produced_by`` is, or None: the name a receipt
    records at mint time (``Receipt.toolkit``)."""
    return next((contract.name for contract in toolkits() if contract.owns(produced_by)), None)


def is_toolkit_receipt(receipt) -> bool:
    """Whether a receipt is a toolkit result that grounds (``provenance.store.is_evidence``,
    CLAUDE.md §9.3.3): produced by a toolkit declared in this run's contract, at a recorded commit.
    The toolkit is the one the receipt recorded when it was minted (``Receipt.toolkit``); a receipt
    minted before the field existed is read by its producer's first segment."""
    if not receipt.toolkit_commit:
        return False
    if receipt.toolkit is None:
        return is_toolkit_producer(receipt.produced_by)
    return (receipt.produced_by.startswith(f"{receipt.toolkit}.")
            and any(contract.name == receipt.toolkit for contract in toolkits()))


def check_resumed_toolkits(receipts) -> None:
    """A resume's check, before its preflight: every toolkit the run's stored receipts recorded is
    declared in the contract the resume runs on. A renamed toolkit would change which stored receipts
    ground, so such a resume is refused, naming the recorded and the declared names. A contract that
    does not read is left to the preflight's ``toolkit_contract`` refusal, which records it."""
    try:
        declared = sorted(contract.name for contract in toolkits())
    except ValueError:
        return
    recorded = sorted({r.toolkit for r in receipts if r.toolkit is not None} - set(declared))
    if recorded:
        raise RuntimeError(
            f"this run's receipts were minted by toolkit(s) {', '.join(recorded)}, and the configuration "
            f"declares {', '.join(declared)}; resume it on the configuration it ran on, or start a new run")


def check_toolkit_grants() -> None:
    """Launch-time preflight (no LLM): every declared toolkit, each a unit definition names and each
    a seat's edit may name, is a toolkit. Its root is a git checkout (a ``.git`` there) whose HEAD
    commit reads (``provenance.capture.toolkit_commit``, the commit every receipt of its tools
    stamps), with at least one package holding a non-empty ``TOOL_MANIFEST`` dict literal (read as
    data); a refusal names the units that name it. A unit may name several, an executing one at least
    one (:func:`unit_toolkits`). The authoring branch and a clean tree are
    ``check_toolkit_branch_clean``'s (preflight ``toolkit_branch_clean``), which runs on a checkout."""
    from auto_research.provenance.capture import toolkit_commit
    from auto_research.sandbox.registry import manifest_literal
    from auto_research.units.definitions import launch_definitions

    named: dict[str, list[str]] = {}
    problems: list[str] = []
    # Each template and each starting seat of the launch (its edits applied); a name outside the
    # contract fails the load.
    for label, definition in launch_definitions().items():
        try:
            unit_toolkits(definition)
        except ValueError as exc:
            problems.append(str(exc) if label == definition.name else f"{label}: {exc}")
        for name in definition.toolkits:
            named.setdefault(name, []).append(label)
    for contract in toolkits():
        units = named.get(contract.name)
        where = (f"unit {', '.join(units)}: " if units else "") + f"toolkit {contract.name} ({contract.root})"
        if not (contract.root / ".git").exists():
            problems.append(f"{where} is not a git checkout; point toolkits[].root at the toolkit's "
                            "repository")
            continue
        if toolkit_commit(contract.root) is None:
            problems.append(f"{where}: its HEAD commit does not read (git rev-parse HEAD); commit "
                            "the toolkit so its receipts stamp a commit")
        tools = 0
        for package in contract.packages():
            manifest = contract.root / package / "skills" / "__init__.py"
            try:
                literal = manifest_literal(manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                literal = None
            tools += len(literal or {})
        if not tools:
            problems.append(f"{where}: no package matching {contract.package_glob!r} holds a "
                            "TOOL_MANIFEST with a tool (<package>/skills/__init__.py)")
    if problems:
        raise RuntimeError("; ".join(problems))


def check_toolkit_stores() -> None:
    """Launch-time preflight (no LLM, ``toolkit_stores``): a store a unit holds keys to
    (``reach.stores``) is one of the stores each toolkit that unit names says it is used on. The
    toolkit lists them in its own config, read as data (``storelib/tool_config.yaml`` ``stores:``,
    user ruling 2026-11-28); its helper refuses every record of another store, so a run on one
    launches cleanly and then fails every store call. A toolkit that lists no stores and has no
    store tool (a ``writes``/``reads`` key or a ``record`` argument in its manifests) passes. A unit naming
    no toolkit (the lead, which reads the catalog) is not checked; an unreadable file counts as naming no stores."""
    import yaml

    from auto_research.sandbox.registry import manifest_literal
    from auto_research.units.definitions import launch_definitions

    problems: list[str] = []
    for label, definition in launch_definitions().items():  # each template and each starting seat
        run_stores = [name for name, _role in definition.reach.stores]
        for toolkit_name in definition.toolkits:
            if not run_stores:
                continue
            contract = toolkit_named(toolkit_name)
            declared = None
            try:
                data = load_yaml((contract.root / "storelib" / "tool_config.yaml").read_text(encoding="utf-8"))
                declared = data.get("stores") if isinstance(data, dict) else None
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                pass
            declared = [str(n) for n in declared] if isinstance(declared, list) else []
            if declared:
                missing = [n for n in run_stores if n not in declared]
            else:
                missing = run_stores if _has_store_tools(contract, manifest_literal) else []
            for store in missing:
                problems.append(
                    f"unit {label} holds keys to the store {store!r}, but toolkit {toolkit_name} "
                    f"({contract.root}) names stores {declared or 'none (file missing, unreadable or empty)'} (storelib/tool_config.yaml `stores:`); add "
                    f"{store!r} to that list, or point the unit's reach.stores at one of them")
    if problems:
        raise RuntimeError("; ".join(problems))


def _has_store_tools(contract: ToolkitContract, manifest_literal) -> bool:
    """Whether any manifest tool of ``contract`` reads or writes a store (read as data)."""
    for package in contract.packages():
        try:
            literal = manifest_literal((contract.root / package / "skills" / "__init__.py").read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        for tool in (literal or {}).values():
            if not isinstance(tool, dict):
                continue
            arguments = tool.get("arguments")
            if tool.get("writes") or tool.get("reads") or any(
                    isinstance(a, dict) and a.get("kind") == "record" for a in (arguments if isinstance(arguments, list) else [])):
                return True
    return False


class ToolkitUnreadable(RuntimeError):
    """The toolkit's authoring branch does not read (git failed): a fault of the infrastructure, never
    the brief's (row RC0 review: "not committed" is said only of a tool the branch truly lacks)."""


#: The tools each toolkit's authoring branch holds, by ``(root, tip commit)``: read once per commit.
_COMMITTED: dict[tuple[str, str], frozenset[str]] = {}


def committed_tools(contract: ToolkitContract) -> frozenset[str]:
    """The tools ``contract``'s authoring branch holds at its tip, by every name a brief may give one:
    its manifest key (``<toolkit>.<package>.<tool>``), ``<package>.<tool>`` and ``<tool>``. Read from
    git as data (each package's ``TOOL_MANIFEST`` literal), so what a running coding session left in
    the checkout is not counted; read once per tip commit. Raises :class:`ToolkitUnreadable` when git
    cannot read the branch."""
    import subprocess

    from auto_research.sandbox.registry import manifest_literal

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(contract.root), *args], capture_output=True, text=True,
                              check=True).stdout

    try:
        tip = git("rev-parse", "--verify", f"{contract.authoring_branch}^{{commit}}").strip()
        key = (str(contract.root), tip)
        if key not in _COMMITTED:
            names: set[str] = set()
            for path in git("ls-tree", "-r", "--name-only", tip).splitlines():
                parts = path.split("/")
                if len(parts) == 3 and parts[1:] == ["skills", "__init__.py"] and contract.is_package(parts[0]):
                    for name in manifest_literal(git("show", f"{tip}:{path}")) or {}:
                        names.update({name, name.split(".", 1)[-1], name.rsplit(".", 1)[-1]})
            _COMMITTED[key] = frozenset(names)
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise ToolkitUnreadable(f"toolkit {contract.name}: its authoring branch {contract.authoring_branch!r} "
                                f"does not read at {contract.root} ({str(detail).strip()[:300]})") from exc
    return _COMMITTED[key]


def check_toolkits_clean() -> None:
    """Launch-time preflight ``toolkit_branch_clean`` (no LLM): every declared toolkit is on its
    authoring branch with a clean tree (``merge_flow.check_toolkit_branch_clean``, one toolkit), since
    a receipt stamps its toolkit's commit and an uncommitted change would run under it."""
    from auto_research.sandbox.merge_flow import check_toolkit_branch_clean

    for contract in toolkits():
        check_toolkit_branch_clean(contract.root, contract.authoring_branch)


def check_toolkits_git_identity() -> None:
    """Launch-time preflight ``toolkit_git_identity`` (no LLM): every declared toolkit has a git
    commit identity (``merge_flow.check_toolkit_git_identity``, one toolkit), since a seat's grant
    may name any of them as the coding pipeline's target."""
    from auto_research.sandbox.merge_flow import check_toolkit_git_identity

    for contract in toolkits():
        check_toolkit_git_identity(contract.root)


def data_needs(contract: "ToolkitContract | None" = None, root: Path | None = None, *,
               paths: "list[str] | None" = None, marks: str | None = None) -> tuple[dict[str, list[str]], list[str]]:
    """``({data set name: [files naming it]}, problems)``: every ``data("<name>")`` mark in the
    toolkit's package sources and in the test paths of the jobs its ``ci.yaml`` declares (the
    declaration the launch bound, else read from its HEAD; module data_sets, main's ruling M2), read
    statically (no test is collected or imported). A mark is
    ``pytest.mark.<data>(...)``, ``mark.<data>(...)`` with ``mark`` imported from pytest (under any
    name), or a name bound to either (``needs = pytest.mark.<data>``); ``<data>`` is the contract's
    ``test_classes.data``. A mark whose name is not one positional string literal is a problem,
    ``file:line``. A source that does not parse is skipped: the gate judges it. ``root``: the tree to
    read (default the contract's root), e.g. the worktree a CI test run judges.

    ``paths`` (files or folders relative to ``root``): read only those, the files one CI test run executes
    (the re-review's H1: a run prefetches only the sets its own files name), and with ``marks`` (that
    run's ``-m`` expression) only the marks on a test it selects (:func:`_selected_marks`: a slow data test
    is not the fast regression run's); a mark it cannot place on a test is kept."""
    import ast

    contract = contract or toolkit()
    root = Path(root) if root is not None else contract.root
    marker = contract.test_classes.data
    needs: dict[str, list[str]] = {}
    problems: list[str] = []
    if paths is None:
        sources = [p for package in contract.packages(root) for p in sorted((root / package).rglob("*.py"))]
        sources += _job_sources(contract, root)
    else:
        sources = [f for rel in paths for f in _py_files(root / rel)]
    for path in dict.fromkeys(sources):
        if path.is_file():
            try:
                tree = ast.parse(path.read_bytes())
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            rel = str(path.relative_to(root))
            # Names bound to pytest's `mark`, then names bound to the data mark itself.
            mark_names = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                          and n.module == "pytest" for a in n.names if a.name == "mark"}

            def is_mark(node) -> bool:
                return ((isinstance(node, ast.Attribute) and node.attr == "mark")
                        or (isinstance(node, ast.Name) and node.id in mark_names))

            def is_data(node) -> bool:
                return isinstance(node, ast.Attribute) and node.attr == marker and is_mark(node.value)

            aliases = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and is_data(n.value)
                       for t in n.targets if isinstance(t, ast.Name)}
            dropped = (_unselected_marks(tree, marks, is_mark, aliases, marker) if marks is not None
                       else set())
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and (is_data(node.func) or (
                        isinstance(node.func, ast.Name) and node.func.id in aliases))):
                    continue
                if id(node) in dropped:  # it marks only tests this run does not select
                    continue
                first = node.args[0] if len(node.args) == 1 and not node.keywords else None
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    problems.append(f"{rel}:{node.lineno}: {marker}(...) takes the data set's name as one "
                                    f"string literal, {marker}(\"<name>\")")
                    continue
                if rel not in needs.setdefault(first.value, []):
                    needs[first.value].append(rel)
    return needs, problems


def _py_files(where: Path) -> list[Path]:
    """The Python files at ``where``: a folder's, sorted, or the file itself."""
    return sorted(where.rglob("*.py")) if where.is_dir() else [where] if where.suffix == ".py" else []


def _unselected_marks(tree, marks: str, is_mark, aliases: set[str], marker: str) -> set[int]:
    """The ``id`` of each mark call in ``tree`` that applies only to tests the ``-m`` expression ``marks``
    deselects: a test (a ``test*`` function at module level or in a ``Test*`` class) carries its own
    decorators' marks, its classes' (decorators and ``pytestmark``) and the module's ``pytestmark``, by
    name (``pytest.mark.<name>``, called or not; a name bound to the data mark is ``<marker>``). A mark
    call on no such test (a ``pytest.param``'s, a fixture's) is never dropped; an expression that does not
    compile drops nothing."""
    import ast

    from _pytest.mark.expression import Expression

    try:
        selection = Expression.compile(marks)
    except Exception:  # noqa: BLE001 — pytest's ParseError: read every mark, as without a selection
        return set()

    def names(expr) -> set[str]:
        if isinstance(expr, (ast.List, ast.Tuple)):
            return set().union(*(names(e) for e in expr.elts)) if expr.elts else set()
        if isinstance(expr, ast.Call):
            return names(expr.func)
        if isinstance(expr, ast.Attribute) and is_mark(expr.value):
            return {expr.attr}
        return {marker} if isinstance(expr, ast.Name) and expr.id in aliases else set()

    def pytestmark(body) -> list:
        return [n.value for n in body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)]

    applied: dict[int, bool] = {}  # mark call id -> whether a selected test carries it

    def visit(body, inherited: list) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
                visit(node.body, [*inherited, *node.decorator_list, *pytestmark(node.body)])
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                exprs = [*inherited, *node.decorator_list]
                carried = set().union(*(names(e) for e in exprs)) if exprs else set()
                kept = bool(selection.evaluate(lambda name, /, **kwargs: name in carried))
                for expr in exprs:
                    for call in (n for n in ast.walk(expr) if isinstance(n, ast.Call)):
                        applied[id(call)] = applied.get(id(call), False) or kept

    visit(tree.body, pytestmark(tree.body))
    return {call for call, kept in applied.items() if not kept}


def _job_sources(contract: ToolkitContract, root: Path) -> list[Path]:
    """The Python files under the test paths of the jobs ``contract``'s ``ci.yaml`` declares (the
    declaration the launch bound, else read from its HEAD; none when it does not read), in ``root``."""
    ci = (_CI or {}).get(contract.name) or read_ci(contract)
    sources: list[Path] = []
    for test_path in (job_path for job in (() if ci.problem else ci.jobs) for job_path in job.tests):
        sources += _py_files(root / test_path)
    return sources


#: The toolkit conftest's fixtures that give a test the throwaway store (``seed`` takes ``store``).
STORE_FIXTURES = ("store", "seed")


def store_needs(contract: "ToolkitContract | None" = None, root: Path | None = None) -> list[str]:
    """The files, relative to ``root`` (default the contract's root), under the test paths of the jobs the
    toolkit's ``ci.yaml`` declares whose tests take the throwaway store: a function with a parameter named
    one of :data:`STORE_FIXTURES`, or a ``usefixtures(...)`` naming one, read statically as
    :func:`data_needs` reads its marks (no test collected or imported; a source that does not parse is
    skipped). The CI pipeline gives such a job's runs a throwaway store, as it gives one to a package
    declaring a store tool (main's ruling 2026-12-15, closing R8-8)."""
    import ast

    contract = contract or toolkit()
    root = Path(root) if root is not None else contract.root
    out: list[str] = []
    for path in dict.fromkeys(_job_sources(contract, root)):
        try:
            tree = ast.parse(path.read_bytes()) if path.is_file() else None
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            tree = None
        if tree is None:
            continue
        for node in ast.walk(tree):
            takes = (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and any(a.arg in STORE_FIXTURES for a in (*node.args.posonlyargs, *node.args.args,
                                                                *node.args.kwonlyargs)))
            uses = (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "usefixtures"
                    and any(isinstance(a, ast.Constant) and a.value in STORE_FIXTURES for a in node.args))
            if takes or uses:
                out.append(str(path.relative_to(root)))
                break
    return out


def check_toolkit_data_sets() -> None:
    """Launch-time preflight ``toolkit_data_sets`` (no LLM, no test collected): every data set a
    toolkit's tests name (``data_needs``) is one its own ``ci.yaml`` ``data_sets`` declares, and every
    declared data set is pinned to a current product of the run's store (the launch's pins,
    :func:`bind_data_pins`; outside a launch, :func:`resolve_data_pins` read now), so the CI pipeline's
    test runs can seed each one. A refused set is named with its catalog entry and how to store it. A
    toolkit whose ``ci.yaml`` does not read is ``toolkit_ci``'s."""
    if _PINS is None:
        _, missing = resolve_data_pins()
    else:
        missing = _MISSING
    problems: list[str] = []
    for contract in toolkits():
        ci = (_CI or {}).get(contract.name) or read_ci(contract)
        if ci.problem:
            continue
        needs, unreadable = data_needs(contract)
        problems += unreadable
        problems += [f"{', '.join(files)} name{'s' if len(files) == 1 else ''} data set {name!r}, which the "
                     f"{CI_FILE} of toolkit {contract.name} does not declare: add `{name}: {{bucket: <bucket>, "
                     f"kind: <kind>, subject: <subject>}}` under data_sets in {contract.root / CI_FILE}"
                     for name, files in sorted(needs.items()) if name not in ci.data_sets]
        for name in missing.get(contract.name) or []:
            entry = ci.data_sets[name]
            problems.append(
                f"data set {name!r} of toolkit {contract.name} ({CI_FILE} data_sets: bucket {entry.bucket}, kind "
                f"{entry.kind}, subject {entry.subject}) has no current product in the run's store; store it "
                f"with the toolkit's own tools (`python -m auto_research.store produce`), or as files "
                f"(`python -m auto_research.store ingest`, then `move-current` to that product)")
    if problems:
        raise RuntimeError("; ".join(problems))


def environment_names(contract: ToolkitContract) -> list[str]:
    """The environments ``contract`` defines: each folder ``envs/<name>/`` holding an ``env.yaml``."""
    folder = contract.root / RESERVED_FOLDER
    return sorted(p.name for p in folder.iterdir() if (p / "env.yaml").is_file()) if folder.is_dir() else []


def shared_folders(contracts: list[ToolkitContract]) -> list[str]:
    """What two declared toolkits both hold, read from their checkouts: a top-level package (both
    would be one import name on a unit's ``PYTHONPATH``) or an environment definition (a built
    environment is ``ar-<name>`` for every toolkit)."""
    owners: dict[str, list[str]] = {}
    for contract in contracts:
        for folder in (*contract.packages(), *(f"{RESERVED_FOLDER}/{n}" for n in environment_names(contract))):
            owners.setdefault(folder, []).append(contract.name)
    return [f"{folder} is in {' and '.join(kits)}; rename it in one of them"
            for folder, kits in sorted(owners.items()) if len(kits) > 1]


def check_toolkit_contract() -> None:
    """Launch-time preflight (no LLM): the ``toolkits:`` block validates, each root is a directory and
    holds its template package, its default environment's definition and a ``README.md`` at its root and
    in every package (the domain briefing the roles read). Registered in ``auto_research.preflight``;
    the manifest keys are checked with the packages' import (``sandbox.registry.check_toolkit_manifests``)."""
    for contract in toolkits():
        if not contract.root.is_dir():
            raise RuntimeError(f"toolkit {contract.name}: root {str(contract.root)!r} is not a directory; "
                               "set it to the toolkit checkout")
    shared = shared_folders(toolkits())
    if shared:
        raise RuntimeError("the declared toolkits cannot run side by side: " + "; ".join(shared))
    for contract in toolkits():
        if not (contract.root / contract.template_package / "__init__.py").is_file():
            raise RuntimeError(f"toolkit {contract.name}: template_package {contract.template_package!r} "
                               f"is not a package of {contract.root} (a folder with an __init__.py)")
        definition = contract.root / RESERVED_FOLDER / contract.default_env / "env.yaml"
        if not definition.is_file():
            raise RuntimeError(f"toolkit {contract.name}: default_env {contract.default_env!r} has no "
                               f"definition ({definition} is missing)")
        # The roles read the toolkit's domain from its README files (the prompts point to them, W6).
        missing = [str(folder / "README.md") for folder in
                   (contract.root, *(contract.root / p for p in contract.packages()))
                   if not (folder / "README.md").is_file()]
        if missing:
            raise RuntimeError(f"toolkit {contract.name}: the roles read each package's README.md as its "
                               f"briefing, and these are missing: {', '.join(missing)}")



def pipeline_toolkit() -> ToolkitContract:
    """The unbound default of a coding-pipeline function run by hand (a gate, a CI test run or an
    authoring session started outside a run, e.g. from a test or a benchmark): the contract's toolkit
    when it declares exactly one. A run never reads it: kind B's target travels with the session
    (``merge_flow.build_authoring_session(target=…)``, ``AuthoringSession.target``), which hands it to
    its gate, CI test runs, review and commit (row K1). Raises ``ValueError`` when several toolkits are
    declared (which one a pipeline works on is its grant's to name: ``grant.author_tools: [<toolkit>]``)."""
    contracts = toolkits()
    if len(contracts) != 1:
        raise ValueError("the toolkit contract declares several toolkits; name the coding pipeline's "
                         f"target toolkit ({', '.join(c.name for c in contracts)})")
    return contracts[0]
