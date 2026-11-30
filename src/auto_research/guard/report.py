"""The report tool set: ``write_report``, ``edit_report`` and ``turn_end`` as harness ``Tool``s, and
the lock an accepted ``turn_end`` sets (CLAUDE.md §2b, §9.3.1, §9.8; Phase 3 step 1, B1).

Before B1 each provider declared and dispatched these three tools itself (``SandboxToolProvider``,
``ReadOnlyToolProvider``, the librarian's own copy). Now no provider declares one: the report tool
set is composed beside the provider's tools (:func:`compose`, called by ``loop_hooks.tool_set``), in
the place the provider declared them, so every definition, its key order and the list's order are
what the model was sent before (``tools_sha256`` unchanged).

What the tools act on is a :class:`ReportSurface`: the edit pair's definitions and executor, the
unit's validator (``turn_end`` is declared only with one), its warnings and its lock. The surfaces
of today's three report-writing providers are read live by :func:`surface_of`; a unit's validator
runs every report of its turn through its class's jobs (``guard.jobs``, row RC0). The librarian keeps its own editor, validator
and lock behind the same surface: its report document, notes and refusals differ from the shared
editor's (``guard/DOCS.md``).

The executors moved here from ``agents/react.py`` (``execute_turn_end``, ``execute_edit_report``,
``execute_write_report``, ``lock_turn_reports``), which re-exports them.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from auto_research.agents.react import (
    AUTHOR_CHAIN_TOOL,
    CATALOG_QUERY_TOOL,
    EDIT_REPORT_TOOL,
    LIST_ENV_TOOL,
    READ_FILE_TOOL,
    RESPOND_TO_REVIEW_TOOL,
    SUBMIT_TOOL,
    WAIT_FOR_REPLY_TOOL,
    WEB_FETCH_TOOL,
    WEB_SEARCH_TOOL,
    RESULT_REPORT,
    TURN_END_TOOL,
    USE_ENV_TOOL,
    ReadOnlyToolProvider,
    ReportWorkspace,
    SandboxToolProvider,
    _blocks,
    _draft_outline,
    _edit_brief,
    _is_figured,
    _referenced_figure_numbers,
    _report_values,
    _shape_notes_for,
    edit_report_tool_def,
    mint_brief,
    report_document,
    report_warnings,
    resolve_figure_citations,
    turn_end_tool_def,
    write_report_tool_def,
)
from auto_research.agents.report_edit import WRITE_REPORT_TOOL, change, reply_lines
from auto_research.guard.jobs import Problem, grouped
from auto_research.guard.turn import CALL, TurnState
from auto_research.harness.tools import ToolOutcome, ToolSet
from auto_research.schemas import FigureCitation

#: The report tools' names, the same for every unit.
REPORT_TOOLS: frozenset[str] = frozenset({EDIT_REPORT_TOOL, WRITE_REPORT_TOOL, TURN_END_TOOL})

#: An edit executor: the model's arguments and the tool's name (``edit_report``/``write_report``).
Edit = Callable[[Mapping[str, Any], str], Awaitable[ToolOutcome]]
#: A unit's validator: the turn's problems (``guard.jobs.Problem``, each on its report and job; a plain
#: text is listed unheaded), empty when ``turn_end`` may accept; or an awaitable of them (a unit's
#: jobs, those doing I/O run off the event loop).
Validator = Callable[[], list[Any]]


# ── the executors ────────────────────────────────────────────────────────────────────────────


async def execute_turn_end(
    validator: Validator | None,
    arguments: Mapping[str, Any],
    warnings: Callable[[], list[str]] | None = None,
    lock: Callable[[], None] | None = None,
    turn: TurnState | None = None,
) -> ToolOutcome:
    """Accept the turn, or reject it naming exactly what is missing (F5c).

    ``validator`` returns the problems with the role's current material, each listed under its
    report and job (``guard.jobs.grouped``, row RC0); empty means acceptable. A rejection is an
    ``is_error`` outcome, which the loop treats as a correction rather than a finish, so the model
    keeps its tools and its context.

    **Free by ruling** (2026-09-09): the *editing* burns tool budget, so the loop is bounded by
    the work rather than by the validation. Residual, recorded rather than guarded: a model that
    calls this repeatedly without editing anything spins for free, bounded only by
    ``react_loop_absolute_cap``. The rejection always names a reason, which is what makes that
    unlikely for a cooperating model.

    ``warnings`` (ruling 2026-10-18) are shown and never refuse: beside the problems on a
    rejection, and after "Turn ended." on an accepted turn, which files the report as it stands.
    ``lock`` runs once the turn is accepted: it locks every report of the turn (ruling Q3, C3).
    ``turn`` is the guard's record of the unit's turn (``guard.turn``, T1): the acceptance is
    recorded there, the lock run by it in the same step, and the exit rules read it
    (``guard.exit``).
    """
    found = validator() if validator is not None else []
    if inspect.isawaitable(found):
        found = await found  # a unit's jobs, those doing I/O off the event loop (row RC0)
    problems = list(found)
    notes = list(warnings() if warnings is not None else [])
    if problems:
        return ToolOutcome(
            text=(
                "Your turn cannot be ended yet:\n"
                + "\n".join(grouped(problems))
                + "\nFix these with your tools, then call turn_end again."
                + "".join(f"\nAlso noted (a warning; turn_end files the report with it): {w}" for w in notes)
            ),
            is_error=True,
        )
    if turn is not None:
        turn.accept(TURN_END_TOOL, arguments, lock)
    elif lock is not None:
        lock()
    summary = str(arguments.get("summary") or "").strip()
    text = f"Turn ended. {summary}".strip()
    if notes:
        text += "\nYour report is filed as it stands. Note for your next report: " + " ".join(notes)
    return ToolOutcome(text=text)


async def execute_edit_report(
    workspace: ReportWorkspace | None, arguments: Mapping[str, Any], tool: str = EDIT_REPORT_TOOL,
) -> ToolOutcome:
    """Apply one ``edit_report`` (Edit) or ``write_report`` (Write) to the draft and persist it.

    The single disciplined write path: the agent never touches disk. A7 (human rulings 2026-10-18):
    the draft is one text document (``report_edit``); a call that does not apply — old_string
    missing or not unique, a document that does not parse, an unknown figure, a draft that does not
    validate — is refused with the reason and nothing changes. The reply shows the changed lines
    with their context and a one-line outline. Notes on a saved draft: findings empty where turn_end
    requires them, the summary longer than the findings (ruling A2), provenance, unplaced catalog
    figures and prose that refers to a figure the report does not place.
    """
    if workspace is None:
        return ToolOutcome(text=f"{tool} is not available for this role.", is_error=True)
    if str(arguments.get("report") or RESULT_REPORT) != RESULT_REPORT:
        return _edit_brief(workspace, arguments, tool)
    if workspace.locked:
        return ToolOutcome(
            text=f"{tool}: your report is filed and locked by turn_end; it stands as filed.",
            is_error=True,
        )
    from auto_research.agents.report_jobs import preview_problems, report_label, write_problems

    figured = _is_figured(workspace.report_model)
    blocks = _blocks(workspace)
    result = change(_report_values(workspace, workspace.written_report), blocks, tool, arguments)
    problems = list(result.problems)
    fields = dict(result.values)
    if not problems and figured:
        cited = [FigureCitation.model_validate(c) for c in fields.get("cited_figures") or []]
        figures, _ = resolve_figure_citations(cited, workspace.catalog)  # an unknown line: the job's
        fields["figures"] = [f.model_dump(mode="json") for f in figures]
    status = fields.get("status")
    if not problems and status is not None and status not in workspace.status_values:
        # The surface, not the type, is what keeps `needs_human` the lead's (A3).
        problems.append(
            f"# status reads {status!r}; this report's status is one of "
            f"{', '.join(workspace.status_values)}."
        )
    report = None
    if not problems:
        try:
            report = workspace.report_model.model_validate(fields)
        except Exception as exc:  # noqa: BLE001 — off-schema draft → name it and keep the last one
            problems.append(f"the draft does not validate: {exc}")
    # The document parsed (job parse, the editor's own); then the class's jobs at a write (RC0).
    label = report_label(workspace.report_class)  # ``answer`` for a job's answer (row RC2)
    found: list[Problem] = [Problem(label, "parse", p) for p in problems]
    if report is not None:
        found = write_problems(workspace.report_class, label, report, workspace)
    if found:
        return ToolOutcome(
            text=(
                f"{tool}: nothing changed.\n"
                + "\n".join(grouped(found))
                + "\n" + _draft_outline(workspace, workspace.written_report)
                # The draft as stored, text only: what the next old_string is copied from (B18).
                + "\nThe draft on file reads:\n" + report_document(workspace).rstrip("\n")
            ),
            is_error=True,
        )
    workspace.report_path.parent.mkdir(parents=True, exist_ok=True)
    workspace.report_path.write_text(report.model_dump_json() + "\n", encoding="utf-8")
    workspace.written_report = report

    # The reply shows the draft as stored and rendered: what the next old_string is copied from.
    lines = reply_lines(tool, result, report_document(workspace, report))
    lines.append(_draft_outline(workspace, report))
    if figured:
        lines.extend(_shape_notes_for(workspace, report))
    # The jobs turn_end runs on what a report cites (resolve, evidence), reported here as a note
    # while the draft is still being written, so the fix happens now rather than as a refusal.
    ahead = preview_problems(workspace.report_class, label, report, workspace)
    if ahead:
        lines.append("turn_end will refuse until these are fixed:")
        lines.extend(grouped(ahead))
    if not figured:
        return ToolOutcome(text="\n".join(lines))
    placed = {(str(f.path), f.sha256) for f in report.figures}
    unplaced = [
        f"[{src}:{i}] {fig.caption[:50]}"
        for src, figs in workspace.catalog.items()
        for i, fig in enumerate(figs, 1)
        if (str(fig.path), fig.sha256) not in placed
    ]
    if unplaced:
        lines.append(
            "Catalog figures not placed (add a '- [source:index]' line under # figures to place "
            "one): " + ", ".join(unplaced)
        )
    # Figure-reference guard: prose that refers to a figure the report does not place (§13).
    referenced = _referenced_figure_numbers(
        getattr(report, "summary", None),
        *(getattr(report, "findings", None) or []),
        getattr(report, "uncertainty", None),
    )
    n_placed = len(report.figures)
    if referenced and (n_placed == 0 or max(referenced) > n_placed):
        catalog_has = any(figs for figs in workspace.catalog.values())
        lines.append(
            f"Note: your report refers to Figure(s) {sorted(referenced)} and places {n_placed}. "
            "To show them, add their lines under # figures"
            + (
                " — each figure's label is where the figure first appeared to you."
                if catalog_has
                else " (your catalog holds no figures yet)."
            )
        )
    return ToolOutcome(text="\n".join(lines))


async def execute_write_report(
    workspace: ReportWorkspace | None, arguments: Mapping[str, Any]
) -> ToolOutcome:
    """``write_report``: replace the whole draft document (A7)."""
    return await execute_edit_report(workspace, arguments, WRITE_REPORT_TOOL)


def lock_turn_reports(workspace: ReportWorkspace | None, store: Any | None = None,
                      source: str | None = None) -> None:
    """``turn_end`` accepted (ruling Q3): every report of the turn is locked, each tool brief minted
    (a brief type that is ``receipted``; the other briefs are recorded by their saved versions, ruling
    BR Q1)."""
    if workspace is None:
        return
    workspace.locked = True
    for brief in workspace.briefs.values():
        brief.lock("turn_end")
        if brief.type.receipted:
            mint_brief(brief, store, source)


# ── the surface the tools act on ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ReportSurface:
    """What one unit's report tools act on, read at each view and at each call.

    ``definitions`` builds the ``(edit_report, write_report)`` definitions and ``edit`` runs either
    one; with ``definitions`` ``None`` the pair is not declared. ``validator`` returns the turn's
    problems; with it ``None`` ``turn_end`` is not declared. ``warnings`` never refuse; ``lock`` runs
    once ``turn_end`` is accepted.

    The placement among the provider's own definitions, where the provider declared the report
    tools before B1, is named by the provider's tools on each side: the edit pair goes right after
    a tool of ``follows`` (first when the provider declares none before it) and before the first
    tool of ``precedes``; ``turn_end`` goes right after the edit pair. A provider tool that sits on neither side as named
    is a wiring fault, raised at the view (:func:`_place`), so a new provider tool never moves the
    report tools silently.
    """

    definitions: Callable[[], tuple[dict, dict]] | None
    edit: Edit | None
    validator: Callable[[], list[str]] | None
    warnings: Callable[[], list[str]] | None = None
    lock: Callable[[], None] | None = None
    follows: frozenset[str] = frozenset()
    precedes: frozenset[str] = frozenset()


def _place(defs: list[dict], surface: ReportSurface) -> tuple[int, int]:
    """``(i, i)``: the edit pair and ``turn_end`` go before ``defs[i]`` (``len(defs)`` is the end).
    Raises ``RuntimeError`` when the provider's tools around the place do
    not match what ``surface`` names."""
    names = [d.get("name") for d in defs]
    after = surface.precedes
    i = next((k for k, name in enumerate(names) if name in after), len(names))
    stray = [name for name in names[i:] if name not in after]
    if i > 0 and names[i - 1] not in surface.follows:
        stray.insert(0, names[i - 1])
    if stray:
        raise RuntimeError(
            f"the report tools' place among the provider's tools is not named for {', '.join(stray)}: "
            "add each to its report surface's follows or precedes (guard.report)"
        )
    return i, i


def _extra_names(provider: Any) -> frozenset[str]:
    """The provider's extra tools the report tools precede: all but the coding pipeline's, which a
    read-only source declares before them (row K4)."""
    from auto_research.agents.react import CODING_PIPELINE_NAMES

    return frozenset(definition.get("name")
                     for definition, _ in getattr(provider, "extra_tools", ()) or ()) - CODING_PIPELINE_NAMES


def _workspace_definitions(workspace: ReportWorkspace, specs: bool = False) -> Callable[[], tuple[dict, dict]]:
    """The edit pair over ``workspace``: its report's blocks, the briefs its report kind writes
    (``brief_ids``), and the tool briefs ``author_chain`` files while the lead's cycle authors
    (``specs``)."""
    surface = (workspace.prose_fields, workspace.status_values, workspace.report_model,
               workspace.edit_description)
    return lambda: (edit_report_tool_def(*surface, briefs=workspace.brief_ids, specs=specs),
                    write_report_tool_def(*surface, briefs=workspace.brief_ids, specs=specs))


def _workspace_edit(workspace: ReportWorkspace) -> Edit:
    async def edit(arguments: Mapping[str, Any], tool: str) -> ToolOutcome:
        return await execute_edit_report(workspace, arguments, tool)
    return edit


#: The worker's own tools the report tools follow: its read, then its web tools when it has them
#: (its toolkit tools come first, and precede these).
_WORKER_FOLLOWS = frozenset({READ_FILE_TOOL, WEB_SEARCH_TOOL, WEB_FETCH_TOOL})
#: The reviewer's and the lead's own tools before the report tools: every tool
#: `ReadOnlyToolProvider` declares, bar the extra tools.
_READ_ONLY_FOLLOWS = frozenset({
    READ_FILE_TOOL, "list_dir", "text_search", "open_paper", WEB_SEARCH_TOOL, WEB_FETCH_TOOL,
    CATALOG_QUERY_TOOL, WAIT_FOR_REPLY_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, AUTHOR_CHAIN_TOOL,
})
#: The librarian's own tools, every one before the report tools.
_LIBRARIAN_FOLLOWS = frozenset({"search_literature", "read_paper", "web_fetch", "text_search"})


def _worker_surface(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The analyst worker's: declared with its report workspace, validated by ``validator`` (its
    unit's chain) or else its report class's jobs (``agents.report_jobs.turn_problems``), placed after
    its read and web tools and before its environment tools and its extra tools."""
    from auto_research.agents.report_jobs import turn_problems
    from auto_research.guard.jobs import UnitTurn

    workspace = getattr(provider, "report_workspace", None)
    if workspace is None:
        return None
    return ReportSurface(
        definitions=_workspace_definitions(workspace, _pipeline_declared(provider)),
        edit=_workspace_edit(workspace),
        validator=validator or (lambda: turn_problems(workspace.report_class, UnitTurn(report=workspace))),
        warnings=lambda: report_warnings(workspace),
        lock=lambda: lock_turn_reports(
            workspace, getattr(provider, "receipts", None), getattr(provider, "receipt_source", None)),
        follows=_WORKER_FOLLOWS,
        precedes=frozenset({LIST_ENV_TOOL, USE_ENV_TOOL}) | _all_extra_names(provider),
    )


def _all_extra_names(provider: Any) -> frozenset[str]:
    """Every extra tool's name, the coding pipeline's included: an executing provider declares its
    extra tools, a holder's pipeline tools among them (row K6), after its own."""
    return frozenset(definition.get("name") for definition, _ in getattr(provider, "extra_tools", ()) or ())


def _pipeline_declared(provider: Any) -> bool:
    """Whether ``provider``'s turn holds a declared coding pipeline, whose tool briefs are reports of
    the turn (row K4; any holder, row K6)."""
    pipeline = getattr(provider, "pipeline", None)
    return pipeline is not None and pipeline.declared()


async def _open_brief_problems(workspace: Any) -> list[Problem]:
    """Every open brief of ``workspace`` through its class's jobs at ``turn_end``."""
    from auto_research.agents.report_jobs import turn_problems
    from auto_research.guard.jobs import UnitTurn

    return [] if workspace is None else await turn_problems(None, UnitTurn(report=workspace))


def _read_only_surface(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The reviewer's and the analyst lead's: the edit pair with a report workspace (the lead's
    briefs while its cycle authors), ``turn_end`` with a validator, every brief of the turn locked
    and minted with the role's own report. The validator is ``validator`` (the unit's chain, which
    runs every report's jobs), else the provider's ``turn_end_validator`` (the co-lead's verdict, its
    own class's jobs, row RC0) followed by every open brief's jobs (ruling Q3). The edit pair and
    ``turn_end`` sit before the extra tools."""
    workspace = getattr(provider, "report_workspace", None)
    own = getattr(provider, "turn_end_validator", None)
    if validator is None and own is not None:
        # Every report of the turn is validated (ruling Q3): the provider's own, then each open brief.
        async def validator() -> list[Any]:
            found = own()
            if inspect.isawaitable(found):
                found = await found
            return [*found, *await _open_brief_problems(workspace)]
    if workspace is None and validator is None:
        return None
    # A holder's tool briefs are reports of its turn while its coding pipeline is declared (row K4).
    specs = _pipeline_declared(provider)
    return ReportSurface(
        definitions=_workspace_definitions(workspace, specs) if workspace is not None else None,
        edit=_workspace_edit(workspace) if workspace is not None else None,
        validator=validator,
        warnings=lambda: report_warnings(workspace),
        lock=lambda: lock_turn_reports(
            workspace, getattr(provider, "receipts", None), getattr(provider, "receipt_source", None)),
        follows=_READ_ONLY_FOLLOWS,
        precedes=_extra_names(provider),
    )


def _librarian_surface(provider: Any, validator: Validator | None = None) -> ReportSurface:
    """The librarian's own editor and lock, served through the shared tools, validated by
    ``validator`` (its unit's chain) or else its report class's jobs; declared after all of its own
    tools."""
    from auto_research.agents.librarian_tools import _report_tool_defs
    from auto_research.agents.report_jobs import turn_problems
    from auto_research.guard.jobs import UnitTurn

    async def edit(arguments: Mapping[str, Any], tool: str) -> ToolOutcome:
        return provider._edit_report(arguments, tool)

    return ReportSurface(
        definitions=_report_tool_defs, edit=edit,
        validator=validator or (lambda: turn_problems("literature_report", UnitTurn(report=provider))),
        warnings=provider._warnings, lock=provider._lock, follows=_LIBRARIAN_FOLLOWS,
    )


def _answer_surface(provider: Any, workspace: ReportWorkspace, validator: Validator | None) -> ReportSurface:
    """A job's answer (row RC2): the edit pair over its workspace, validated by ``validator`` (its unit's
    chain, which runs the ``answer`` class's jobs) or else the class's jobs, locked at ``turn_end``;
    placed where the provider's kind places its report tools."""
    from auto_research.agents.librarian_tools import LibrarianToolProvider
    from auto_research.agents.report_jobs import ANSWER_CLASS, turn_problems
    from auto_research.guard.jobs import UnitTurn

    if isinstance(provider, SandboxToolProvider):
        follows, precedes = _WORKER_FOLLOWS, frozenset({LIST_ENV_TOOL, USE_ENV_TOOL}) | _all_extra_names(provider)
    elif isinstance(provider, LibrarianToolProvider):
        follows, precedes = _LIBRARIAN_FOLLOWS, frozenset()
    else:
        follows, precedes = _READ_ONLY_FOLLOWS, _extra_names(provider)
    return ReportSurface(
        definitions=_workspace_definitions(workspace, _pipeline_declared(provider)),
        edit=_workspace_edit(workspace),
        validator=validator or (lambda: turn_problems(ANSWER_CLASS, UnitTurn(report=workspace))),
        warnings=lambda: [],
        # A holder's tool briefs filed in an answer turn are minted with it (row K6).
        lock=lambda: lock_turn_reports(
            workspace, getattr(provider, "receipts", None), getattr(provider, "receipt_source", None)),
        follows=follows,
        precedes=precedes,
    )


def report_holder(provider: Any) -> Any:
    """The report workspace a turn over ``provider`` writes: a job's answer (row RC2), else the
    provider's own report workspace; ``None`` for the librarian's own editor and a provider writing none."""
    return getattr(provider, "answer_workspace", None) or getattr(provider, "report_workspace", None)


def surface_of(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The report surface ``provider``'s unit writes on now, or ``None`` when it writes no report
    (the co-lead, the status monitor, the lead's authoring loop, any other provider).

    ``validator`` is the unit's validator chain (its definition's, ``units.unit.Unit.validate``):
    given, it replaces the one the provider kind supplies, and a read-only provider's surface is
    built with it even before a report workspace exists.

    A turn answering a job (row RC2) writes its answer: the provider's ``answer_workspace`` is served
    first, through the shared editor, whatever the provider's kind (:func:`_answer_surface`)."""
    from auto_research.agents.librarian_tools import LibrarianToolProvider

    answer = getattr(provider, "answer_workspace", None)
    if answer is not None:
        return _answer_surface(provider, answer, validator)
    if isinstance(provider, SandboxToolProvider):
        return _worker_surface(provider, validator)
    if isinstance(provider, ReadOnlyToolProvider):
        return _read_only_surface(provider, validator)
    if isinstance(provider, LibrarianToolProvider):
        return _librarian_surface(provider, validator)
    return None


# ── the tool set ─────────────────────────────────────────────────────────────────────────────


#: What ``turn_end`` answers when, at the moment it runs, its unit holds no validator: the turn
#: stays open (fail closed).
TURN_END_UNAVAILABLE = (
    "turn_end is not available for this role now: it ends a turn once a report validator is "
    "installed. Continue with your other tools."
)


def _composed_definitions(provider: Any, validator: Validator | None = None) -> list[dict]:
    """The provider's definitions with the report tools spliced in: one read of
    ``provider.tool_definitions()`` and of the surface per view."""
    defs = list(provider.tool_definitions())
    surface = surface_of(provider, validator)
    if surface is None:
        return defs
    i, j = _place(defs, surface)
    edits = list(surface.definitions()) if surface.definitions is not None else []
    end = [turn_end_tool_def()] if surface.validator is not None else []
    return [*defs[:i], *edits, *defs[i:j], *end, *defs[j:]]


#: The calls after which the report copies are written again: every write to a report of the turn
#: (its result or a brief), the chain that files briefs, the calls that close a link (a brief locks
#: and is minted at its commit or its link's end), and the turn's end (which locks them all).
COPY_AFTER = REPORT_TOOLS | {"author_chain", "submit_for_review", "respond_to_review"}


def write_report_copies(provider: Any) -> Path | None:
    """A plain-text copy of each report of the unit's turn (its result report and each brief, figures
    as their labels) in the ``reports`` folder of its own agent folder, where ``read_file`` reaches
    it (B5c, user ruling 2026-11-20); the JSONL record stays beside the ledger, out of reach. Written
    by the harness, never followed through a link: a folder or file that is a symbolic link is left
    as it is and nothing is written there. Returns the folder, or ``None`` with nothing to copy."""
    import os

    from auto_research.agents.librarian_tools import LIBRARIAN_BLOCKS, LibrarianToolProvider
    from auto_research.agents.report_edit import render
    from auto_research.sandbox.workspace import report_copy_dir

    copies: list[tuple[str, str]] = []
    if isinstance(provider, LibrarianToolProvider) and report_holder(provider) is None:
        record = provider.report_path
        if provider.written_report is not None:
            copies.append((f"{record.stem}.txt", render(
                provider._values(provider.written_report), LIBRARIAN_BLOCKS)))
    else:
        workspace = report_holder(provider)
        if workspace is None:
            return None
        record = workspace.report_path
        if workspace.written_report is not None:
            state = "filed and locked by turn_end" if workspace.locked else "a draft"
            copies.append((f"{record.stem}.txt", f"[Your report {record.stem}, {state}; the runtime "
                           "rewrites this copy at each write.]\n" + report_document(workspace)))
        for brief_id, brief in workspace.briefs.items():
            state = f"locked ({brief.locked_by})" if brief.locked_by else "open"
            receipt = f", receipt {brief.receipt}" if brief.receipt else ""
            copies.append((f"{record.stem}_brief_{brief_id}.txt",
                           f"[Brief {brief_id}, version {brief.sha256[:8]}, {state}{receipt}.]\n"
                           + brief.document()))
    if not copies:
        return None
    folder = report_copy_dir(record)
    if folder.is_symlink() or folder.parent.is_symlink():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    for stale in folder.glob(f"{record.stem}_brief_*.txt"):  # a brief withdrawn since its last copy
        if stale.name not in {name for name, _ in copies} and not stale.is_symlink():
            stale.unlink(missing_ok=True)
    for name, text in copies:
        try:
            fd = os.open(folder / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        except OSError:  # a link planted where the copy goes: left as it is
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")
    return folder


async def _composed_execute(provider: Any, name: str, arguments: Mapping[str, Any],
                            validator: Validator | None = None,
                            turn: TurnState | None = None) -> ToolOutcome:
    """One call: a report tool runs through the surface, read again now; every other name goes to
    the provider. After a write to a report of the turn (or a chain that filed briefs, or the turn's
    end), the plain-text copies are written again (:func:`write_report_copies`)."""
    outcome = await _composed_call(provider, name, arguments, validator, turn)
    if name in COPY_AFTER and not outcome.is_error:
        if turn is not None:
            save_versions(provider, turn)
        try:
            write_report_copies(provider)
        except OSError:  # a copy that cannot be written costs the copy, never the call
            pass
    return outcome


# ── report versions and their replay (step 5 R2b; design R1 §1, the door's row) ────────────────

#: The kind of the ledger line that commits a saved report version: ``<role>.<action>.report.saved``,
#: written by the door before the call's result (``guard.server.Door.dispatch``), data ``{turn,
#: call, target, version, sha256, file}`` and, for a brief, ``state``; a brief withdrawn by an empty
#: write, ``{turn, call, target, version: 0, withdrawn: true}``. A version file without its line was
#: never saved, for a resume.
REPORT_SAVED = "report.saved"
#: The kind of the ledger line that commits an accepted ``turn_end``: ``<role>.<action>.turn.accepted``
#: ``{turn, call, tool}``, written by the door after the acceptance's effects (the lock, the briefs'
#: receipts) and their version lines, before the call's result.
TURN_ACCEPTED = "turn.accepted"


def _brief_state(brief: Any, queue: list[str]) -> dict[str, Any]:
    """What a brief's version records beside its value: its lock, its receipt, whether it was
    stranded and whether its link is still queued."""
    return {"locked_by": brief.locked_by, "receipt": brief.receipt, "stranded": brief.stranded,
            "queued": brief.id in queue}


def _reports_now(provider: Any) -> list[tuple[str, Path, bytes, dict[str, Any] | None]]:
    """Each report of the unit's turn as it stands: ``(target, version base, JSON bytes, state)``;
    the base is the record's path without its suffix (a brief's: ``<record stem>_brief_<id>``), the
    state a brief's (:func:`_brief_state`), ``None`` for the result. Nothing for a provider whose
    unit writes no report (:func:`surface_of`)."""
    from auto_research.agents.librarian_tools import LibrarianToolProvider

    if surface_of(provider) is None:
        return []
    workspace = report_holder(provider)
    if isinstance(provider, LibrarianToolProvider) and workspace is None:
        report = provider.written_report
        return [] if report is None else [
            (RESULT_REPORT, provider.report_path.with_suffix(""), report.model_dump_json().encode(), None)]
    if workspace is None:
        return []
    base = workspace.report_path.with_suffix("")
    found = [] if workspace.written_report is None else [
        (RESULT_REPORT, base, workspace.written_report.model_dump_json().encode(), None)]
    queue = list(getattr(getattr(getattr(provider, "pipeline", None), "chain", None), "queue", None) or ())
    for brief_id, brief in workspace.briefs.items():
        found.append((brief_id, base.with_name(f"{base.name}_brief_{brief_id}"),
                      brief.value.model_dump_json().encode(), _brief_state(brief, queue)))
    return found


def _create_version(base: Path, data: bytes) -> tuple[int, Path]:
    """Write ``data`` as ``<base>.v<k>.json``, ``k`` one past the highest present (a file left by a
    crash before its line included), created once: ``O_EXCL`` never writes through an existing
    file or link (one turn saves serially, so a clash is a fault)."""
    import os
    import re

    pattern = re.compile(rf"{re.escape(base.name)}\.v(\d+)\.json")
    base.parent.mkdir(parents=True, exist_ok=True)
    present = [int(m.group(1)) for p in base.parent.iterdir() if (m := pattern.fullmatch(p.name))]
    version = max(present, default=0) + 1
    path = base.with_name(f"{base.name}.v{version}.json")
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644), "wb") as handle:
        handle.write(data)
    return version, path


def result_class(provider: Any) -> str | None:
    """The class of the result report a turn over ``provider`` files: its report holder's
    (``answer`` for a job's answer), ``literature_report`` for the librarian's own editor, ``None``
    for a provider writing none."""
    from auto_research.agents.librarian_tools import LibrarianToolProvider

    holder = report_holder(provider)
    if holder is not None:
        return getattr(holder, "report_class", None)
    return "literature_report" if isinstance(provider, LibrarianToolProvider) else None


def save_versions(provider: Any, turn: TurnState) -> None:
    """Save each report of the turn whose bytes or state changed since its last version this turn
    as a new create-once version file beside its record (the record itself stays the current copy
    every reader opens), and queue its ``report.saved`` line on ``turn.saved``, tagged with the call
    the door is running (``guard.turn.CALL``), for the door to write before that call's result."""
    import hashlib
    import json

    turn.report_class = result_class(provider) or turn.report_class
    now = _reports_now(provider)
    for target, base, data, state in now:
        sha = hashlib.sha256(data).hexdigest()
        key = json.dumps([sha, state], sort_keys=True)
        if turn.versions.get(target) == key:
            continue
        version, path = _create_version(base, data)
        turn.versions[target] = key
        entry = {"call": CALL.get(), "target": target, "version": version, "sha256": sha, "file": str(path)}
        turn.saved.append(entry if state is None else {**entry, "state": state})
    present = {target for target, *_ in now}
    for target in [t for t in turn.versions if t not in present and t != RESULT_REPORT]:
        # A brief withdrawn this turn (an empty write): recorded, so a resume does not restore it.
        del turn.versions[target]
        turn.saved.append({"call": CALL.get(), "target": target, "version": 0, "withdrawn": True})


def _rows_of(call: Any, rows: Any, kind: str) -> list[Mapping[str, Any]]:
    """The data of the ``<role>.<action>.<kind>`` lines ``call`` itself wrote (its instance, turn
    and call id)."""
    found = []
    for row in rows:
        data = row.get("data") or {}
        if (row.get("actor") == call.instance and str(row.get("event") or "").endswith("." + kind)
                and data.get("turn") == call.turn and data.get("call") == call.call_id):
            found.append(data)
    return found


def _interrupted_write(call: Any, rows: Any) -> str | None:
    """The report tools' own answer to an interrupted write (``guard.server.answer_interrupted``):
    when the call's own ``report.saved`` line is recorded, its change was saved and the restored
    draft is that version; otherwise the plain answer."""
    target = str(call.arguments.get("report") or RESULT_REPORT)
    saved = [d for d in _rows_of(call, rows, REPORT_SAVED) if d.get("target") == target]
    versions = [d.get("version") for d in saved]
    if not versions:
        return None
    if saved[-1].get("withdrawn"):
        return (f"{call.tool} was interrupted when the run stopped at {call.stopped_at}, after it withdrew "
                f"{target}: the turn holds no {target}. Write it again to file one.")
    return (f"{call.tool} was interrupted when the run stopped at {call.stopped_at}, after its change "
            f"was saved: {target} is version {versions[-1]}, and your draft on file reads as that "
            "version. Continue from it.")


def _interrupted_turn_end(call: Any, rows: Any) -> ToolOutcome | None:
    """``turn_end``'s own answer: when its ``turn.accepted`` line is recorded, the turn was filed
    (its reports locked, its briefs minted), answered as accepted; otherwise the plain answer."""
    if not _rows_of(call, rows, TURN_ACCEPTED):
        return None
    return ToolOutcome(text=f"turn_end was accepted before the run stopped at {call.stopped_at}: your "
                            "report is filed and stands as filed.")


def _register_interrupted_answers() -> None:
    from auto_research.guard.server import answer_interrupted

    for tool in (EDIT_REPORT_TOOL, WRITE_REPORT_TOOL):
        answer_interrupted(tool, _interrupted_write)
    answer_interrupted(TURN_END_TOOL, _interrupted_turn_end)


_register_interrupted_answers()


@dataclass(frozen=True)
class SavedVersion:
    """One saved report version, as its ``report.saved`` line names it (``state``: a brief's)."""

    target: str
    version: int
    sha256: str
    file: str
    state: Mapping[str, Any] | None = None

    def load(self) -> dict[str, Any]:
        """The version's report fields, read from its file and checked against the recorded hash
        (``ValueError`` when the file no longer holds what was saved)."""
        import hashlib
        import json

        data = Path(self.file).read_bytes()
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError(f"{self.file} no longer holds report version {self.version} of "
                             f"{self.target} as saved (sha256 {self.sha256[:12]})")
        return json.loads(data)


@dataclass
class TurnReports:
    """A turn's reports as the ledger holds them: the latest saved version of each target, in the
    order each target was first saved (the briefs' filing order), and whether the turn was filed
    (``filed``: its ``turn_end`` accepted, its reports locked)."""

    instance: str
    turn: str
    versions: dict[str, SavedVersion]
    filed: bool = False


def report_drafts(rows: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], TurnReports]:
    """Every turn's reports from the run's ledger rows (``monitor.events.read_rows``), keyed by
    ``(instance, turn id)``: the latest version per target its ``report.saved`` lines name, and
    ``filed`` when its ``turn.accepted`` line, or a ``turn_end`` result that is not an error, is
    recorded. Reads only; the resume sequence picks the unfinished turns and restores them
    (:func:`restore_reports`)."""
    turns: dict[tuple[str, str], TurnReports] = {}

    def turn_of(actor: str, turn_id: str) -> TurnReports:
        return turns.setdefault((actor, turn_id), TurnReports(actor, turn_id, {}))

    for row in rows:
        event, data, actor = str(row.get("event") or ""), row.get("data") or {}, row.get("actor")
        if not actor or not isinstance(data, Mapping):
            continue
        if event.endswith("." + REPORT_SAVED) and data.get("turn") and data.get("withdrawn"):
            turn_of(actor, str(data["turn"])).versions.pop(str(data["target"]), None)
        elif event.endswith("." + REPORT_SAVED) and data.get("turn"):
            target = str(data["target"])
            turn_of(actor, str(data["turn"])).versions[target] = SavedVersion(
                target, int(data["version"]), str(data["sha256"]), str(data["file"]), data.get("state"))
        elif event.endswith("." + TURN_ACCEPTED) and data.get("turn"):
            turn_of(actor, str(data["turn"])).filed = True
        elif (event.endswith(".tool_result") and data.get("tool") == TURN_END_TOOL
              and not data.get("is_error") and (data.get("history") or {}).get("turn")):
            turn_of(actor, str(data["history"]["turn"])).filed = True
    return turns


class RestoreError(ValueError):
    """A saved report the unit's report surface cannot take back (no workspace for it, a brief of
    a filed turn left unlocked): the ledger and the unit disagree, so the resume stops here."""


def restore_reports(provider: Any, reports: TurnReports, turn: TurnState | None = None) -> list[str]:
    """Put a turn's saved reports back on its unit's report surface, every target or
    :class:`RestoreError`: the result report (its record rewritten to that version); each brief
    re-created from its version as its type reads it (its value, lock, receipt handle and stranded flag as saved; no
    link is bound, a link in flight being reset at the incident) in filing order, and the cycle's
    queue as saved; a filed turn's result locked (its briefs were locked and minted by its
    ``turn_end`` and saved so). ``turn``, the resumed turn's state, learns the restored versions, so
    an unchanged report is not saved again. The text copies are written again. Returns the targets
    restored."""
    import json

    from auto_research.agents.librarian_tools import LibrarianToolProvider
    from auto_research.agents.react import BriefReport, brief_type
    from auto_research.schemas.literature import LiteratureReport

    workspace = report_holder(provider)
    librarian = isinstance(provider, LibrarianToolProvider) and workspace is None
    chain = getattr(getattr(provider, "pipeline", None), "chain", None)  # the holder's chain (row K4)
    restored: list[str] = []
    queued: list[str] = []
    for target, saved in reports.versions.items():
        fields = saved.load()
        record = None
        if target == RESULT_REPORT and librarian:
            report = provider.written_report = LiteratureReport.model_validate(fields)
            record = provider.report_path
        elif target == RESULT_REPORT and workspace is not None:
            report = workspace.written_report = workspace.report_model.model_validate(fields)
            record = workspace.report_path
        elif workspace is not None and saved.state is not None:
            state = saved.state
            if reports.filed and state.get("locked_by") is None:
                raise RestoreError(f"brief {target} of the filed turn {reports.turn} was saved unlocked")
            brief = BriefReport(id=target, value=brief_type(target).model.model_validate(fields),
                                locked_by=state.get("locked_by"), receipt=state.get("receipt"),
                                stranded=bool(state.get("stranded")))
            for briefs in {id(b): b for b in (workspace.briefs, getattr(chain, "briefs", None))
                           if b is not None}.values():
                briefs[target] = brief
            if state.get("queued"):
                queued.append(target)
        else:
            raise RestoreError(f"{type(provider).__name__} holds no report {target!r} of turn "
                               f"{reports.turn} to restore")
        if record is not None:  # the current copy agrees with the restored version
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(report.model_dump_json() + "\n", encoding="utf-8")
        if turn is not None:  # the key ``save_versions`` compares
            turn.versions[target] = json.dumps([saved.sha256, saved.state], sort_keys=True)
        restored.append(target)
    if chain is not None and queued:
        chain.queue[:] = queued
    if reports.filed:
        if librarian:
            provider._lock()
        elif workspace is not None:
            workspace.locked = True
    try:
        write_report_copies(provider)
    except OSError:
        pass
    return restored


async def _composed_call(provider: Any, name: str, arguments: Mapping[str, Any],
                         validator: Validator | None = None,
                         turn: TurnState | None = None) -> ToolOutcome:
    if name not in REPORT_TOOLS:
        return await provider.execute(name, arguments)
    # A report tool runs only through the report surface (§2b): with no surface or no
    # validator, turn_end keeps the turn open, whoever declared the name.
    surface = surface_of(provider, validator)
    if name == TURN_END_TOOL:
        if surface is None or surface.validator is None:
            return ToolOutcome(text=TURN_END_UNAVAILABLE, is_error=True)
        return await execute_turn_end(surface.validator, arguments, surface.warnings, surface.lock,
                                      turn=turn)
    if surface is None or surface.edit is None:
        return ToolOutcome(text=f"{name} is not available for this role.", is_error=True)
    return await surface.edit(arguments, name)


def compose(provider: Any, *, free: frozenset[str] = frozenset(),
            terminal: frozenset[str] = frozenset(), validator: Validator | None = None,
            turn: TurnState | None = None) -> ToolSet:
    """``provider``'s tools with its unit's report tool set composed in, live, each report tool in
    the place the provider declared it before B1 (:class:`ReportSurface`). ``free`` and
    ``terminal`` name the flagged tools, report tools included, as the loop's caller passes them
    (a unit's come from its definition, ``units.unit.Unit.run_turn``). ``validator`` is the unit's
    validator chain, which ``turn_end`` runs in place of the provider kind's (:func:`surface_of`). A
    provider whose unit writes no report (:func:`surface_of` ``None``) keeps its own definitions,
    and a report tool name it declares is refused (fail closed). ``turn`` (``guard.turn``) is the
    unit's turn: an accepted ``turn_end`` is recorded there (the loop's caller passes the state its
    exit hooks read, ``loop_hooks.role_hooks``)."""
    async def execute(name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        return await _composed_execute(provider, name, arguments, validator, turn)

    return ToolSet.live(lambda: _composed_definitions(provider, validator), execute, free=free,
                        terminal=terminal)


__all__ = [
    "COPY_AFTER", "REPORT_SAVED", "REPORT_TOOLS", "RestoreError", "TURN_ACCEPTED", "write_report_copies", "TURN_END_UNAVAILABLE", "ReportSurface",
    "SavedVersion", "TurnReports", "compose", "execute_edit_report", "execute_turn_end", "execute_write_report",
    "lock_turn_reports", "report_drafts", "restore_reports", "save_versions", "surface_of",
]
