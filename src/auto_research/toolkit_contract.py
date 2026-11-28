"""The toolkit contract: what the orchestration knows about a toolkit, read from one place.

Every fact the orchestration relies on about a toolkit (its declared name, where it lives, which
top-level folders are its packages, the package an author mirrors, the branch the runtime commits
onto, how its fast tests are selected) is a field of :class:`ToolkitContract`. The contracts come
from the ``toolkits:`` block of ``orchestration.yaml``, a list of one or more toolkits (CLAUDE.md
§9.5). Code reads these facts through this module only. Each unit runs the toolkits its definition
names (``UnitDefinition.toolkits``; an executing unit exactly one, :func:`unit_toolkit`); the first
declared toolkit is :func:`toolkit` (the coding pipeline's target is :func:`pipeline_toolkit`).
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

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from auto_research.config_paths import orchestration_yaml


#: The toolkit's top-level folder of environment definitions (``envs/<name>/``): never a package.
RESERVED_FOLDER = "envs"


#: The variable naming a data set's root in a test run: ``TOOLKIT_DATA_<NAME>`` for ``data("<name>")``.
DATA_VARIABLE_PREFIX = "TOOLKIT_DATA_"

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
                      description="The marker of a test that reads a named data set, data(\"<name>\"): its root "
                                  "is the folder TOOLKIT_DATA_<NAME> names, absent → skipped with the reason.")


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
                data = yaml.safe_load(handle) or {}
        except OSError as exc:
            raise ValueError(f"{path}: cannot read the toolkit contract ({exc})") from exc
        _BOUND = _parse(data, str(path))
    return _BOUND


def toolkit(config: dict | None = None) -> ToolkitContract:
    """The first declared toolkit: what a reader needing one toolkit and no unit takes (a unit's own
    is its definition's, :func:`unit_toolkit`; the coding pipeline's target, :func:`pipeline_toolkit`)."""
    return toolkits(config)[0]


def unit_toolkit(definition) -> ToolkitContract:
    """The toolkit an executing unit's REPL and shell run on: the one its definition names
    (``UnitDefinition.toolkits``). An executing unit names exactly one: its receipts and its store
    writes stamp one toolkit commit per process. Raises ``ValueError`` otherwise (the launch's
    ``toolkit_grants`` item refuses such a definition first)."""
    if len(definition.toolkits) != 1:
        raise ValueError(f"unit {definition.name} runs its tools in one toolkit's processes; name exactly "
                         f"one toolkit under toolkits (found {len(definition.toolkits)})")
    return toolkit_named(definition.toolkits[0])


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
    """Bind the process to ``config``'s ``toolkits:`` block (validated) and return it: for a caller
    that holds the configuration as data, e.g. a test that stands a configuration in for the file."""
    global _BOUND
    _BOUND = _parse(config, "orchestration config")
    return _BOUND


def reset() -> None:
    """Unbind the process's contract; the next read binds the configured one again. For a process
    whose configuration changed (a test pointing ``AUTO_RESEARCH_CONFIG_DIR`` elsewhere). The coding
    pipeline's target goes with it (:func:`unbind_pipeline`)."""
    global _BOUND
    _BOUND = None
    unbind_pipeline()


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
    data); a refusal names the units that name it. An executing unit names exactly one toolkit
    (:func:`unit_toolkit`). The authoring branch and a clean tree are
    ``check_toolkit_branch_clean``'s (preflight ``toolkit_branch_clean``), which runs on a checkout."""
    from auto_research.provenance.capture import toolkit_commit
    from auto_research.sandbox.registry import manifest_literal
    from auto_research.units.definitions import load_definitions

    named: dict[str, list[str]] = {}
    problems: list[str] = []
    for definition in load_definitions().values():  # a name outside the contract fails the load
        if definition.execution:
            try:
                unit_toolkit(definition)
            except ValueError as exc:
                problems.append(str(exc))
        for name in definition.toolkits:
            named.setdefault(name, []).append(definition.name)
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
    from auto_research.units.definitions import load_definitions

    problems: list[str] = []
    for definition in load_definitions().values():
        run_stores = [name for name, _role in definition.reach.stores]
        for toolkit_name in definition.toolkits:
            if not run_stores:
                continue
            contract = toolkit_named(toolkit_name)
            declared = None
            try:
                data = yaml.safe_load((contract.root / "storelib" / "tool_config.yaml").read_text(encoding="utf-8"))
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
                    f"unit {definition.name} holds keys to the store {store!r}, but toolkit {toolkit_name} "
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


def data_variable(name: str) -> str:
    """The variable a test run reads data set ``name``'s root from (``TOOLKIT_DATA_<NAME>``)."""
    return DATA_VARIABLE_PREFIX + name.upper()


def test_data(config: dict | None = None) -> dict[str, Path]:
    """The host's data sets for the toolkit's ``data`` tests: ``orchestration.yaml`` ``test_data``,
    ``{name: folder}`` (the toolkit names a need, the host satisfies it by name). Raises on a name
    that is not lowercase ``[a-z][a-z0-9_]*`` or a folder that is not an absolute path."""
    if config is None:
        with orchestration_yaml().open("r", encoding="utf-8") as handle:
            config = yaml.safe_load(handle) or {}
    block = config.get("test_data") or {}
    if not isinstance(block, dict):
        raise ValueError(f"test_data is a mapping of data set name to folder (found {type(block).__name__})")
    out: dict[str, Path] = {}
    for name, folder in block.items():
        if not (isinstance(name, str) and _DATA_NAME.fullmatch(name)):
            raise ValueError(f"test_data: {name!r} is not a data set name (lowercase letters, digits and '_')")
        if not (isinstance(folder, str) and Path(folder).expanduser().is_absolute()):
            raise ValueError(f"test_data: {name}: {folder!r} is not an absolute path")
        out[name] = Path(folder).expanduser()
    return out


def data_needs(contract: "ToolkitContract | None" = None) -> tuple[dict[str, list[str]], list[str]]:
    """``({data set name: [files naming it]}, problems)``: every ``data("<name>")`` mark in the
    toolkit's package sources, read statically (no test is collected or imported). A mark is
    ``pytest.mark.<data>(...)``, ``mark.<data>(...)`` with ``mark`` imported from pytest (under any
    name), or a name bound to either (``needs = pytest.mark.<data>``); ``<data>`` is the contract's
    ``test_classes.data``. A mark whose name is not one positional string literal is a problem,
    ``file:line``. A source that does not parse is skipped: the gate judges it."""
    import ast

    contract = contract or toolkit()
    marker = contract.test_classes.data
    needs: dict[str, list[str]] = {}
    problems: list[str] = []
    for package in contract.packages():
        for path in sorted((contract.root / package).rglob("*.py")):
            try:
                tree = ast.parse(path.read_bytes())
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            rel = str(path.relative_to(contract.root))
            # Names bound to pytest's `mark`, then names bound to the data mark itself.
            marks = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                     and n.module == "pytest" for a in n.names if a.name == "mark"}

            def is_mark(node) -> bool:
                return ((isinstance(node, ast.Attribute) and node.attr == "mark")
                        or (isinstance(node, ast.Name) and node.id in marks))

            def is_data(node) -> bool:
                return isinstance(node, ast.Attribute) and node.attr == marker and is_mark(node.value)

            aliases = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and is_data(n.value)
                       for t in n.targets if isinstance(t, ast.Name)}
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and (is_data(node.func) or (
                        isinstance(node.func, ast.Name) and node.func.id in aliases))):
                    continue
                first = node.args[0] if len(node.args) == 1 and not node.keywords else None
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    problems.append(f"{rel}:{node.lineno}: {marker}(...) takes the data set's name as one "
                                    f"string literal, {marker}(\"<name>\")")
                    continue
                if rel not in needs.setdefault(first.value, []):
                    needs[first.value].append(rel)
    return needs, problems


def check_toolkit_test_data() -> None:
    """Launch-time preflight (no LLM, no test collected): every data set the toolkit's tests name
    (``data_needs``) is one ``test_data`` declares, and every declared folder exists, so the gate's
    test runs find each one."""
    declared = test_data()
    problems = []
    for contract in toolkits():
        needs, unreadable = data_needs(contract)
        problems += unreadable
        problems += [f"{', '.join(files)} name{'s' if len(files) == 1 else ''} data set {name!r}, which "
                     f"orchestration.yaml test_data does not declare: add `{name}: <folder>` to test_data"
                     for name, files in sorted(needs.items()) if name not in declared]
    problems += [f"test_data.{name}: {folder} is not a folder" for name, folder in declared.items()
                 if not folder.is_dir()]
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
    in every package (the domain briefing the roles read), and ``test_data``'s names and
    folders are well formed (that each folder exists, and that every data set the tests name is
    declared, is ``check_toolkit_test_data``'s, preflight ``toolkit_test_data``).
    Registered in ``auto_research.preflight``; the manifest keys are checked with the packages' import
    (``sandbox.registry.check_toolkit_manifests``)."""
    try:
        test_data()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise RuntimeError(f"orchestration.yaml: {exc}") from exc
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



#: The toolkit the run's coding pipeline authors into (kind B's target, ruling 2026-11-22): the name a
#: seat's grant gives (``coding_pipeline: <toolkit>``), bound as the run's seats are wired
#: (``graph.runtime.wire_seat_files``); None when no seat holds a grant; :data:`_UNBOUND` outside a
#: run. One pipeline per toolkit at a time, and one unit holds the grant until step 6 makes it a grant
#: any unit may hold (then the target travels with the session, not the process).
_UNBOUND = object()
_PIPELINE: object = _UNBOUND


def check_pipeline(name: str | None, *, shared: bool = False) -> None:
    """Whether :func:`bind_pipeline` would bind ``name``: a declared toolkit (or None), and, when
    ``shared`` (another run of this process holds the contract, ``graph.runtime``), the target that run
    bound, as a run declaring another contract is refused. Raises ``ValueError``."""
    if name is not None:
        toolkit_named(name)
    if shared and _PIPELINE is not _UNBOUND and _PIPELINE != name:
        raise ValueError(f"a run of this process authors into {_PIPELINE or 'no toolkit'} and this one into "
                         f"{name or 'no toolkit'}; start it when that run ends, or in a process of its own")


def bind_pipeline(name: str | None, *, shared: bool = False) -> None:
    """Bind the coding pipeline's target to the declared toolkit ``name`` (None: no seat holds a grant),
    after :func:`check_pipeline`."""
    global _PIPELINE
    check_pipeline(name, shared=shared)
    _PIPELINE = name


def unbind_pipeline() -> None:
    """Forget the bound target (the run that bound it ended)."""
    global _PIPELINE
    _PIPELINE = _UNBOUND


def pipeline_toolkit() -> ToolkitContract:
    """The toolkit the coding pipeline works on: the bound target (:func:`bind_pipeline`), read through
    :func:`toolkit_named`. Unbound (outside a run, e.g. a gate run by hand): the contract's toolkit when
    it declares one. Raises ``ValueError`` when the run's seats hold no grant, or when nothing is bound
    and several toolkits are declared (which one is the grant's to name)."""
    if isinstance(_PIPELINE, str):
        return toolkit_named(_PIPELINE)
    if _PIPELINE is None:
        raise ValueError("no seat of this run holds a coding pipeline (coding_pipeline: <toolkit>)")
    contracts = toolkits()
    if len(contracts) != 1:
        raise ValueError("the toolkit contract declares several toolkits and no seat's coding_pipeline "
                         f"names the pipeline's ({', '.join(c.name for c in contracts)})")
    return contracts[0]
