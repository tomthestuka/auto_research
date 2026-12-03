"""The runtime's receipts at the tool boundary, for any tool set (Phase 3 step 1, B23).

Every guarded tool's executor runs through one wrapper (the step-1 harness plan: receipt
minting lives in our own tool handler, never in a host's post-hook):

- :func:`guard_call` — an in-process tool (a read, a search, the web, an environment listing): the
  executor runs, then its outcome is minted by the tool's :class:`Mint` rule (a ``result`` or a
  ``web`` receipt, an error outcome minted flagged ``failed`` or not at all) and the text the model
  reads is labelled with the handle. A :class:`NotRun` answer (refused before any work) is passed
  back unminted.
- :func:`guard_commit` — a coding-pipeline tool: a submission that committed becomes a ``commit``
  receipt written from the session's own state.
- :func:`guard_toolkit_call` — a call an execution backend runs (a toolkit tool in the unit's REPL,
  the builtin shell): the input validator's preparation (:mod:`auto_research.guard.inputs`), the
  inputs hashed before the call, the store bracket around it, the receipt after it (producer,
  arguments, inputs, parents, flags, figures and products, the environment and commit the backend
  reports), and the call's context and id on the outcome for the ledger.

Each is expressed against ``(tool name, arguments, the unit's Scope, call id) -> ToolOutcome`` with
no loop object, so step 3 runs the same functions inside an MCP tool handler. This module imports
neither the loop nor any provider.

- :func:`call_record` — what a call leaves on its ledger line and its unit's pins (the B23 ledger
  sink, step 3 TS): the result receipt's handle, the call's context and receipt call id, and the
  receipts it produced with what each grounds. Both hosts write it: the ``auto_research`` loop's
  ``agents.loop_hooks.ReceiptLedger`` hook and the tool server's door (``guard.server.Door``).
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from auto_research.guard import inputs as guard_inputs
from auto_research.guard.inputs import Scope, ToolEntry
from auto_research.harness.tools import ToolOutcome
from auto_research.provenance.calls import FIGURE_PATH_ARGS, resolve_call_args

#: The producer of a locked tool brief's receipt (C3): a text the unit wrote, never evidence.
TOOLSPEC_PRODUCER = "toolspec"

#: The harness's answer to a tool name nothing declares (``harness.loop``'s, word for word), which a
#: backend's unknown tool also gets (§9.3.9: runs nothing, mints nothing).
NO_SUCH_TOOL = "{name}: no such tool found. Call one of the tools declared to you in this turn."


# ── in-process tools ────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class NotRun:
    """An executor's answer to a call it refused before doing any work: passed to the model as it
    is and never receipted (nothing ran, so there is nothing to record)."""

    outcome: ToolOutcome


@dataclass(frozen=True)
class Mint:
    """How an in-process tool's outcome is receipted: ``kind`` ``"result"`` (the output text, under
    the tool's own name as producer) or ``"web"`` (a fetched page, minted the librarian's way; an
    error is never minted); ``errors``: an error outcome is minted too, flagged ``failed``."""

    kind: str = "result"
    errors: bool = False


def mint_result(
    scope: Scope, name: str, arguments: Mapping[str, Any], outcome: ToolOutcome, *,
    kind: str = "result", fields: Mapping[str, Any] | None = None,
) -> ToolOutcome:
    """Mint a receipt for an in-process tool's outcome and label the text the model sees with it.

    The blob is the outcome text as the tool produced it, before the label, so a quote the model
    copies from the text it read is checked against exactly that text.
    """
    if not scope.minting:
        return outcome
    from auto_research.provenance.capture import receipt_call
    from auto_research.provenance.store import HARNESS_PRODUCERS
    from auto_research.toolkit_contract import is_toolkit_producer

    if name not in HARNESS_PRODUCERS and not is_toolkit_producer(name):
        # A wiring fault of our own code (§9.3.8): every in-process producer is a listed harness name.
        raise ValueError(f"{name!r} is not a harness producer (provenance.store.HARNESS_PRODUCERS)")
    minted = receipt_call(
        scope.store, source=scope.source, produced_by=name, args=arguments, text=outcome.text,
        failed=outcome.is_error, kind=kind, fields=fields,
    )
    return replace(outcome, text=f"{minted.header()}\n{outcome.text}",
                   receipt_call_id=minted.result.call_id)


async def mint_web(scope: Scope, url: str, outcome: ToolOutcome) -> ToolOutcome:
    """A fetched page becomes a ``web`` receipt minted the librarian's way, for every role."""
    if not scope.minting or outcome.is_error:
        return outcome
    receipt = await mint_page(scope, url, outcome.text)
    return replace(outcome, text=f"[receipt {receipt.handle}]\n{outcome.text}")


async def mint_page(scope: Scope, url: str, text: str) -> Any:
    """The ``web`` receipt of a page's text (``sources.receipts.mint_web_receipt``), minted off the loop."""
    from auto_research.sources.receipts import mint_web_receipt

    return await asyncio.to_thread(mint_web_receipt, scope.store, url, text, source=scope.source)


async def guard_call(
    name: str, arguments: Mapping[str, Any], scope: Scope,
    run: Callable[[Mapping[str, Any]], Awaitable[ToolOutcome | NotRun]], mint: Mint | None,
) -> ToolOutcome:
    """Run an in-process tool's executor and receipt its outcome by ``mint`` (``None``: unreceipted)."""
    outcome = await run(arguments)
    if isinstance(outcome, NotRun):
        return outcome.outcome
    if mint is None:
        return outcome
    if mint.kind == "web":
        return await mint_web(scope, str(arguments.get("url", "")), outcome)
    if outcome.is_error and not mint.errors:
        return outcome
    return mint_result(scope, name, arguments, outcome, kind=mint.kind)


def mint_commit(scope: Scope, session: Any, before: str | None, outcome: ToolOutcome) -> ToolOutcome:
    """A submit that committed becomes a ``commit`` receipt the runtime writes from the session.

    The coding pipeline's outcome is evidence the unit may cite (human ruling 2026-09-25): the SHA,
    the tool, and that the gate and the co-lead review both passed — which is what a commit means
    (§9.9). Written from the session's own state, never from anything the model typed; a submit
    that did not commit mints nothing.
    """
    sha = getattr(session, "last_commit_sha", None)
    if sha is None or sha == before or not scope.minting:
        return outcome
    spec = getattr(session, "tool_spec", None)
    record = {
        "tool": getattr(spec, "proposed_tool_name", None), "commit_sha": sha,
        "branch": getattr(session, "branch", None), "gate_passed": True, "review_approved": True,
        "submissions_used": getattr(session, "submits_used", None),
        "submit_cap": getattr(session, "submit_cap", None),
    }
    # The brief the link was bound to, locked by the commit (C3): the receipt names the version the
    # co-lead reviewed, and the brief's own receipt is its parent.
    brief = getattr(session, "brief", None)
    parents: list[str] = []
    if brief is not None:
        handle = mint_brief(brief, scope.store, scope.source)
        record["toolspec"] = handle
        record["toolspec_sha256"] = getattr(session, "reviewed_spec_sha", None)
        parents = [handle] if handle else []
    minted = scope.store.mint(
        source=scope.source, kind="commit", produced_by="approve_edit",
        data=json.dumps(record, sort_keys=True), parents=parents,
    )
    return replace(outcome, text=f"[receipt {minted.handle}] (commit)\n{outcome.text}")


def mint_brief(brief: Any, store: Any | None, source: str | None) -> str | None:
    """A locked brief (``agents.react.BriefReport``), minted once as a receipt (C3): viewable by the
    run, never evidence."""
    if brief.receipt is None and store is not None and source:
        # A text the unit wrote, recorded as a dispatched brief is (`ReceiptStore.mint_input`):
        # kind "result", nothing ran, so no environment.
        brief.receipt = store.mint(
            source=source, kind="result", produced_by=TOOLSPEC_PRODUCER, data=brief.document(),
            env_default=False,
            caption=f"tool brief {brief.id} ({brief.value.proposed_tool_name}), version {brief.sha256[:8]}",
        ).handle
    return brief.receipt


async def guard_commit(scope: Scope, session: Any, run: Callable[[], Awaitable[ToolOutcome]]) -> ToolOutcome:
    """Run a coding-pipeline tool on ``session`` (``None``: no link open) and mint its commit, if any."""
    before = getattr(session, "last_commit_sha", None)
    outcome = await run()
    if session is None:
        return outcome
    return mint_commit(scope, session, before, outcome)


# ── papers ──────────────────────────────────────────────────────────────────────────────────


async def paper_receipt(
    store: Any, lookup: Any, pdf: Path, *, source: str, minter: Callable[..., Any],
    title: str | None = None, ids: Mapping[str, str] | None = None,
    metadata: Callable[[Path, str], Awaitable[tuple[str, dict[str, str]]]] | None = None,
) -> Any | None:
    """The paper receipt of a local PDF: the run's receipt of the same bytes from ANY source, else
    one minted under ``source`` (``minter``, ``sources.receipts.mint_paper_receipt``), admitted into
    the unit's ``lookup``; ``None`` when the file is no PDF. ``metadata(pdf, digest)`` gives a title
    and identifiers when the caller knows none."""
    from auto_research.provenance import sha256_file

    digest = await asyncio.to_thread(sha256_file, pdf)
    receipt = next((r for r in store.receipts(kind="paper") if r.source_sha256 == digest), None)
    if receipt is None:
        if title is None and metadata is not None:
            title, known_ids = await metadata(pdf, digest)
            ids = {**known_ids, **(ids or {})}
        receipt = await asyncio.to_thread(minter, store, pdf, source=source, title=title, ids=dict(ids or {}))
    if receipt is None:
        return None
    admit = getattr(lookup, "admit", None)
    if callable(admit):
        admit([receipt.handle])
    return receipt


# ── calls an execution backend runs ─────────────────────────────────────────────────────────


@dataclass
class Call:
    """One call as the guard prepared it, for the backend to run: ``args`` the arguments as recorded
    (what its receipts hash), ``sent`` the values the tool receives, ``shell_env`` the unit's shell
    environment (the builtin shell), ``route`` where the backend chose to run it."""

    entry: ToolEntry
    call_id: str
    context: dict[str, Any]
    args: dict[str, Any]
    sent: dict[str, Any]
    shell_env: Any = None
    route: Any = None


@dataclass(frozen=True)
class Stamps:
    """What the backend reports of where a call ran, stamped on its receipts: ``env`` the
    environment's fingerprint; ``env_default``: unstamped means the store's default environment;
    ``environment`` its name (shown with the result); ``commit`` the toolkit commit the code ran at
    (``...``: the backend does not know, the receipt reads ``toolkit_root``)."""

    env: str | None = None
    env_default: bool = True
    environment: str | None = None
    commit: Any = ...
    toolkit_root: Path | None = None


@dataclass(frozen=True)
class Finish:
    """The backend's part of the text the model reads: ``prefix`` after the receipt's header,
    ``suffix`` after the tool's own text; ``result`` its record of the call."""

    prefix: str = ""
    suffix: str = ""
    result: Any = None


class ToolBackend(Protocol):
    """The execution side of a guarded tool set: what runs a call, never what decides about it."""

    def tool_entry(self, name: str) -> ToolEntry: ...

    def refused(self, entry: ToolEntry, arguments: Mapping[str, Any]) -> ToolOutcome | None:
        """A reach refusal before anything is prepared (nothing runs, nothing is minted)."""

    async def shell_environment(self) -> tuple[Any | None, ToolOutcome | None]: ...

    async def route(self, entry: ToolEntry, args: Mapping[str, Any]) -> tuple[Any | None, str | None, bool]:
        """``(where it runs or None for the REPL's own, refusal text or None, untested)``."""

    async def run(self, call: Call) -> Mapping[str, Any]:
        """The tool's raw return (``stdout``, ``stderr``, ``exit_code``, ``figures``, ...)."""

    async def stamps(self, entry: ToolEntry, ran: bool) -> Stamps: ...

    def finish(self, call: Call, raw: Mapping[str, Any], figures: list, exit_code: int,
               elapsed: float) -> Finish: ...


async def hash_inputs(scope: Scope, args: Mapping[str, Any], outputs: Iterable[str] = ()) -> Any:
    """Hash the files and folders the call's arguments name, through the unit's opener
    (``scope.opener``), before it runs (``outputs``: the
    arguments that name no file the call reads: its ``output``-kind ones, which name where it
    writes, and its ``record``-kind ones, objects in a store recorded by the bracket)."""
    if not scope.minting:
        return None
    from auto_research.provenance.capture import inputs_before

    skip = {*FIGURE_PATH_ARGS, *outputs}
    return await asyncio.to_thread(partial(inputs_before, scope.store, args, cwd=scope.cwd, skip_keys=skip,
                                           opener=scope.opener))


async def bracket(
    scope: Scope, call: Callable[[], Awaitable[Any]], declared: Iterable[str] = (),
    given: Sequence[Mapping[str, str]] = (),
) -> tuple[Any, Any]:
    """``(raw, CallIO or None)``: run one call inside the unit's store bracket
    (``store.records.StoreRecords.bracket``: the version listing before and after, the access log,
    the runtime's hashes), or ``(ToolOutcome, None)`` when the store refuses the listing before the
    call, which then does not run; a store that does not answer raises ``StoreUnreachable``, a run
    incident. ``declared``: the stores the tool's manifest names in ``writes``;
    ``given``: its pinned record arguments. Without a store view the call runs alone."""
    if scope.records is None:
        return await call(), None
    from auto_research.store.records import StoreRecordError

    try:
        async with scope.records.bracket(declared, given) as io:
            raw = await call()
    except StoreRecordError as exc:
        return ToolOutcome(text=f"This call was not run: {exc}.", is_error=True), None
    return raw, io


async def guard_toolkit_call(
    backend: ToolBackend, name: str, arguments: Mapping[str, Any], scope: Scope,
) -> ToolOutcome:
    """One call the backend runs, guarded: prepared and validated, inputs hashed, bracketed,
    receipted. Every refusal before the run is an error outcome and mints nothing."""
    from auto_research.provenance.capture import parse_products, receipt_call
    from auto_research.sandbox.runner import PROTOCOL_KEYS, normalize_tool_raw, parse_tool_figures, tool_text

    entry = backend.tool_entry(name)
    if not entry.known:
        # A name the backend does not know: the harness's answer, before anything is prepared.
        return ToolOutcome(text=NO_SUCH_TOOL.format(name=name), is_error=True)
    # Off the loop: a backend may ask its unit's opener (a hung mount answers within its timeout).
    refused = await asyncio.to_thread(backend.refused, entry, arguments)
    if refused is not None:
        return refused
    # The call's id, allocated before it runs: it names the call's own products folder and is the
    # `call_id` on every receipt the call mints, so the two agree.
    call_id = uuid.uuid4().hex
    context, shell_env, refusal = await guard_inputs.call_context(
        entry, call_id, arguments, scope, shell=backend.shell_environment)
    if refusal is not None:
        return refusal
    args = resolve_call_args(arguments, context)
    call = Call(entry=entry, call_id=call_id, context=context, args=args, sent=args, shell_env=shell_env)

    untested = False  # set by a routed toolkit call (B3b)
    ran = False  # the backend ran the call: only then is it stamped with an environment
    parents: list[str] = []
    t0 = time.monotonic()
    state = None
    store_io = None  # what the call read and wrote in a store (the bracket)
    if entry.mcp:
        state = await hash_inputs(scope, args)
        # The shell server holds no store key (item S4), so a shell call is not bracketed; a
        # toolkit call's bracket would see anything a leaked key wrote meanwhile.
        raw = await backend.run(call)
    else:
        # The environment the call runs in (env plan B3b): the backend's choice, recorded with the
        # call, marked untested on its receipts, never sent to the tool.
        call.route, env_error, untested = await backend.route(entry, args)
        if env_error is not None:
            return ToolOutcome(text=env_error, is_error=True)
        sent = guard_inputs.sendable(entry, args)
        # The input validator (CLAUDE.md §9.3.9): each argument, as the model wrote it, arrives the
        # way its kind allows; then references become the values the unit's own receipts hold
        # (recorded as the call's parents) and each typed parameter's reason is set aside. `args`
        # keeps both: that is what the ledger rebuilds and the receipt hashes.
        sent, parents, ref_error = await asyncio.to_thread(guard_inputs.validated, entry, arguments, sent, scope)
        if ref_error is not None:
            return ToolOutcome(text=ref_error, is_error=True)
        call.sent = sent
        outputs = context.get("output_args") or {}
        if "products_dir" in context:
            problem = guard_inputs.made_products_dir(Path(scope.cwd), Path(context["products_dir"]))
            if problem is not None:
                return ToolOutcome(text=problem, is_error=True)
        kinds = guard_inputs.kinds_of(entry)
        located = await asyncio.to_thread(
            guard_inputs.store_location_problem, sent, [n for n, k in kinds.items() if k == "path"],
            scope.cwd, scope.records)
        if located is not None:
            return ToolOutcome(text=located, is_error=True)
        state = await hash_inputs(scope, sent, outputs=[*outputs, *(n for n, k in kinds.items() if k == "record")])
        raw, store_io = await bracket(scope, lambda: backend.run(call), declared=entry.writes,
                                      given=guard_inputs.pinned_records(args, kinds))
        if isinstance(raw, ToolOutcome):
            return raw
        ran = True
    elapsed = time.monotonic() - t0

    raw = normalize_tool_raw(raw)
    figures, figure_notes = parse_tool_figures(raw.get("figures"))
    products, product_notes = parse_products(raw.get("products")) if ran else ([], [])
    text, exit_code = tool_text(raw)
    header = ""
    provenance_notes: list[str] = []
    receipt_call_id = None
    if scope.minting:
        # The runtime's receipts, not the tool's word: figures come back carrying the hash of the
        # file on disk, and a figure whose file is absent is dropped here.
        stamps = await backend.stamps(entry, ran)
        from auto_research.provenance.inputs import flat_returns

        minted = await asyncio.to_thread(
            receipt_call, scope.store, source=scope.source, produced_by=entry.producer,
            args=args, text=text, failed=exit_code != 0, state=state, figures=figures,
            # What each value the tool returns is, as its manifest declares at the commit it ran at
            # (a shell call has no manifest: no roles), and the arguments its manifest's default filled.
            returns=None if entry.mcp else flat_returns(entry.returns),
            defaulted=[name for name in context.get("defaults") or {} if name not in arguments],
            cwd=scope.cwd, toolkit_root=stamps.toolkit_root, env=stamps.env,
            env_default=stamps.env_default, env_untested=untested, parents=parents,
            # What a toolkit tool returned beside its stdout: what a later `$ref` resolves.
            returned={k: v for k, v in raw.items() if k not in PROTOCOL_KEYS} if ran else None,
            call_id=call_id, products=products, opener=scope.opener,
            products_dir=Path(context["products_dir"]) if "products_dir" in context else None,
            **({"commit": stamps.commit} if stamps.commit is not ... else {}),
            **({"reads": store_io.reads, "writes": store_io.writes, "flags": store_io.flags,
                "carried": store_io.carried} if store_io is not None else {}),
        )
        figures = minted.figures
        provenance_notes = product_notes + list(minted.notes) + (store_io.notes if store_io else [])
        if store_io is not None:
            # The flags the call earned itself go on every product it made (the catalog's
            # product_flag; the runtime never promotes a flagged product); what it carried is
            # stamped only where the product's recipe inputs do not yield it through ancestry, so a
            # human clear upstream reaches the rest. A stamp that failed earlier is retried here.
            provenance_notes += await asyncio.to_thread(
                scope.records.stamp_flags, minted.result.writes, sorted(minted.own_flags),
                minted.result.handle, store_io.window, sorted(minted.result.flags))
        receipt_call_id = minted.result.call_id
        header = minted.header() + "\n"
        if store_io is not None and store_io.summary():
            header += store_io.summary() + "\n"
        if stamps.env is not None and stamps.environment is not None:
            # Which environment produced this result, visible where the result is read (B2a).
            header += (f"[ran in {stamps.environment} @ env:{stamps.env[:12]}"
                       + (", untested environment for this tool" if untested else "") + "]\n")
    done = backend.finish(call, raw, figures, exit_code, elapsed)
    text = header + done.prefix + text + done.suffix
    # Surface any dropped figures so the unit notices its plotter emitted a bad FigureRef (rather
    # than the figure silently vanishing) — never fatal (F4).
    if figure_notes:
        text += f"\n[figure capture: {len(figure_notes)} dropped] " + " | ".join(figure_notes)
    if provenance_notes:
        text += "\n[provenance] " + " | ".join(provenance_notes)
    return ToolOutcome(text=text, is_error=exit_code != 0, figures=figures, result=done.result,
                       call_context=context, receipt_call_id=receipt_call_id)


# ── the call's record: its ledger line and the unit's pins ───────────────────────────────────


def result_receipt(store: Any | None, call_id: str | None) -> str | None:
    """The handle of the text receipt a tool call minted for its output, when it minted one.

    Searched newest first: the call that just returned minted it, so the scan stops at once."""
    if store is None or not call_id:
        return None
    try:
        for receipt in reversed(store.receipts(kind="result")):
            if receipt.call_id == call_id:
                return receipt.handle
    except Exception:  # noqa: BLE001 — a missing handle leaves the result unindexed, nothing else
        return None
    return None


def paper_handle(store: Any | None, document: Any) -> str | None:
    """The paper receipt whose PDF ``document`` is (by its receipted hash), if any."""
    if store is None:
        return None
    try:
        for receipt in store.receipts(kind="paper"):
            if receipt.source_sha256 == document.sha256:
                return receipt.handle
    except Exception:  # noqa: BLE001 — a missing pin costs a pointer, not the turn
        return None
    return None


def grounds(store: Any | None, handle: str) -> bool:
    """Whether a receipt can back a number (``provenance.store.is_evidence``)."""
    try:
        from auto_research.provenance.store import is_evidence

        receipt = store.get(handle) if store is not None else None
        return bool(receipt is not None and is_evidence(receipt))
    except Exception:  # noqa: BLE001 — unknown reads as navigation, the safe side
        return False


@dataclass(frozen=True)
class CallRecord:
    """What one call leaves beyond its result text: ``receipt``, the handle of the text receipt it
    minted for its output (its result part's and its history part's ``result_receipt``);
    ``ledger``, the entries its ``tool_result`` line gains (``call_context``, ``call_id``: with the
    ``tool_call`` line's arguments they rebuild the call, ``provenance.calls``); ``pins``, the
    receipts it produced, ``(tool, handle, grounds)``, its output's and each paper it opened."""

    receipt: str | None
    ledger: dict[str, Any]
    pins: tuple[tuple[str, str, bool], ...]


def call_record(store: Any | None, name: str, outcome: ToolOutcome,
                pinned: Iterable[tuple[str, str, bool]] = ()) -> CallRecord:
    """The :class:`CallRecord` of ``name``'s ``outcome`` in the unit's receipt ``store``; a paper
    already in ``pinned`` (the unit's pins so far) is not pinned again."""
    handle = result_receipt(store, outcome.receipt_call_id)
    pins: list[tuple[str, str, bool]] = []
    if handle:
        pins.append((name, handle, grounds(store, handle)))
    seen = [*pinned, *pins]
    for doc in outcome.documents:  # a paper's receipt is pinned like an output's
        paper = paper_handle(store, doc)
        if paper and all(entry[1] != paper for entry in seen):
            pins.append((name, paper, grounds(store, paper)))
            seen.append(pins[-1])
    ledger: dict[str, Any] = {}
    if outcome.call_context is not None:
        ledger["call_context"] = outcome.call_context
    if outcome.receipt_call_id is not None:
        ledger["call_id"] = outcome.receipt_call_id
    result = outcome.result
    if result is not None and result.exit_code != 0 and result.stderr:
        # A failed call's text (and its receipt) holds its stderr: its own stdout is kept here, the one
        # part of its ``ToolResult`` stored nowhere else (step 5 R2d, ``roles.recorded_tool_results``).
        ledger["stdout"] = result.stdout
    return CallRecord(receipt=handle, ledger=ledger, pins=tuple(pins))


__all__ = [
    "NO_SUCH_TOOL", "TOOLSPEC_PRODUCER", "Call", "CallRecord", "Finish", "Mint", "NotRun", "Stamps",
    "ToolBackend", "bracket", "call_record", "grounds", "guard_call", "guard_commit",
    "guard_toolkit_call", "hash_inputs", "mint_brief", "mint_commit", "mint_page", "mint_result",
    "mint_web", "paper_handle", "paper_receipt", "result_receipt",
]
