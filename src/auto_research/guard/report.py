"""The report tool set: ``write_report``, ``edit_report`` and ``turn_end`` as harness ``Tool``s, and
the lock an accepted ``turn_end`` sets (CLAUDE.md §2b, §9.3.1, §9.8; Phase 3 step 1, B1).

Before B1 each provider declared and dispatched these three tools itself (``SandboxToolProvider``,
``ReadOnlyToolProvider``, the librarian's own copy). Now no provider declares one: the report tool
set is composed beside the provider's tools (:func:`compose`, called by ``loop_hooks.tool_set``), in
the place the provider declared them, so every definition, its key order and the list's order are
what the model was sent before (``tools_sha256`` unchanged).

What the tools act on is a :class:`ReportSurface`: the edit pair's definitions and executor, the
unit's validator (``turn_end`` is declared only with one), its warnings and its lock. The surfaces
of today's three report-writing providers are read live by :func:`surface_of` until the unit
definitions attach validators by name (step 1, C1). The librarian keeps its own editor, validator
and lock behind the same surface: its report document, notes and refusals differ from the shared
editor's (``guard/DOCS.md``).

The executors moved here from ``agents/react.py`` (``execute_turn_end``, ``execute_edit_report``,
``execute_write_report``, ``lock_turn_reports``), which re-exports them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from auto_research.agents.react import (
    AUTHOR_CHAIN_TOOL,
    CATALOG_QUERY_TOOL,
    EDIT_REPORT_TOOL,
    FILE_EDIT_TOOL,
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
    _figure_problems,
    _is_figured,
    _referenced_figure_numbers,
    _report_values,
    _shape_notes_for,
    edit_report_tool_def,
    mint_brief,
    report_document,
    report_provenance_problems,
    report_warnings,
    resolve_figure_citations,
    turn_brief_problems,
    turn_end_tool_def,
    worker_report_problems,
    write_report_tool_def,
)
from auto_research.agents.report_edit import WRITE_REPORT_TOOL, change, reply_lines
from auto_research.guard.turn import TurnState
from auto_research.harness.tools import ToolOutcome, ToolSet
from auto_research.schemas import FigureCitation

#: The report tools' names, the same for every unit.
REPORT_TOOLS: frozenset[str] = frozenset({EDIT_REPORT_TOOL, WRITE_REPORT_TOOL, TURN_END_TOOL})

#: An edit executor: the model's arguments and the tool's name (``edit_report``/``write_report``).
Edit = Callable[[Mapping[str, Any], str], Awaitable[ToolOutcome]]
#: A unit's validator: the turn's problems, empty when ``turn_end`` may accept.
Validator = Callable[[], list[str]]


# ── the executors ────────────────────────────────────────────────────────────────────────────


async def execute_turn_end(
    validator: Callable[[], list[str]] | None,
    arguments: Mapping[str, Any],
    warnings: Callable[[], list[str]] | None = None,
    lock: Callable[[], None] | None = None,
    turn: TurnState | None = None,
) -> ToolOutcome:
    """Accept the turn, or reject it naming exactly what is missing (F5c).

    ``validator`` returns the problems with the role's current material; empty means acceptable.
    A rejection is an ``is_error`` outcome, which the loop treats as a correction rather than a
    finish, so the model keeps its tools and its context.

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
    problems = list(validator() if validator is not None else [])
    notes = list(warnings() if warnings is not None else [])
    if problems:
        return ToolOutcome(
            text=(
                "Your turn cannot be ended yet:\n"
                + "\n".join(f"  - {p}" for p in problems)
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
    figured = _is_figured(workspace.report_model)
    blocks = _blocks(workspace)
    result = change(_report_values(workspace, workspace.written_report), blocks, tool, arguments)
    problems = list(result.problems)
    fields = dict(result.values)
    if not problems and figured:
        problems.extend(_figure_problems(workspace, fields.get("cited_figures") or []))
        if not problems:
            cited = [FigureCitation.model_validate(c) for c in fields.get("cited_figures") or []]
            figures, _ = resolve_figure_citations(cited, workspace.catalog)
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
    if problems:
        return ToolOutcome(
            text=(
                f"{tool}: nothing changed.\n"
                + "\n".join(f"  - {p}" for p in problems)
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
    # The same check turn_end runs, reported here as a note while the draft is still being
    # written, so the fix happens now rather than as a refusal at the end.
    provenance = report_provenance_problems(workspace, report)
    if provenance:
        lines.append("Provenance — turn_end will refuse until these are fixed:")
        lines.extend(f"  - {problem}" for problem in provenance)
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
    """``turn_end`` accepted (ruling Q3): every report of the turn is locked, each brief minted."""
    if workspace is None:
        return
    workspace.locked = True
    for brief in workspace.briefs.values():
        brief.lock("turn_end")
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
    tool of ``precedes``; ``turn_end`` goes after the edit pair, past a leading tool of
    ``end_after`` (the reviewer's ``file_edit``). A provider tool that sits on neither side as named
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
    end_after: frozenset[str] = frozenset()


def _place(defs: list[dict], surface: ReportSurface) -> tuple[int, int]:
    """``(i, j)``: the edit pair goes before ``defs[i]`` and ``turn_end`` before ``defs[j]``
    (``len(defs)`` is the end). Raises ``RuntimeError`` when the provider's tools around the place do
    not match what ``surface`` names."""
    names = [d.get("name") for d in defs]
    after = surface.precedes | surface.end_after
    i = next((k for k, name in enumerate(names) if name in after), len(names))
    stray = [name for name in names[i:] if name not in after]
    if i > 0 and names[i - 1] not in surface.follows:
        stray.insert(0, names[i - 1])
    if stray:
        raise RuntimeError(
            f"the report tools' place among the provider's tools is not named for {', '.join(stray)}: "
            "add each to its report surface's follows or precedes (guard.report)"
        )
    j = i
    while j < len(names) and names[j] in surface.end_after:
        j += 1
    return i, j


def _extra_names(provider: Any) -> frozenset[str]:
    return frozenset(definition.get("name")
                     for definition, _ in getattr(provider, "extra_tools", ()) or ())


def _workspace_definitions(workspace: ReportWorkspace, briefs: bool = False) -> Callable[[], tuple[dict, dict]]:
    surface = (workspace.prose_fields, workspace.status_values, workspace.report_model,
               workspace.edit_description)
    return lambda: (edit_report_tool_def(*surface, briefs=briefs),
                    write_report_tool_def(*surface, briefs=briefs))


def _workspace_edit(workspace: ReportWorkspace) -> Edit:
    async def edit(arguments: Mapping[str, Any], tool: str) -> ToolOutcome:
        return await execute_edit_report(workspace, arguments, tool)
    return edit


#: The worker's own tools the report tools follow: its read, then its web tools when it has them
#: (its toolkit tools come first, and precede these).
_WORKER_FOLLOWS = frozenset({READ_FILE_TOOL, WEB_SEARCH_TOOL, WEB_FETCH_TOOL})
#: The reviewer's and the lead's own tools before the report tools: every tool
#: `ReadOnlyToolProvider` declares, bar `file_edit` and the extra tools.
_READ_ONLY_FOLLOWS = frozenset({
    READ_FILE_TOOL, "list_dir", "text_search", "open_paper", WEB_SEARCH_TOOL, WEB_FETCH_TOOL,
    CATALOG_QUERY_TOOL, WAIT_FOR_REPLY_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, AUTHOR_CHAIN_TOOL,
})
#: The librarian's own tools, every one before the report tools.
_LIBRARIAN_FOLLOWS = frozenset({"search_literature", "read_paper", "web_fetch", "text_search"})


def _worker_surface(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The analyst worker's: declared with its report workspace, validated by ``validator`` (its
    unit's chain) or else ``worker_report_problems``, placed after its read and web tools and before
    its environment tools and its extra tools."""
    workspace = getattr(provider, "report_workspace", None)
    if workspace is None:
        return None
    return ReportSurface(
        definitions=_workspace_definitions(workspace),
        edit=_workspace_edit(workspace),
        validator=validator or (lambda: worker_report_problems(workspace)),
        warnings=lambda: report_warnings(workspace),
        lock=lambda: lock_turn_reports(workspace),
        follows=_WORKER_FOLLOWS,
        precedes=frozenset({LIST_ENV_TOOL, USE_ENV_TOOL}) | _extra_names(provider),
    )


def _read_only_surface(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The reviewer's and the analyst lead's: the edit pair with a report workspace (the lead's
    briefs while its cycle authors), ``turn_end`` with a validator, every brief of the turn locked
    and minted with the role's own report. The validator is ``validator`` (the unit's chain, which
    names the briefs' check), else the provider's ``turn_end_validator`` followed by every brief's
    check (ruling Q3). The edit pair sits before ``file_edit`` and the extra tools, ``turn_end``
    after ``file_edit``."""
    workspace = getattr(provider, "report_workspace", None)
    own = getattr(provider, "turn_end_validator", None)
    if validator is None and own is not None:
        # Every report of the turn is validated (ruling Q3): the role's own, then each brief.
        def validator() -> list[str]:
            return [*own(), *turn_brief_problems(workspace)]
    if workspace is None and validator is None:
        return None
    cycle = getattr(provider, "cycle", None)
    briefs = cycle is not None and cycle.authoring_enabled
    return ReportSurface(
        definitions=_workspace_definitions(workspace, briefs) if workspace is not None else None,
        edit=_workspace_edit(workspace) if workspace is not None else None,
        validator=validator,
        warnings=lambda: report_warnings(workspace),
        lock=lambda: lock_turn_reports(
            workspace, getattr(provider, "receipts", None), getattr(provider, "receipt_source", None)),
        follows=_READ_ONLY_FOLLOWS,
        precedes=_extra_names(provider),
        end_after=frozenset({FILE_EDIT_TOOL}),
    )


def _librarian_surface(provider: Any, validator: Validator | None = None) -> ReportSurface:
    """The librarian's own editor and lock, served through the shared tools, validated by
    ``validator`` (its unit's chain) or else its own ``turn_problems``; declared after all of its own
    tools."""
    from auto_research.agents.librarian_tools import _report_tool_defs

    async def edit(arguments: Mapping[str, Any], tool: str) -> ToolOutcome:
        return provider._edit_report(arguments, tool)

    return ReportSurface(
        definitions=_report_tool_defs, edit=edit, validator=validator or provider.turn_problems,
        warnings=provider._warnings, lock=provider._lock, follows=_LIBRARIAN_FOLLOWS,
    )


def surface_of(provider: Any, validator: Validator | None = None) -> ReportSurface | None:
    """The report surface ``provider``'s unit writes on now, or ``None`` when it writes no report
    (the co-lead, the status monitor, the lead's authoring loop, any other provider).

    ``validator`` is the unit's validator chain (its definition's, ``units.unit.Unit.validate``):
    given, it replaces the one the provider kind supplies, and a read-only provider's surface is
    built with it even before a report workspace exists."""
    from auto_research.agents.librarian_tools import LibrarianToolProvider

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
    if isinstance(provider, LibrarianToolProvider):
        record = provider.report_path
        if provider.written_report is not None:
            copies.append((f"{record.stem}.txt", render(
                provider._values(provider.written_report), LIBRARIAN_BLOCKS)))
    else:
        workspace = getattr(provider, "report_workspace", None)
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
        try:
            write_report_copies(provider)
        except OSError:  # a copy that cannot be written costs the copy, never the call
            pass
    return outcome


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
    "COPY_AFTER", "REPORT_TOOLS", "write_report_copies", "TURN_END_UNAVAILABLE", "ReportSurface", "compose", "execute_edit_report",
    "execute_turn_end", "execute_write_report", "lock_turn_reports", "surface_of",
]
