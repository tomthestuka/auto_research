"""The input validator's tool half (CLAUDE.md §9.3.9), for any tool set (Phase 3 step 1, B23).

Before a toolkit call runs, the guard decides what the model does not write and checks what it
did: the call's context (where its outputs go, the record versions it reads, the defaults it runs
with), each argument against the kind its manifest declares, every ``$ref`` resolved against the
unit's own receipts, and no store reached by its folders. Everything here is expressed against a
:class:`ToolEntry` (what the guard reads of the tool) and a :class:`Scope` (the unit's receipts and
store view): no loop object, no provider, so the same code runs behind an MCP tool handler (step 3).

A refusal is a ``ToolOutcome`` the model reads (``is_error``); a refused call runs nothing and mints
nothing. The receipts half is :mod:`auto_research.guard.receipts`, which composes this module.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.harness.tools import ToolOutcome
from auto_research.provenance.calls import FIGURE_PATH_ARGS

#: The arguments a toolkit call may carry that its manifest need not declare: ``env`` picks the
#: environment the call runs in (the execution backend's routing), recorded and never sent.
RUNTIME_ARGUMENTS = frozenset({"env"})

#: The builtin shell's producer key: it runs in the unit's working folder.
SHELL = "mcp.builtin.bash_exec"

@dataclass(frozen=True)
class Scope:
    """The unit a guarded call runs for: where its receipts go and what it may resolve.

    ``store``: the run's ``ReceiptStore``; ``source``: the unit's receipt source (its name);
    ``cwd``: the unit's working folder (relative paths, its products folders, input hashing);
    ``records``: the unit's view of the data stores' records (``store.records.StoreRecords``: version
    checks and the bracket); ``record_versions``: ``(store, bucket, key) -> version_id``, which pins a
    record written without its version; ``opener``: the unit's opener (``sandbox.opener.Opener``,
    step 3), through which a call's inputs are hashed and its products and figures found reachable,
    in the unit's own view (without one, no input is hashed and no product minted). ``None``
    everywhere means the unit has none of it."""

    store: Any | None = None
    source: str | None = None
    cwd: Path | None = None
    records: Any | None = None
    record_versions: Callable[[str, str, str], str] | None = None
    opener: Any | None = None

    @property
    def minting(self) -> bool:
        """Whether calls of this unit are receipted."""
        return self.store is not None and self.source is not None

    def own_handles(self) -> set[str]:
        """The receipts a ``$ref`` may name: this unit's own (user ruling 2026-11-03). A value from
        a peer's result enters a call once a tool of this unit's has produced it, so no echo turns
        another unit's result into this one's evidence."""
        if self.store is None or not self.source:
            return set()
        return {r.handle for r in self.store.receipts(source=self.source)}


@dataclass(frozen=True)
class ToolEntry:
    """What the guard reads of the tool a call names.

    ``producer``: the receipt producer (a toolkit key ``<toolkit>.<package>.<tool>``, or
    ``mcp.<server>.<tool>``); ``known``: the backend has the tool; ``mcp``: an MCP server's tool (the
    builtin shell and listing), which has no manifest; ``schema`` / ``module`` / ``fn`` / ``writes``:
    a toolkit tool's manifest entry; ``returns``: its manifest's ``returns`` as written (a mapping of
    roles, ``"navigation"``, or ``None`` when it declares none), recorded on its receipts
    (``provenance.inputs.flat_returns``)."""

    producer: str
    known: bool = True
    mcp: bool = False
    schema: Mapping[str, Any] | None = None
    module: str | None = None
    fn: str | None = None
    writes: tuple[str, ...] = ()
    returns: Any = None

    @property
    def toolkit(self) -> bool:
        """A toolkit tool: its arguments are validated by kind and its outputs placed."""
        return self.known and not self.mcp

    @property
    def shell(self) -> bool:
        return self.producer == SHELL


#: The backend's lookup of the unit's shell environment: ``(environment or None, refusal or None)``.
ShellLookup = Callable[[], Awaitable[tuple[Any | None, ToolOutcome | None]]]


def _raise_if_unanswered(exc: BaseException | None, what: str) -> None:
    """Raise the store's outage for ``exc`` when it is one: a ``StoreUnreachable`` as it is, an
    exception the store's classifier reads as no answer (``store.records.unanswered``) as a
    ``StoreUnreachable`` naming ``what`` the store did not do; else return."""
    from auto_research.store.records import StoreUnreachable, unanswered

    if isinstance(exc, StoreUnreachable):
        raise exc
    if exc is not None and unanswered(exc):
        raise StoreUnreachable(f"the store did not {what}, its client's attempts spent "
                               f"({type(exc).__name__}: {exc})") from exc


async def call_context(
    entry: ToolEntry, call_id: str, arguments: Mapping[str, Any] | None, scope: Scope,
    shell: ShellLookup | None = None,
) -> tuple[dict[str, Any], Any, ToolOutcome | None]:
    """What the runtime decides for one call that the model does not write: ``(context, the shell's
    environment, refusal or None)``.

    ``context`` is the input of ``provenance.calls.resolve_call_args`` and is recorded on the call's
    ledger line, so the arguments the call ran with can be rebuilt from the ledger alone.
    - ``cwd``: ``bash_exec`` runs in the unit's folder unless the model names one;
    - ``shell_env``: the environment the unit pointed its shell at (``shell()``, the backend's
      lookup, by name on every call so a rebuilt one is the current build); ``None`` for its own;
    - ``records``: each ``record`` argument of ``arguments`` (the model's) holding a record without a
      version, pinned to the version its store holds now (``scope.record_versions``,
      ``provenance.inputs.record_pins``); a record that cannot be pinned refuses the call;
    - ``defaults``: the defaults the tool's manifest declares for its parameters and settings,
      passed when the model leaves one out, so the call records the value the tool ran with;
    - ``module`` / ``fn``: where a toolkit tool's code is (its manifest entry);
    - ``figure_args``: figure outputs (any toolkit tool following the ``FIGURE_PATH_ARGS`` convention)
      are placed in the call's own folder ``products_dir``; an unnamed figure is called ``<fn>``;
    - ``output_args`` / ``products_dir`` (/ ``output_names``, the manifest's default file names): every
      ``output``-kind argument, ``{argument: shape}``, and the call's own folder
      ``<workdir>/products/<fn>/<call_id>`` they are placed in; a declared output wins over a legacy
      figure name; a call with outputs and no working folder is refused;
    - ``runtime_only``: ``env`` for a toolkit tool declaring no argument of that name and
      ``shell_env`` for a wrapped shell command: recorded and hashed with the call, never sent.
    """
    context: dict[str, Any] = {}
    if entry.shell:
        if scope.cwd is not None:
            context["cwd"] = str(scope.cwd)
        context["shell_env"] = None
        if shell is None:
            return context, None, None
        environment, refusal = await shell()
        if refusal is not None:
            return context, None, refusal
        if environment is None:
            return context, None, None
        context["shell_env"] = environment.name
        context["runtime_only"] = ["shell_env"]
        return context, environment, None
    if not entry.toolkit:
        return context, None, None
    schema = entry.schema
    schema_props = (schema or {}).get("properties", {})
    context.update(module=entry.module, fn=entry.fn)
    if scope.cwd is not None:
        context["workdir"] = str(scope.cwd)  # the REPL's working folder (relative paths resolve there)
    from auto_research.provenance.inputs import (
        RecordPinError,
        check_arguments,
        declared_defaults,
        declared_output_names,
        declared_outputs,
        declared_records,
        record_pins,
    )

    if declared_records(schema) and check_arguments(
            entry.producer, arguments or {}, schema, runtime=RUNTIME_ARGUMENTS) is None:
        from auto_research.env import runtime_timeouts
        from auto_research.store.records import StoreUnreachable

        # Pinned only for a call the validator accepts (a refused one reads no store), within the
        # bound a read has (``store_confirm_timeout_s``). A store that does not answer within it, or
        # once its client's attempts are spent (``store.records.unanswered``), is the store's outage,
        # a run incident, as at a call window's opening read (D8, main's ruling 2026-12-03); any
        # other store fault is this call's error.
        limit = runtime_timeouts().store_confirm_s
        try:
            pins = await asyncio.wait_for(asyncio.to_thread(
                record_pins, arguments or {}, schema, scope.record_versions), timeout=limit)
        except RecordPinError as exc:
            _raise_if_unanswered(exc.__cause__, "name the records' current versions")
            return context, None, ToolOutcome(text=f"This call was not run: {exc}.", is_error=True)
        except asyncio.TimeoutError:
            raise StoreUnreachable(f"the store did not name the records' current versions within "
                                   f"{limit:g} s (store_confirm_timeout_s)") from None
        if pins:
            context["records"] = pins
        if scope.records is not None:
            # A version the model named must exist before the call (coordinator ruling d).
            try:
                problem = await asyncio.wait_for(asyncio.to_thread(
                    named_version_problem, scope.records, arguments or {}, schema),
                    timeout=limit)
            except asyncio.TimeoutError:
                raise StoreUnreachable(f"the store did not confirm the records' versions within "
                                       f"{limit:g} s (store_confirm_timeout_s)") from None
            except Exception as exc:  # noqa: BLE001 — a store fault is this call's error (§9.3.8)
                _raise_if_unanswered(exc, "confirm the records' versions")
                problem = (f"the store did not confirm the records' versions ({type(exc).__name__}); "
                           "state the store fault in your report, with the records you needed")
            if problem is not None:
                return context, None, ToolOutcome(text=f"This call was not run: {problem}.", is_error=True)

    defaults = declared_defaults(schema)
    if defaults:
        context["defaults"] = defaults
    if "env" not in schema_props:
        # The caller's `env` picks the environment (the backend's routing) and is never sent.
        context["runtime_only"] = ["env"]
    outputs = declared_outputs(schema)
    figure_args = [name for name in FIGURE_PATH_ARGS if name in schema_props and name not in outputs]
    if figure_args and scope.cwd is not None:
        context.update(figure_args=figure_args,
                       products_dir=str(Path(scope.cwd) / "products" / str(entry.fn) / call_id))
    if outputs:
        if scope.cwd is None:
            return context, None, ToolOutcome(
                text="This tool writes into a folder the runtime places, and this call path has none.",
                is_error=True,
            )
        context.update(output_args=outputs,
                       products_dir=str(Path(scope.cwd) / "products" / str(entry.fn) / call_id))
        names = declared_output_names(schema)
        if names:
            context["output_names"] = names
    return context, None, None


def sendable(entry: ToolEntry, args: Mapping[str, Any]) -> dict[str, Any]:
    """The call's arguments without the runtime's ``env`` choice, when the tool declares no ``env``."""
    schema_props = (entry.schema or {}).get("properties", {})
    return {k: v for k, v in args.items() if not (k == "env" and "env" not in schema_props)}


def validated(
    entry: ToolEntry, arguments: Mapping[str, Any], completed: Mapping[str, Any], scope: Scope,
) -> tuple[dict[str, Any], list[str], str | None]:
    """The input validator for one toolkit call: ``(the values the tool receives, parent handles,
    refusal text or None)``. ``arguments`` are the model's, ``completed`` the call's arguments after
    the runtime filled paths and defaults. A tool whose ``returns`` cannot be recorded does not run
    (as one whose argument kinds cannot be checked). Each argument, as the model wrote it, arrives the
    way its kind allows; then references become the values the unit's own receipts hold (the call's
    parents) and each typed parameter's reason is set aside."""
    from auto_research.provenance.inputs import RefError, check_arguments, returns_problems, tool_values

    unrecorded = returns_problems(entry.producer, entry.returns, entry.schema, list(entry.writes))
    if unrecorded:
        return dict(completed), [], (
            "This tool cannot run: its manifest does not say what each returned value is ("
            + "; ".join(unrecorded) + "). Raise it as a toolkit defect in a tool_request brief.")
    problem = check_arguments(entry.producer, arguments, entry.schema, runtime=RUNTIME_ARGUMENTS)
    if problem is not None:
        return dict(completed), [], problem
    try:
        values = tool_values(completed, entry.schema, scope.store, scope.own_handles().__contains__)
    except RefError as exc:
        return dict(completed), [], str(exc)
    return values.sent, values.parents, None


def kinds_of(entry: ToolEntry) -> dict[str, str]:
    """``{argument: kind}`` the tool's manifest declares."""
    from auto_research.provenance.inputs import declared_kinds

    return declared_kinds(entry.schema)


def made_products_dir(workdir: Path, folder: Path) -> str | None:
    """Make a call's own products folder under the unit's working folder; the refusal the model
    reads when it cannot (``None`` when made). The unit's shell writes its working folder, so a
    link planted there would point the runtime's ``mkdir`` outside it: every part below the working
    folder must be a real folder, and a failed ``mkdir`` is an error result, never a dead turn
    (§9.3.7, §9.3.8)."""
    try:
        if folder.resolve() != workdir.resolve() / folder.relative_to(workdir):
            raise OSError(f"{folder} resolves outside {workdir}")
        folder.mkdir(parents=True, exist_ok=True)
    except (OSError, RuntimeError, ValueError) as exc:  # RuntimeError: a link loop before 3.13
        return (f"This call was not run: its products folder could not be made ({exc}). Keep "
                f"{workdir / 'products'} a plain folder of yours, then call again.")
    return None


def store_location_problem(sent: Mapping[str, Any], names: Sequence[str], cwd: Path | None,
                           records: Any | None) -> str | None:
    """The refusal for a ``path`` argument inside a store's folders (``store.records``): a store is
    reached through records, never by its folders (coordinator ruling a)."""
    if not names:
        return None
    from auto_research.store.records import store_location_problem as problem

    stores = list(records.stores.values()) if records is not None else None
    return problem(sent, names, cwd, stores)


def pinned_records(args: Mapping[str, Any], kinds: Mapping[str, str]) -> list[dict[str, str]]:
    """Every record the call's (pinned) ``record`` arguments name, each with its version_id."""
    from auto_research.provenance.inputs import record_value

    found = []
    for name, kind in kinds.items():
        if kind != "record":
            continue
        value = args.get(name)
        for item in (value if isinstance(value, list) else [value]):
            record = record_value(item)
            if record is not None and record.get("version_id"):
                found.append(record)
    return found


def named_version_problem(records: Any, arguments: Mapping[str, Any], schema: Any) -> str | None:
    """Why a record the model wrote with a ``version_id`` cannot be read (``StoreRecords.version_problem``)."""
    from auto_research.provenance.inputs import declared_records, record_value

    for name in declared_records(schema):
        value = arguments.get(name)
        for item in (value if isinstance(value, list) else [value]):
            record = record_value(item)
            if record is not None and record.get("version_id"):
                problem = records.version_problem(name, record)
                if problem is not None:
                    return problem
    return None
