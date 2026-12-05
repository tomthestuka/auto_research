"""Lightweight discovery layer for research_toolkit tools.

Convention: each research_toolkit package exposes a module-level dict::

    TOOL_MANIFEST: dict[str, ToolSpec]

where ToolSpec is a TypedDict with keys:
  module      – importable module path (str)
  fn          – callable name within the module (str)
  description – human-readable description shown to analyst workers (str)
  args_schema – JSON Schema object describing the args dict (dict)
  writes      – optional: the stores the tool creates products in (list of store names)
  algorithm_version – the version of the tool's algorithm, part of a product's identity (str);
                required with ``writes`` (``provenance.inputs.spec_problems``)
  returns     – optional: what each returned value is, a mapping from a JSON pointer pattern,
                ``$stdout`` or ``$products`` to its role, or ``"navigation"`` for a listing
                (``provenance.inputs.returns_problems``); recorded on every receipt the call mints

The registry reads each manifest **statically**: ``<package>/skills/__init__.py`` is parsed and its
one ``TOOL_MANIFEST = {...}`` dict literal evaluated as data (:func:`manifest_literal`; the gate's
``structural.manifest_literal`` check keeps that shape). No toolkit code runs in the orchestrator:
toolkit code runs only inside the jail (ruling D25).

Each package may also carry an optional, pure-data ``tool_config.yaml`` at its root
(read here, never imported) declaring per-tool sandbox call-timeout ceilings — see
``_load_tool_config`` / ``call_timeout_ceiling``. This keeps timeout policy modular
(it travels with the package; the orchestration layer never names toolkit tools) and
hand-editable.
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NotRequired, TypedDict

from auto_research.config_paths import load_yaml

_log = logging.getLogger(__name__)


class ToolSpec(TypedDict):
    module: str
    fn: str
    description: str
    args_schema: dict
    writes: NotRequired[list[str]]
    algorithm_version: NotRequired[str]
    returns: NotRequired[dict | str]


# Sandbox per-tool-call timeout. A tool's call is SIGTERM-killed by the sandbox at this many
# seconds (exit 124), independent of any timeout inside the tool itself — so a genuinely
# long-running tool (a large download, a long reduction/fit) must declare a higher ceiling in
# its package ``tool_config.yaml``. The global default comes from ``orchestration.yaml``
# (``sandbox_call_timeout_s``); this module constant is only the fallback when that is absent.
# No hard upper clamp — ``tool_config.yaml`` is trusted human/coder-set infra, never LLM input.
_CALL_TIMEOUT_FALLBACK_S = 300

#: Appended to every toolkit tool's description: how an argument's value arrives, by the kind its
#: manifest declares (``auto_research.provenance.inputs``). The constraint lives where the model
#: reads it; each argument's own description names its kind.
REF_NOTE = (
    '\n\nEach argument\'s description says how its value arrives. A reference, {"$ref": '
    '"<receipt handle>#/<key>/<index>"}, passes the value at that place in one of your own tool '
    'results exactly as the tool returned it ("#" alone passes the whole returned value) and '
    "records that result as this call's source; a peer's value reaches your calls once a tool run "
    'of yours reproduces it. A parameter you choose is typed with its reason, {"value": <the '
    'value>, "reason": "<why this value>"}, and the call records both.'
)

#: What a ``record`` argument adds to its description: an object in a named store.
_RECORD_NOTE = (' Pass {"store": "<store name>", "bucket": "<bucket>", "key": "<object key>"} for '
                'the version the store holds now, adding "version_id": "<version id>" to read an '
                'earlier one (a list passes several); the call records the version it read.')

#: What each kind adds to an argument's description, after the toolkit's own words.
_KIND_NOTES = {
    "data": (' Pass {"$ref": "<handle>#/<key>"}, the result of your own call that produced it '
             '(a list of references passes several).'),
    "parameter": (
        ' Pass {"$ref": "<handle>#/<key>"} (one of your results) or {"value": <the value>, '
        '"reason": "<why this value>"}'
    ),
    "path": ' A path as text, or {"$ref": "<handle>"} of a file a tool of yours returned.',
    "record": _RECORD_NOTE,
}
#: What an ``output`` argument adds, by its shape: the runtime places it in the call's own folder.
_OUTPUT_NOTES = {
    "folder": " The runtime gives this call its own folder here; leave it out.",
    "file": (" A file name: the runtime places it in this call's own folder, keeping the name alone "
             "(leave it out for {default})."),
    "prefix": (" A file-name prefix: the runtime places it in this call's own folder, keeping the "
               "name alone (leave it out for {default})."),
}


def provider_schema(schema: dict | None) -> dict:
    """An ``args_schema`` as a provider receives it: ``kind`` and ``default`` taken out (the
    runtime's keys, which some vendors' strict schemas refuse) and said in each description; a data
    argument takes no type (a reference, or a list of them), nor does a parameter (a reference,
    or a value with its reason, whose shape the schema keeps under ``value``), nor a path (text,
    or a reference to a file), nor a record (one ``{"store", "bucket", "key"[, "version_id"]}``, or a list). An ``output`` argument loses its ``shape`` key and leaves ``required``:
    the runtime fills it in the call's own folder, and its description says so."""
    import copy
    import json

    from auto_research.provenance.inputs import OUTPUT_SHAPE_KEY, output_name

    out = copy.deepcopy(schema or {"type": "object", "properties": {}})
    properties = out.get("properties") or {}
    for name, prop in list(properties.items()):
        if not isinstance(prop, dict):
            continue
        prop = dict(prop)
        kind = prop.pop("kind", None)
        shape = prop.pop(OUTPUT_SHAPE_KEY, None) if kind == "output" else None
        has_default, default = "default" in prop, prop.pop("default", None)
        note = _KIND_NOTES.get(kind, "")
        if kind == "output":
            named = output_name(default) if has_default else ""
            fallback = json.dumps(named) if named else ("the argument's name" if shape == "file" else "the tool's name")
            note, has_default = _OUTPUT_NOTES.get(shape, "").format(default=fallback), False
            if isinstance(out.get("required"), (list, tuple)):
                out["required"] = [r for r in out["required"] if r != name]
        if kind == "parameter":
            note += f", or leave it out for the default, {json.dumps(default)}." if has_default else "."
        elif has_default:
            note += f" Default: {json.dumps(default)}."
        description = (str(prop.get("description") or "").rstrip() + note).strip()
        if kind in ("data", "record"):  # a reference or a record, or a list of them: no type
            prop = {"description": description}
        elif kind == "parameter":
            value = {k: v for k, v in prop.items() if k != "description"}
            # No type: a reference, a value with its reason, or a list of references.
            prop = {"properties": {"value": value, "reason": {"type": "string"}}, "description": description}
        elif kind == "path":  # text, or a reference object: no type
            prop = {k: v for k, v in prop.items() if k != "type"} | {"description": description}
        elif description:
            prop["description"] = description
        properties[name] = prop
    return out


def manifest_literal(source: str) -> dict | None:
    """The ``TOOL_MANIFEST`` of a ``<package>/skills/__init__.py`` evaluated as data (no code runs):
    its one top-level dict literal, or ``None`` when the source does not parse, holds no such
    literal, or binds, assigns or touches ``TOOL_MANIFEST`` anywhere else (:func:`manifest_rebinding`,
    the rule the gate's ``structural.manifest_literal`` check applies), so the data read is the
    manifest the package exposes."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    try:
        if _manifest_rebinding_in("package/skills/__init__.py", tree, source):
            return None
    except (RecursionError, MemoryError):
        return None
    for node in tree.body:
        target = (node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1
                  else node.target if isinstance(node, ast.AnnAssign) else None)
        if isinstance(target, ast.Name) and target.id == "TOOL_MANIFEST" and isinstance(node.value, ast.Dict):
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
                return None
            return value if isinstance(value, dict) else None
    return None


def manifest_rebinding(rel: str, source: str) -> list[str]:
    """Where a changed toolkit source binds or touches ``TOOL_MANIFEST`` other than as its one dict
    literal in ``<package>/skills/__init__.py`` or its re-export by name from ``.skills`` in
    ``<package>/__init__.py`` (static: no code runs). A source that does not parse, or nests too deep
    to walk, fails the no-fabrication scan already."""
    try:
        return _manifest_rebinding_in(rel, ast.parse(source), source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []


def _manifest_rebinding_in(rel: str, tree: ast.AST, source: str) -> list[str]:
    parts = Path(rel).parts
    is_manifest = parts[1:] == ("skills", "__init__.py")
    literal = None  # the one literal assignment's target node
    if is_manifest:
        for node in tree.body:
            target = (node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1
                      else node.target if isinstance(node, ast.AnnAssign) else None)
            if isinstance(target, ast.Name) and target.id == "TOOL_MANIFEST" and isinstance(node.value, ast.Dict):
                literal = target
                break
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and node is not literal and \
                (node.id if isinstance(node, ast.Name) else node.attr) == "TOOL_MANIFEST":
            out.append(f"{rel}:{node.lineno} names TOOL_MANIFEST beyond its one literal")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != "TOOL_MANIFEST" and alias.name.split(".")[-1] != "TOOL_MANIFEST":
                    continue
                reexport = (isinstance(node, ast.ImportFrom) and len(parts) == 2 and parts[1] == "__init__.py"
                            and alias.name == "TOOL_MANIFEST" and alias.asname in (None, "TOOL_MANIFEST")
                            and (node.module, node.level) in (("skills", 1), (f"{parts[0]}.skills", 0)))
                if not reexport:
                    out.append(f"{rel}:{node.lineno} imports or binds TOOL_MANIFEST")
    if is_manifest and literal is None and "TOOL_MANIFEST" in source:
        out.append(f"{rel} holds no top-level TOOL_MANIFEST = {{...}} dict literal")
    return out


def _discover_manifest_packages(root: Path, contract: Any = None) -> list[str]:
    """Find every package under ``root`` that could expose TOOL_MANIFEST.

    A package is a top-level folder matching the toolkit contract's ``package_glob``
    (``toolkit_contract.ToolkitContract.packages``; ``contract``, default the first declared
    toolkit) with an ``__init__.py``. Discovered dynamically so a newly authored package is picked up
    on :meth:`ToolkitRegistry.reload` with no code change.
    """
    from auto_research.toolkit_contract import toolkit

    contract = contract or toolkit()
    return [name for name in contract.packages(root) if (root / name / "__init__.py").exists()]


class ToolkitRegistry:
    """Discovers and describes the tools of a unit's toolkits (and its MCP servers' tools).

    ``toolkits``: the toolkit contracts it serves (``toolkit_contract.ToolkitContract``, one or a
    sequence: a unit's own, ``UnitDefinition.toolkits``), each tool keyed ``<toolkit>.<package>.<tool>``;
    or a checkout ``Path``, read as the first declared toolkit (``toolkit_contract.toolkit``) at that
    root, for a caller standing a fixture checkout in for it.
    """

    def __init__(self, toolkits: Any, *, disabled_tools: list[str] | None = None) -> None:
        self._source = toolkits
        self._tools: dict[str, ToolSpec] = {}
        #: The contracts read on the last load, and tool name → the one serving it.
        self._contracts: list[Any] = []
        self._owner: dict[str, Any] = {}
        self._mcp_tools: dict[str, str] = {}  # kind -> description
        self._mcp_schemas: dict[str, dict] = {}  # kind -> input JSON schema
        self._disabled: set[str] = set(disabled_tools or [])
        # Per-tool sandbox call-timeout ceiling (seconds), from each package's
        # ``tool_config.yaml``; absent tools fall back to the global default
        # (``orchestration.yaml: sandbox_call_timeout_s``, resolved lazily in ``load``).
        self._call_timeout_ceiling: dict[str, int] = {}
        #: Per-tool tested environment (``tool_config.yaml`` ``env:``), env plan B3b.
        self._tool_env: dict[str, str] = {}
        self._default_call_timeout_s: int = _CALL_TIMEOUT_FALLBACK_S
        #: package → why it exposed no tools on the last load (an import error, no TOOL_MANIFEST).
        self.import_errors: dict[str, str] = {}
        #: why a loaded tool's entry cannot be validated (``provenance.inputs.spec_problems``).
        self.manifest_errors: list[str] = []
        #: tools declaring no ``returns``, or a malformed one (``required_returns_problems``); launch
        #: refuses them (preflight ``toolkit_returns``).
        self.returns_errors: list[str] = []
        #: manifest keys outside ``<toolkit name>.<package>.<tool>`` (``ToolkitContract.key_problem``);
        #: their tools are not served.
        self.key_errors: list[str] = []
        #: Each toolkit's share of the last load's problems (:meth:`problems_of`): its packages, the
        #: manifest keys it declares outside its name, the entries the validator cannot check.
        self._packages_of: dict[str, list[str]] = {}
        self._key_errors_of: dict[str, list[str]] = {}
        self._manifest_errors_of: dict[str, list[str]] = {}
        self._loaded = False
        #: The commit this registry reads each toolkit's manifests at, by toolkit name (row K7, the
        #: pinned views of an executing unit: :meth:`pin`); empty: it reads each checkout as it stands.
        self.pinned: dict[str, str] = {}
        self._views: dict[str, Path] = {}
        #: Each served checkout's HEAD when an unpinned registry last loaded (:meth:`refresh`).
        self._heads: dict[str, str | None] = {}

    def contracts(self) -> list[Any]:
        """The toolkits this registry serves, as contracts (a ``Path`` source read now, as the coding
        pipeline's toolkit at that root)."""
        from auto_research.toolkit_contract import ToolkitContract, toolkit

        source = self._source
        if isinstance(source, ToolkitContract):
            return [source]
        if isinstance(source, (str, Path)):
            return [toolkit().model_copy(update={"root": Path(source)})]
        return list(source)

    def root_of(self, tool_name: str) -> Path | None:
        """The checkout of the toolkit serving ``tool_name``; for an MCP tool (the unit's shell) or a
        name it does not serve, its first toolkit's (the one its processes run on); ``None`` with none."""
        self.load()
        contract = self._owner.get(tool_name) or next(iter(self._contracts), None)
        return contract.root if contract is not None else None

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def load(self) -> None:
        """Read ``TOOL_MANIFEST`` from every discovered package, statically (no import). Idempotent."""
        if self._loaded:
            return
        self._call_timeout_ceiling = {}
        self.import_errors = {}
        self.key_errors = []
        self._owner = {}
        self._packages_of, self._key_errors_of, self._manifest_errors_of = {}, {}, {}
        try:
            from auto_research.env import sandbox_call_timeout_default

            self._default_call_timeout_s = sandbox_call_timeout_default()
        except Exception:  # noqa: BLE001 — fall back to the module constant if config is unreadable
            self._default_call_timeout_s = _CALL_TIMEOUT_FALLBACK_S
        self._contracts = self.contracts()
        if not self.pinned:
            self._heads = self._current_heads()
        for contract in self._contracts:
            self._load_toolkit(contract)
        for name in self._disabled:
            self._tools.pop(name, None)
        from auto_research.provenance.inputs import required_returns_problems, spec_problems

        self.manifest_errors = []
        for name, spec in self._tools.items():
            problems = spec_problems(name, spec)
            self.manifest_errors += problems
            owner = self._owner.get(name)
            if problems and owner is not None:
                self._manifest_errors_of.setdefault(owner.name, []).extend(problems)
        self.returns_errors = [problem for name, spec in self._tools.items()
                               for problem in required_returns_problems(name, spec)]
        self._loaded = True

    def _load_toolkit(self, contract: Any) -> None:
        """Read the manifests of one toolkit's packages into the index, each tool owned by ``contract``:
        from its pinned view when :meth:`pin` set one, else from its checkout."""
        root = self._views.get(contract.name, contract.root)
        packages = self._packages_of[contract.name] = _discover_manifest_packages(root, contract)
        for pkg in packages:
            # The manifest entry IS the agent-facing interface (§9.2 two halves): the
            # ``skills/__init__.py`` literal is the ai-half, ``lib/`` docstrings are the human-half.
            source = root / pkg / "skills" / "__init__.py"
            try:
                manifest = manifest_literal(source.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                manifest = None
                self.import_errors[pkg] = f"{source.relative_to(root)} cannot be read: {exc}"
            if not manifest:
                self.import_errors.setdefault(
                    pkg, f"{pkg}/skills/__init__.py holds no TOOL_MANIFEST = {{...}} dict literal")
                _log.warning("toolkit package %s exposes no tools: %s", pkg, self.import_errors[pkg])
                continue
            bad = [key for key, spec in manifest.items() if not isinstance(key, str) or not isinstance(spec, dict)]
            if bad:
                self.import_errors[pkg] = f"{pkg}/skills/__init__.py maps {bad[:3]} to something other than a spec dict"
                continue
            wrong = {key: why for key in manifest if (why := contract.key_problem(key, pkg))}
            self.key_errors.extend(wrong.values())
            self._key_errors_of.setdefault(contract.name, []).extend(wrong.values())
            for why in wrong.values():  # recorded, refused at launch, said after a reload
                _log.warning("toolkit manifest key not served: %s", why)
            manifest = {key: spec for key, spec in manifest.items() if key not in wrong}
            self._tools.update(manifest)
            self._owner.update(dict.fromkeys(manifest, contract))
            self._load_tool_config(root, pkg, list(manifest.keys()))

    def reload(self) -> None:
        """Re-read toolkit manifests to pick up newly committed/authored tools (§9.10 step 7).

        Used after the runtime authors a tool (``merge_flow`` commits to the authoring branch): the
        manifest is pure data read from the tree, so reloading it surfaces a new ``extend_existing``
        entry or a brand-new package to analyst workers. Drops the toolkit tool index and re-runs
        :meth:`load`; the MCP index and the ``disabled`` filter are preserved.
        """
        self._tools = {}
        self._tool_env = {}
        self._loaded = False
        self.load()

    def pin(self, commits: Mapping[str, str], *, owner: str | None = None) -> list[str]:
        """Read each toolkit ``commits`` names (toolkit name → commit) at its commit from now on (row
        K7): its manifests from that commit's view (``sandbox.toolkit_view``, the folder the REPL of
        that toolkit binds), so the tools it declares are the ones that REPL can run; a toolkit it does
        not name keeps its view. Returns the names whose view moved, in ``commits``' order (the
        manifests are read again once when any did). Raises ``ValueError`` for a name this registry
        does not serve."""
        from auto_research.sandbox.toolkit_view import toolkit_view

        served = {contract.name: contract for contract in self.contracts()}
        unknown = sorted(set(commits) - set(served))
        if unknown:
            raise ValueError(f"this registry serves {', '.join(served)}, not {', '.join(unknown)}")
        moved = [name for name, commit in commits.items() if self.pinned.get(name) != commit]
        for name in moved:
            self._views[name] = toolkit_view(served[name].root, commits[name], owner=owner)
            self.pinned[name] = commits[name]
        if moved:
            self.reload()
        return moved

    def problems_of(self, toolkits: Any) -> dict[str, Any]:
        """What the last load left unserved in the toolkits named (``toolkits``, names), in the shape of
        this registry's own attributes: ``import_errors`` (their packages'), ``key_errors``,
        ``manifest_errors`` (main's ruling on row T1's F8: a toolkit that moved is told its own problems,
        never another's)."""
        self.load()
        names = list(dict.fromkeys(toolkits))
        packages = {pkg for name in names for pkg in self._packages_of.get(name, ())}
        return {"import_errors": {pkg: why for pkg, why in self.import_errors.items() if pkg in packages},
                "key_errors": [why for name in names for why in self._key_errors_of.get(name, ())],
                "manifest_errors": [why for name in names for why in self._manifest_errors_of.get(name, ())]}

    def toolkit_of(self, tool_name: str) -> str | None:
        """The name of the toolkit serving ``tool_name`` (``None`` for an MCP tool or one it does not
        serve): the toolkit whose REPL runs it."""
        self.load()
        contract = self._owner.get(tool_name)
        return contract.name if contract is not None else None

    def _current_heads(self) -> dict[str, str | None]:
        from auto_research.provenance.capture import toolkit_commit

        return {str(contract.root): toolkit_commit(contract.root) for contract in self.contracts()}

    def refresh(self) -> bool:
        """An unpinned registry (the run's catalogue, a lead's) re-reads its manifests when a served
        checkout's HEAD moved since it last loaded; returns whether it did. A pinned one moves only by
        :meth:`pin`."""
        if self.pinned or (self._loaded and self._current_heads() == self._heads):
            return False
        self.reload()
        return True

    def load_mcp(self, client: Any) -> None:
        """Index tools from a started MCPToolClient into the registry."""
        for kind in client.list_kinds():
            self._mcp_tools[kind] = client.describe(kind)
            schema = client.schema(kind) if hasattr(client, "schema") else None
            self._mcp_schemas[kind] = schema or {"type": "object", "properties": {}}

    def is_mcp(self, kind: str) -> bool:
        return kind in self._mcp_tools

    def is_known(self, tool_name: str) -> bool:
        self.load()
        return tool_name in self._tools or tool_name in self._mcp_tools

    def list_tools(self) -> list[str]:
        self.load()
        return list(self._tools) + list(self._mcp_tools)

    def describe_tool(self, tool_name: str) -> str:
        """Return a short description suitable for injection into analyst prompts."""
        self.load()
        if tool_name in self._mcp_tools:
            return f"{tool_name}: {self._mcp_tools[tool_name]}"
        spec = self._tools[tool_name]
        return f"{tool_name}: {spec['description']}"

    def spec(self, tool_name: str) -> ToolSpec:
        self.load()
        if tool_name not in self._tools:
            raise KeyError(f"unknown tool: {tool_name!r}")
        return self._tools[tool_name]

    def writes(self, tool_name: str) -> list[str]:
        """The stores ``tool_name`` creates products in (its manifest ``writes``; ``[]`` for none)."""
        writes = self.spec(tool_name).get("writes")
        return list(writes) if isinstance(writes, list) else []

    def algorithm_version(self, tool_name: str) -> str | None:
        """The version of ``tool_name``'s algorithm (its manifest ``algorithm_version``), part of
        the identity of every product it writes; ``None`` when it declares none."""
        version = self.spec(tool_name).get("algorithm_version")
        return version if isinstance(version, str) else None

    def returns(self, tool_name: str) -> dict | str | None:
        """What ``tool_name``'s manifest declares each returned value is (its ``returns``: a mapping of
        pointer patterns and text outputs to roles, or ``"navigation"``); ``None`` when it declares none."""
        return self.spec(tool_name).get("returns")

    def _load_tool_config(self, root: Path, pkg: str, tool_names: list[str]) -> None:
        """Read ``<root>/<pkg>/tool_config.yaml`` (optional) for per-tool sandbox call-timeout ceilings.

        Pure data, modular (lives with the package — adding a toolkit never touches
        orchestration config). Shape::

            call_timeout_s:        # seconds, keyed by the tool's short name (the manifest
              acquire: 1800        #   key's last segment); a slow download declares a higher ceiling
            default_call_timeout_s: 300   # optional per-package fallback for tools not listed

        Stored as-is (positive ints) against the full tool name — no upper clamp, since this is
        trusted human/coder-set infra (never LLM input). Precedence: per-tool ``call_timeout_s``
        > per-package ``default_call_timeout_s`` > the global ``orchestration.yaml`` default.
        """
        cfg_path = root / pkg / "tool_config.yaml"
        if not cfg_path.is_file():
            return
        try:
            cfg = load_yaml(cfg_path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001 — recorded: its tools would run outside their environment
            self.import_errors[pkg] = f"tool_config.yaml unreadable: {type(exc).__name__}: {exc}"
            return
        if not isinstance(cfg, dict):
            self.import_errors[pkg] = "tool_config.yaml is not a mapping"
            return
        env = cfg.get("env")
        if isinstance(env, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", env):
            # The package's tested environment (env plan B3b): its tools run there.
            for full in tool_names:
                self._tool_env[full] = env
        per_tool = cfg.get("call_timeout_s") or {}
        pkg_default = cfg.get("default_call_timeout_s")
        for full in tool_names:
            short = full.split(".")[-1]
            value = per_tool.get(short, pkg_default)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                self._call_timeout_ceiling[full] = int(value)

    def tool_env(self, tool_name: str) -> str | None:
        """The environment ``tool_name``'s package names in its ``tool_config.yaml`` (``env:``) —
        built as ``ar-<env>`` — or ``None``: the worker's own (analysis) environment."""
        self.load()
        return self._tool_env.get(tool_name)

    def call_timeout_ceiling(self, tool_name: str) -> int:
        """The sandbox per-call timeout (seconds) for ``tool_name``.

        Per-tool value from the package ``tool_config.yaml`` if declared, else the global default
        (``orchestration.yaml: sandbox_call_timeout_s``) — also what MCP/unlisted tools get. This
        is a fixed hard SIGTERM backstop, not a model knob: set a tool's value a bit above its own
        graceful timeout so the tool times out cleanly first (``SandboxToolProvider.execute`` uses
        it directly as the per-call timeout).
        """
        self.load()
        return self._call_timeout_ceiling.get(tool_name, self._default_call_timeout_s)

    def tool_definitions(self) -> list[dict]:
        """Return provider-neutral function definitions for every tool.

        Each entry is ``{"name", "description", "input_schema"}`` covering both
        toolkit tools (their ``args_schema``) and MCP tools (their ``inputSchema``).
        ``name`` is a provider-safe sanitization of the dotted ``kind`` (function
        names must match ``^[A-Za-z0-9_-]{1,64}$``); use :meth:`kind_for_function`
        to map a returned tool-call name back to the canonical ``kind``.
        """
        self.load()
        defs: list[dict] = []
        for kind, spec in self._tools.items():
            schema = dict(spec.get("args_schema") or {"type": "object", "properties": {}})
            properties = dict(schema.get("properties") or {})
            env = self._tool_env.get(kind)
            description = spec["description"]
            if "env" not in properties:
                # The caller's environment choice (B3b), declared on every toolkit tool.
                properties["env"] = {"type": "string", "description": (
                    "An environment name from list_env to run this call in instead of the tool's tested one; "
                    "its result is marked as from an untested environment.")}
                schema["properties"] = properties
                if env:
                    description += f"\n\nRuns in its tested environment ar-{env}."
            description += REF_NOTE
            defs.append({"name": self._function_name(kind), "description": description,
                         "input_schema": provider_schema(schema)})
        for kind, desc in self._mcp_tools.items():
            defs.append(
                {
                    "name": self._function_name(kind),
                    "description": desc,
                    "input_schema": self._mcp_schemas.get(kind, {"type": "object", "properties": {}}),
                }
            )
        return defs

    def kind_for_function(self, function_name: str) -> str:
        """Map a provider tool-call name back to the canonical dotted ``kind``."""
        self.load()
        for kind in list(self._tools) + list(self._mcp_tools):
            if self._function_name(kind) == function_name:
                return kind
        # Already canonical (or unknown) — return as-is for the caller to handle.
        return function_name

    @staticmethod
    def _function_name(kind: str) -> str:
        """Sanitize a dotted kind into a provider-safe function name."""
        return re.sub(r"[^A-Za-z0-9_-]", "_", kind)

    def tool_catalogue(self) -> str:
        """Return a multi-line catalogue of all tools for prompt injection."""
        self.load()
        has_toolkit = bool(self._tools)
        has_mcp = bool(self._mcp_tools)
        if not has_toolkit and not has_mcp:
            return "(no tools registered)"
        lines = []
        if has_toolkit:
            kits = self._contracts or self.contracts()
            owner = {name: (self._owner.get(name) or kits[0]).name for name in self._tools}
            for kit in kits:
                served = [(name, spec) for name, spec in self._tools.items() if owner[name] == kit.name]
                if served:
                    lines.append(f"Available tools in {kit.name}:")
                    lines += [f"  {name}: {spec['description']}" for name, spec in served]
        if has_mcp:
            lines.append("Available MCP tools:")
            for kind, desc in self._mcp_tools.items():
                lines.append(f"  {kind}: {desc}")
        return "\n".join(lines)


def with_catalogue(task: Any, registry: Any) -> Any:
    """``task`` (an ``AnalysisTask``) with ``registry``'s tool catalogue as the last part of its
    instructions (``Available sandbox tools:``): what its reader may call. A worker adds its own
    registry's (its toolkit's tools, read at its turn, so a reload shows); the lead the run's (every
    toolkit's). A registry with no catalogue (none, or a stand-in without one): ``task`` unchanged."""
    catalogue = getattr(registry, "tool_catalogue", None)
    if catalogue is None:
        return task
    part = f"Available sandbox tools:\n{catalogue()}"
    return task.model_copy(update={"instructions": "\n\n".join(filter(None, [task.instructions, part]))})


def check_toolkit_returns(root: Path | None = None) -> None:
    """Launch-time preflight (no LLM, item ``toolkit_returns``): every tool of every declared toolkit
    declares ``returns`` (the roles of its keys, the shape ``provenance.inputs.returns_problems``
    checks), so a returned value is a measurement, a constant, a log or an echo by declaration and
    never by default. Each problem names the tool (``<toolkit>.<package>.<tool>``) and what to declare.
    ``root``: one checkout instead, as :func:`check_toolkit_manifests`."""
    registry = _loaded_registry(root)
    _refuse_returns(registry)


def _refuse_returns(registry: "ToolkitRegistry") -> None:
    if registry.returns_errors:
        raise RuntimeError(
            "toolkit tools without a valid returns declaration: " + "; ".join(registry.returns_errors)
            + f". Declare each tool's returns in its package's skills/__init__.py under {_where(registry)}."
        )


def _loaded_registry(root: Path | None) -> "ToolkitRegistry":
    disabled: list[str] = []
    if root is None:
        from auto_research.config_paths import load_orchestration_config
        from auto_research.toolkit_contract import toolkits

        source: Any = toolkits()
        disabled = list(load_orchestration_config().get("disabled_tools") or [])
    else:
        source = root
    registry = ToolkitRegistry(source, disabled_tools=disabled)  # the tools the run will load
    registry.load()
    return registry


def _where(registry: "ToolkitRegistry") -> str:
    return ", ".join(str(contract.root) for contract in registry.contracts())


def check_toolkit_manifests(root: Path | None = None) -> None:
    """Launch-time preflight (no LLM): every package of every declared toolkit holds a
    ``TOOL_MANIFEST`` dict literal in ``skills/__init__.py`` (read statically, no import) and keys
    each tool ``<toolkit name>.<package>.<tool>`` (the toolkit contract), and no two tools of the
    run's toolkits reach a model under one function name. A package that does not would reach the
    analysts as missing tools and nothing else (found 2026-10-27: the loader skipped such a package
    silently). ``root``: one checkout instead, read as the first declared toolkit there. Registered
    in ``auto_research.preflight``.
    """
    registry = _loaded_registry(root)
    where = _where(registry)
    if registry.import_errors:
        raise RuntimeError(
            "toolkit packages expose no tools: "
            + "; ".join(f"{pkg} ({why})" for pkg, why in sorted(registry.import_errors.items()))
            + f". Fix them in {where} before launching."
        )
    if registry.key_errors:
        raise RuntimeError(
            "manifest keys outside the toolkit contract's <name>.<package>.<tool>: "
            + "; ".join(registry.key_errors) + f". Rename them in {where}, or declare the toolkit's name."
        )
    if registry.manifest_errors:
        raise RuntimeError(
            "toolkit manifest entries the input validator cannot check: " + "; ".join(registry.manifest_errors)
            + f". Declare each argument's kind (and each optional parameter's default), each "
            f"writing tool's writes and algorithm_version, and each tool's returns as roles, in {where}."
        )
    _refuse_returns(registry)  # the same rule as preflight's toolkit_returns
    names: dict[str, list[str]] = {}
    for tool in registry.list_tools():
        names.setdefault(ToolkitRegistry._function_name(tool), []).append(tool)
    clashes = {name: tools for name, tools in names.items() if len(tools) > 1}
    if clashes:
        raise RuntimeError(
            "tools whose names reach a model as one function name: "
            + "; ".join(f"{name} ({', '.join(tools)})" for name, tools in sorted(clashes.items()))
            + f". Rename a package or tool in {where}."
        )
