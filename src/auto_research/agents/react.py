"""Tool providers and outcome types for the agent ReAct loop.

`AgentRole._react` ([roles.py](roles.py)) drives a provider-agnostic inner loop:
it calls the model with `tool_definitions()`, executes each returned call via
`execute(...)`, and feeds the results back so the model chains dependent calls to
completion. A `ToolProvider` is the uniform interface behind which each role's tool
surface lives — the analyst's science sandbox here (`SandboxToolProvider`); the
reviewer/lead read-only tools and the librarian's sources are added alongside.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import io
import json
import os
import subprocess
from functools import partial
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, get_args

from pydantic import ValidationError

from auto_research.agents.report_edit import (
    ANALYST_BLOCKS,
    ANSWER_BLOCKS,
    JOB_BLOCKS,
    REVIEWER_BLOCKS,
    TOOL_REQUEST_BLOCKS,
    TOOLSPEC_BLOCKS,
    WRITE_REPORT_TOOL,
    Block,
    blocks_for,
    change,
    edit_tool_def,
    layout,
    outline,
    parse as parse_document,
    render,
    reply_lines,
    write_tool_def,
)
from auto_research.provenance import check_report_fields
from auto_research.env import coder_wait_limits_s, tool_search_config


from auto_research.schemas import (
    AnalystToolRequest,
    AnswerReport,
    JobBrief,
    TaskBrief,
    AuthoringDecision,
    Dependency,
    MergeFlowResult,
    FigureCitation,
    FigureRef,
    FiguredReport,
    ProposedCheck,
    ToolArgument,
    ToolResult,
    ToolReturn,
    ToolSpec,
    ValidationDataset,
    document_from_file,
)
from auto_research.schemas.toolspec import BriefReturnRole


# Cap on distinct PDFs the reviewer may open in one ReAct loop. Each opened PDF is
# re-attached to every subsequent model call, so this bounds the re-sent token cost.
_OPEN_PAPER_CAP = 6


# read_file reads a file BY LINE RANGE (offset/limit), not head-only, so the reviewer/lead can
# page through long toolkit source rather than reading blind (F8). The line limit + per-line char
# cap bound what one call returns; "more" is fetched by re-calling with a higher offset.
_DEFAULT_LINE_LIMIT = 1000
_MAX_LINE_CHARS = 2000
#: The most characters one read returns, whatever the line window: a window stops at whole lines
#: before it (Claude Code's Read bounds a read the same way, by size, with "use offset and limit").
_MAX_WINDOW_CHARS = 100_000


# `ToolOutcome` lives in the harness (Phase 3 step 1, A1); re-exported so every import keeps working.
from auto_research.harness.loop import RunIncident  # noqa: E402
from auto_research.harness.tools import ToolOutcome  # noqa: E402


class ToolProvider(Protocol):
    """Uniform tool surface for the ReAct loop: describe tools, execute one."""

    def tool_definitions(self) -> list[dict]:
        """Provider-neutral ``{name, description, input_schema}`` definitions."""

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Execute the named tool with ``arguments`` and return its outcome."""


#: A role-specific tool plugged into a provider without editing it: ``(definition, executor)``.
#: The reviewer's and the librarian's own tools arrive this way (board 2026-09-24).
ExtraTool = tuple[dict, Callable[[Mapping[str, Any]], Awaitable[ToolOutcome]]]


async def _run_extra_tool(
    extra_tools: Sequence[ExtraTool], name: str, arguments: Mapping[str, Any]
) -> ToolOutcome | None:
    for definition, executor in extra_tools:
        if definition.get("name") == name:
            return await executor(arguments)
    return None


def _sandbox_env_fingerprint(sandbox: Any) -> str | None:
    """The fingerprint of the environment a worker's sandbox runs in, its lock written once.

    Stamped on every receipt of the sandbox's calls (env plan B1); ``None`` for a sandbox that does
    not name one (a test fake), which then takes the store's default.
    """
    environment = getattr(sandbox, "environment", None)
    if environment is None:
        return None
    if hasattr(sandbox, "call_stamp"):
        # The state the call ran in, fixed before it ran; None when its lock is not on disk.
        return sandbox.call_stamp
    environment = getattr(sandbox, "call_environment", None) or environment  # a routed call's
    if hasattr(sandbox, "booted_fingerprint"):
        return sandbox.booted_fingerprint if getattr(sandbox, "booted_lock_written", False) else None
    from auto_research.env import env_lock_dir
    from auto_research.sandbox.envs import fingerprint_and_lock

    try:
        return fingerprint_and_lock(environment, env_lock_dir())
    except Exception:  # noqa: BLE001 — an unreadable env leaves the receipt unstamped, never the call failed
        return None


LIST_ENV_TOOL = "list_env"
READ_FILE_TOOL = "read_file"


def list_env_tool_def() -> dict:
    """The environment listing a unit with an execution backend gets (env plan B2a)."""
    return {
        "name": LIST_ENV_TOOL,
        "description": (
            "List the software environments your tools run in. With no argument: each one's name, "
            "owner, Python version and fingerprint, which one your tools use (`active`) and which "
            "your shell uses (`shell`); `superseded` marks a build of an earlier definition kept in "
            "use, where a tool's result is flagged untested env. With `env`: its conda and pip packages, the external "
            "software it uses, and, for a human environment, the variables its activation sets. Use it to check a package or version before relying on it; the listing shows "
            "where to look and is not evidence."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "env": {
                    "type": "string",
                    "description": "An environment's name from the plain listing, to show its contents.",
                },
            },
        },
    }


def _available_environments(sandbox: Any) -> list:
    """The sandbox's own environment first, then every other one its catalogue lists."""
    own = getattr(sandbox, "environment", None)
    listing = getattr(sandbox, "environments", None)
    others = list(listing()) if callable(listing) else []
    return ([own] if own is not None else []) + [
        env for env in others if own is None or env.name != own.name
    ]


def execute_list_env(sandbox: Any, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Answer ``list_env`` from the sandbox's environment and its catalogue."""
    from auto_research.sandbox.envs import describe

    environment = getattr(sandbox, "environment", None)
    if environment is None:
        return ToolOutcome(text="No software environment is attached to your tools.", is_error=True)
    wanted = str(arguments.get("env") or "").strip()
    try:
        available = _available_environments(sandbox)
        shell = getattr(sandbox, "shell_environment", None) or environment.name
        if not wanted:
            rows = [
                {**describe(env), "active": env is environment, "shell": env.name == shell}
                for env in available
            ]
            return ToolOutcome(text=json.dumps({"environments": rows}, indent=1))
        match = next((env for env in available if env.name == wanted), None)
        if match is None:
            names = ", ".join(env.name for env in available)
            return ToolOutcome(text=f"No environment named {wanted!r}; available: {names}.", is_error=True)
        return ToolOutcome(text=json.dumps(describe(match, detail=True), indent=1))
    except Exception as exc:  # noqa: BLE001 — an unreadable environment is reported, never fatal
        return ToolOutcome(text=f"The environment could not be read: {exc}", is_error=True)


USE_ENV_TOOL = "use_env"


def use_env_tool_def() -> dict:
    """Point the unit's own shell at another environment, for a quick look (env plan B2b)."""
    return {
        "name": USE_ENV_TOOL,
        "description": (
            "Choose the software environment your shell (bash_exec) runs in, for a quick look: "
            "which version a package has, whether a module imports, what a command prints there. "
            "Name one from list_env; with no name, your shell returns to your tools' own "
            "environment. Your toolkit tools keep running in their own environment. What the "
            "shell shows is where you looked; a value your report rests on comes from a toolkit tool."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "env": {"type": "string", "description": "An environment's name from list_env."},
            },
        },
    }


def execute_use_env(sandbox: Any, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Set ``sandbox.shell_environment`` (``None`` = the sandbox's own) from the catalogue; the
    shell sources the chosen activation inside its jail."""
    environment = getattr(sandbox, "environment", None)
    if environment is None:
        return ToolOutcome(text="No software environment is attached to your tools.", is_error=True)
    wanted = str(arguments.get("env") or "").strip()
    if not wanted or wanted == environment.name:
        sandbox.shell_environment = None
        return ToolOutcome(text=f"Your shell runs in {environment.name}, your tools' own environment.")
    try:
        available = _available_environments(sandbox)
    except Exception as exc:  # noqa: BLE001 — an unreadable catalogue is reported, never fatal
        return ToolOutcome(text=f"The environments could not be listed: {exc}", is_error=True)
    match = next((env for env in available if env.name == wanted), None)
    if match is None:
        names = ", ".join(env.name for env in available)
        return ToolOutcome(text=f"No environment named {wanted!r}; available: {names}.", is_error=True)
    sandbox.shell_environment = match.name
    return ToolOutcome(text=(
        f"Your shell (bash_exec) now runs in {match.name}; each toolkit tool still runs in its "
        f"package's tested environment, named in its description. Call use_env with no name to "
        f"return to {environment.name}."
    ))


from auto_research.sandbox.envs import in_environment as _in_environment  # noqa: E402 — shared with the coder's candidates


# The tool-boundary guard (Phase 3 step 1, B23): every provider below routes each call through
# `guard.receipts` (the in-process wrapper, the commit receipt, the backend wrapper for toolkit
# calls) and keeps only execution.
from auto_research.guard.inputs import Scope, ToolEntry  # noqa: E402
from auto_research.guard.receipts import (  # noqa: E402
    Call,
    Finish,
    Mint,
    NotRun,
    TOOLSPEC_PRODUCER,  # re-exported
    Stamps,
    guard_call,
    guard_commit,
    guard_toolkit_call,
    mint_brief,  # re-exported: the brief's receipt is minted by the guard
)


# ----------------------------------------------------------------------------
# The quick channel (E12) — one `message` tool on every graph seat, the human one address.
# ----------------------------------------------------------------------------

MESSAGE_TOOL = "message"
VIEW_RECEIPT_TOOL = "view_receipt"
WAIT_FOR_REPLY_TOOL = "wait_for_reply"
LIST_PEERS_TOOL = "list_peers"
#: The tools a seat's quick channel declares beside its provider's (see `guard.channel.Channel`).
CHANNEL_TOOLS: frozenset[str] = frozenset(
    {MESSAGE_TOOL, VIEW_RECEIPT_TOOL, WAIT_FOR_REPLY_TOOL, LIST_PEERS_TOOL}
)
def definition_summary(name: str) -> str:
    """What definition ``name`` is for: its template's ``summary`` (``config/units/<name>.yaml``), the one
    source ``spawn``'s description and ``list_peers`` read (user ruling 2026-11-30)."""
    from auto_research.units.definitions import definition_of

    return definition_of(name).summary


def _seat_summary(seat: Any, role: str) -> str:
    """A peer's line in ``list_peers``: the summary of the definition its seat runs (a unit's own, its
    seat's file once wired); a seat that is no unit (a test's stand-in) is named by its role."""
    if getattr(type(seat), "definition_name", None) is None:
        return role
    return seat.definition.summary.rstrip(".")


_MESSAGE_KINDS = ("clarify_science", "clarify_code", "blocked")
#: A text receipt longer than this many characters is shown by view_receipt in numbered windows of at
#: most this many characters, each naming the offset to continue from (B3); a shorter one, asked
#: without offset/limit, whole. Lines longer than `_MAX_LINE_CHARS` are split into rows.
_VIEW_TEXT_CAP = 20_000


def message_tool_def(directory: Sequence[str]) -> dict:
    """The provider-neutral definition of ``message``; ``directory`` is who this seat can reach."""
    reach = ", ".join(directory) or "nobody"
    human_note = (
        " The human reads it on a phone: lead with the one question, then the few facts needed "
        "to answer it."
        if "human" in directory
        else ""
    )
    coder_note = (
        " To 'coder' — the coding agent writing the tool you briefed — a text is its instruction: "
        "give concrete, algorithm-level steps (signature, the exact procedure, edge cases, the "
        "tests to add), not a restated goal. It keeps the working files across your texts, so "
        "iterate: inspect its diff with read_file, then text it again. An idle coder starts on "
        "your text at once; a working one reads it as its next turn, and an answer to a question "
        "it asked you reaches it inside the turn it is running. When the tool and its tests are "
        "right, call submit_for_review."
        if "coder" in directory
        else ""
    )
    properties: dict[str, Any] = {}
    if "coder" in directory:
        properties["coder"] = {
            "type": "string",
            "description": (
                "Coder only: the coding session the text is for, by the address its opening gave. "
                "Needed only while several sessions are open; with one open, leave it out."
            ),
        }
        properties["mid_turn"] = {
            "type": "boolean",
            "description": (
                "Coder only: true delivers the text inside the turn the coder is running now, to "
                "change its course before it finishes — for a correction that cannot wait. "
                "Default false: the text waits for the coder's next turn."
            ),
        }
    return {
        "name": MESSAGE_TOOL,
        "description": (
            "Send a short text to another member of this team, or to the human, and keep "
            "working: it returns at once. Any reply arrives later as a message at your next step; "
            "call wait_for_reply when you need it before going on. A member that has finished its "
            "turn is resumed to read your text and can answer, though its filed report stays as "
            "filed. Texts are direction: rest every claim in your report on receipts, and ask a "
            "unit with ask when you will cite its answer. "
            "Name receipts by handle: the recipient sees each handle your text names or attaches "
            "and can open it with view_receipt, and the human receives each attached one as a "
            f"file.{human_note}{coder_note} "
            f"You can reach: {reach}."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "string",
                    "enum": list(directory),
                    "description": "Who receives the text.",
                },
                "text": {
                    "type": "string",
                    "description": (
                        "The text, in Markdown: the question or point first, then the facts it "
                        "rests on."
                    ),
                },
                "attachments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Receipt handles to show with the text, e.g. a figure you made.",
                },
                "kind": {
                    "type": "string",
                    "enum": list(_MESSAGE_KINDS),
                    "description": (
                        "For the human: 'clarify_science' for an expert science point, "
                        "'clarify_code' for a code or convention point, 'blocked' for a hard block "
                        "such as missing data or a contradictory request."
                    ),
                },
                **properties,
            },
            "required": ["to", "text"],
        },
    }


def list_peers_tool_def(*, spawn: bool = True) -> dict:
    """Definition of ``list_peers`` — who this seat can message, and what each is doing now; its child
    units named only for a seat holding ``spawn`` (``units.spawn.channel_tools``)."""
    return {
        "name": LIST_PEERS_TOOL,
        "description": (
            "List who you can message: each team member's address, role and model, and whether "
            "it is working now, has finished its turn (a text resumes it), or has not started; "
            "the human, when one is attending; and your "
            + ("child units and open jobs" if spawn else "open jobs")
            + ", when you have any. Free: calling it costs no tool budget."
        ),
        "input_schema": {"type": "object", "properties": {}},
    }


#: The quick channel's spawn tool (step 5, ``guard.channel.SPAWN``): declared to a unit whose
#: definition holds a grant.
SPAWN_TOOL = "spawn"


def _grant_properties(children: Sequence[str], author_tools: Sequence[str] = ()) -> dict[str, Any]:
    """The fields of a grant a unit gives a child (``schemas.unit.Grant``, CLAUDE.md §9.7 Grants), each chosen from
    the unit's own: the definitions it may spawn, the toolkits it may author into, lower caps. A list the
    unit's own grant leaves empty is no property (no ``enum`` is ever empty: row 6a X, a unit with children
    and nothing to spawn regrants them)."""
    grant: dict[str, Any] = {}
    if children:
        grant["spawn"] = {
            "type": "array",
            "items": {"type": "string", "enum": list(children)},
            "description": "Definitions the child may spawn, from yours.",
        }
    if author_tools:
        grant["author_tools"] = {
            "type": "array",
            "items": {"type": "string", "enum": list(author_tools)},
            "description": ("Toolkits the child may author tools into, from yours: each one the child, a "
                            "definition its grant lists or one of its children runs, so a unit can call "
                            "the tools it adds."),
        }
    grant["max_agents"] = {
        "type": "integer", "minimum": 1,
        "description": "A lower cap on the run's unit count for units started in the child's subtree.",
    }
    grant["max_depth"] = {
        "type": "integer", "minimum": 1,
        "description": "A lower cap on the generation (starting units: 0) a unit started in its subtree reaches.",
    }
    return grant


def spawn_tool_def(children: Sequence[str], author_tools: Sequence[str] = (), *, models: Sequence[Any] = (),
                   defaults: Mapping[str, str] | None = None) -> dict:
    """Definition of ``spawn`` — start a child unit of one of ``children`` (the unit's grant's
    ``spawn``) on a brief, holding the grant the unit sets for it within its own (``children`` and
    ``author_tools``, CLAUDE.md §9.7 Grants), on a model it may choose (row 6a M: ``models``, the
    choices ``units.spawn.model_choices`` renders from config, each one line; ``defaults``, each
    definition's own model as ``<role>/<member>``); it returns at once with the child's address, and its
    report arrives in the inbox."""
    names = list(children)
    grant = _grant_properties(children, author_tools)
    model = {}
    if models:
        own = "; ".join(f"{name}: {(defaults or {})[name]}" for name in names if name in (defaults or {}))
        model = {"model": {
            "type": "string",
            "enum": [choice.name for choice in models],
            "description": ("The model the child runs on; leave it out for its definition's own"
                            + (f" ({own})" if own else "") + ". The choices:\n"
                            + "\n".join(choice.line() for choice in models)),
        }}
    return {
        "name": SPAWN_TOOL,
        "description": (
            "Start a child unit on a brief: a separate, self-contained piece of work that can run "
            "while you go on, holding the grant you give it. It returns at once with the child's name, its "
            "address; the child's report "
            "arrives in your inbox with the receipts it cites, which you may then cite. "
            "wait_for_reply waits for it; list_peers lists your child units; message reaches one."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "definition": {
                    "type": "string",
                    "enum": names,
                    "description": "What the child is: " + "; ".join(
                        f"{name}: {definition_summary(name).rstrip('.')}" for name in names) + ".",
                },
                "name": {
                    "type": "string",
                    "description": (
                        "The child's name, new in this run: a short identifier saying what it does, in "
                        "lowercase letters, digits and underscores, starting with a letter (spaces and other "
                        "characters become underscores). It is the child's address and the source of its "
                        "receipts."
                    ),
                },
                "brief": {
                    "type": "string",
                    "description": (
                        "The child's whole task: what to find, its inputs by handle or store record, "
                        "what to report. The child reads only this."
                    ),
                },
                "grant": {
                    "type": "object",
                    "properties": grant,
                    "additionalProperties": False,
                    "description": "What the child may do beyond its tools, from your own grant; give only what its brief needs.",
                },
                **model,
            },
            "required": ["definition", "name", "brief"],
        },
    }


#: The quick channel's rebrief tool (row 6a N, ``guard.channel.REBRIEF_TOOL``): declared with ``spawn``.
REBRIEF_TOOL = "rebrief"


def rebrief_tool_def(max_briefs: int) -> dict:
    """Definition of ``rebrief`` — hand a direct child its next brief once it has reported on the one it
    holds (row 6a N); ``max_briefs`` the briefs a parent may hand one child, its spawn's included."""
    return {
        "name": REBRIEF_TOOL,
        "description": (
            "Hand one of your child units its next brief, once it has reported on the brief it holds. It "
            "works on in its own conversation, from what it did before, and its report arrives in your inbox "
            f"as its first one did. Each child takes up to {max_briefs} briefs from you, its first brief "
            "included; list_peers shows your children and their states."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "child": {"type": "string", "description": "The child's name, as list_peers names it."},
                "brief": {
                    "type": "string",
                    "description": (
                        "The child's whole next task: what to find, its inputs by handle or store record, "
                        "what to report."
                    ),
                },
            },
            "required": ["child", "brief"],
        },
    }


#: The quick channel's stop tool (row S2 of the subtree stop, ``guard.channel.STOP_TOOL``): declared with
#: ``rebrief`` (it follows having children, row 6a X).
STOP_TOOL = "stop"


def stop_tool_def() -> dict:
    """Definition of ``stop`` — end a direct child and every unit under it (``units.spawn.Spawner.stop``):
    two fields, non-strict (CLAUDE.md §13's strict-schema budget untouched)."""
    return {
        "name": STOP_TOOL,
        "description": (
            "End one of your child units and every unit under it, once its work no longer serves your task "
            "or it has stalled: list_peers shows how long each child has worked on its brief and when it "
            "last took a step. Their turns, jobs and coding sessions end and their processes close; what "
            "they reported to you stays citable, and the stop answers the brief the child was on. When the "
            "subtree holds work in progress, the first call lists that work and leaves it running; call "
            "stop again with confirm true in the same turn to end it. A stop counts toward your restart "
            "limit as one child turn ended without a report."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "child": {"type": "string", "description": "The child's name, as list_peers names it."},
                "confirm": {
                    "type": "boolean",
                    "description": ("true ends the work in progress the previous stop call of this turn "
                                    "listed for this child; leave it out on the first call."),
                },
            },
            "required": ["child"],
        },
    }


#: The quick channel's regrant tool (row K6b, ``guard.channel.REGRANT_TOOL``): declared with ``spawn``.
REGRANT_TOOL = "regrant"


def regrant_tool_def(children: Sequence[str], author_tools: Sequence[str] = ()) -> dict:
    """Definition of ``regrant`` — change one of the unit's children's grant (CLAUDE.md §9.7 Grants), within the
    unit's own grant (``children``, ``author_tools``)."""
    return {
        "name": REGRANT_TOOL,
        "description": (
            "Change a child unit's grant, within your own: the grant you give replaces its whole grant "
            "from its next turn's start; work it started keeps running; it is told."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "child": {"type": "string", "description": "The child's name, as list_peers names it."},
                "grant": {
                    "type": "object",
                    "properties": _grant_properties(children, author_tools),
                    "additionalProperties": False,
                    "description": "Its new grant, from your own; give only what its work needs.",
                },
            },
            "required": ["child", "grant"],
        },
    }


#: The quick channel's job tool (row RC2, ``guard.channel.ASK``): declared to every unit of a run.
ASK_TOOL = "ask"


def ask_tool_def(peers: Sequence[str]) -> dict:
    """Definition of ``ask`` — a job to another unit of the run (``peers``, the units it may ask): a
    bounded question, answered by a report the unit files in a turn of its own; it returns at once,
    and the answer arrives in the inbox."""
    to: dict[str, Any] = {"type": "string", "description": "The unit you ask, as list_peers names it."}
    if peers:
        to["enum"] = list(peers)
    return {
        "name": ASK_TOOL,
        "description": (
            "Ask another unit of this run a bounded question and keep working: it returns at once. The "
            "unit answers in a turn of its own with a filed answer, each value cited; the answer arrives "
            "in your inbox with the receipts it cites, which you may then cite. Use ask for a question "
            "whose answer you will rest values on, and message for a quick clarification. "
            "wait_for_reply waits for the answer; list_peers lists your open jobs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "to": to,
                "brief": {
                    "type": "string",
                    "description": (
                        "The job, as one document. Its blocks, each a '# <block>' header line with its "
                        "content on the lines below:\n" + layout(JOB_BLOCKS)
                    ),
                },
            },
            "required": ["to", "brief"],
        },
    }


def execute_list_peers(router: Any, sender: str | None, label: Callable[[Any], str]) -> ToolOutcome:
    """The directory with each peer's role, model and state, from the router's live view."""
    lines = []
    for address in router.directory(sender):
        if address == "human":
            lines.append("- human — the person running this study; replies arrive as messages.")
            continue
        seat = router.seat(address)
        role = getattr(seat, "role", "") or ""
        model = label(getattr(seat, "model", None)) or "unknown model"
        state = router.state(address)
        lines.append(
            f"- {address} — {_seat_summary(seat, role)} ({model}); {state}."
        )
    body = "\n".join(lines) or "Nobody else is on this run's channel."
    return ToolOutcome(text=f"You can message:\n{body}")


def view_receipt_tool_def() -> dict:
    """Definition of ``view_receipt`` — show one receipt's content by handle."""
    return {
        "name": VIEW_RECEIPT_TOOL,
        "description": (
            "Show one receipt by its handle: a figure as an image, a paper as your model reads it "
            "(the PDF, or its text with a note), a text receipt (a tool output, a page) as its "
            "text, a long one page by page. A toolkit tool's result comes with the arguments its "
            "call ran with (those its manifest's default filled marked) and, after the result, its "
            "full provenance, most recent first: every earlier receipt it rests on and what each "
            "call used, read and made, back to the store objects its data came from. Opens any "
            "receipt of this run, whoever made it; an earlier call shown as one line names the "
            "handle that reads it back in full. Viewing shows you the content; your report cites "
            "the evidence in your own scope."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "handle": {
                    "type": "string",
                    "description": "The receipt handle, e.g. 'spectral_fit:f3'.",
                },
                "offset": {
                    "type": "integer",
                    "description": (
                        "For a text receipt: the line to start from (1 = the first). A long text "
                        "comes back in numbered windows, each ending with the offset to continue "
                        "from."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "For a text receipt: how many lines to show (default 1000).",
                },
            },
            "required": ["handle"],
        },
    }


def _is_pdf(receipt: Any) -> bool:
    """Whether a receipt's bytes are a PDF: by its recorded mime type, else by the file's magic."""
    if receipt.mime_type == "application/pdf":
        return True
    try:
        with open(receipt.path, "rb") as handle:
            return handle.read(5) == b"%PDF-"
    except OSError:
        return False


async def execute_view_receipt(store: Any | None, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Show any receipt of the run (view is global, user ruling 2026-10-27).

    Mints nothing and admits nothing — a peer's figure seen here stays the peer's evidence. A figure
    or a paper is handed on as its medium; the model-input sanitiser gives the member what it can
    take (A2/A3: the image, the PDF, the local parse, or a note naming the handle).
    """
    handle = str(arguments.get("handle") or "").strip()
    if store is None:
        return ToolOutcome(text="This run keeps no receipts, so there is nothing to view.", is_error=True)
    receipt = store.get(handle) if handle else None
    if receipt is None:
        return ToolOutcome(
            text=f"{handle or '(no handle)'} is not a receipt of this run. Copy the handle exactly "
            "as a tool result, report or message shows it; a handle is the same string for every "
            "member of the team.",
            is_error=True,
        )
    # No refusal on changed bytes: the readers below (the media layer for a figure, `store.text`
    # for text) check the bytes they use against the receipt and send a changed file with a
    # model-visible note and a ledger alert (F26, human ruling 2026-10-06).
    if receipt.kind == "figure":
        caption = receipt.caption or ""
        return ToolOutcome(text=f"{handle}: {caption}", figures=[receipt.to_figure_ref()])
    if receipt.kind == "paper" or (receipt.kind == "data" and _is_pdf(receipt)):
        # The receipted PDF itself, as the librarian's reader attaches it (the receipted hash, not
        # the file's current one); the provider's media guard decides whether it fits. A PDF a
        # human sent is a `data` receipt and is handed on the same way.
        title = receipt.title or receipt.caption or Path(receipt.path).name
        try:
            doc = document_from_file(
                Path(receipt.source_path or receipt.path), title=f"[{handle}] {title}",
                sha256=receipt.source_sha256 or receipt.sha256,
            )
        except OSError as exc:
            return ToolOutcome(text=f"{handle}: the PDF cannot be read ({type(exc).__name__}).", is_error=True)
        return ToolOutcome(text=f"[{handle}] {title} — the paper follows.", documents=[doc])
    if receipt.kind in ("data", "commit"):
        return ToolOutcome(
            text=f"{handle} is a {receipt.kind} receipt produced by {receipt.produced_by}; its "
            "bytes are not text to show here."
        )
    text, changed = store.text_with_note(handle) if hasattr(store, "text_with_note") else (store.text(handle), None)
    text = text or ""
    from auto_research.provenance.bindings import escape_reserved

    # A toolkit result: its call's arguments before the result, its full provenance after it, on the
    # first window (user ruling 2026-12-02); a written ⟦ ⟧ in an argument prints as a bracket.
    call = escape_reserved(_arguments_view(store, receipt))
    after = _provenance_view(store, receipt)
    head = (f"{handle}  {_tool_name(receipt.produced_by)}" if call else f"{handle} ({receipt.produced_by}):")
    head += "\n" + (f"{changed}\n" if changed else "")
    paged = "offset" in arguments or "limit" in arguments or len(text) > _VIEW_TEXT_CAP
    if not paged:
        return ToolOutcome(text=f"{head}{call}{text}{after}")
    try:
        offset = _int_arg(arguments, "offset", 1)
        limit = _int_arg(arguments, "limit", _DEFAULT_LINE_LIMIT)
    except (TypeError, ValueError, OverflowError) as exc:
        return ToolOutcome(
            text=f"offset and limit are whole line numbers ({exc}); call view_receipt again with "
            "integers.",
            is_error=True,
        )
    # A line longer than one row is split into rows, so every character is reachable by offset (a
    # one-line JSON result of 100k characters had been readable to its first 2,000 only).
    rows = [
        line[i:i + _MAX_LINE_CHARS]
        for line in text.splitlines()
        for i in range(0, max(len(line), 1), _MAX_LINE_CHARS)
    ]
    window = _page(
        ((row, len(row)) for row in rows), offset, limit, resume_hint="view_receipt",
        max_chars=_VIEW_TEXT_CAP,
    )
    note = ""
    if window["start_line"] < max(1, offset):
        note = f"[the receipt has {len(rows)} lines; here is the last]\n"
    # The call and its provenance show on the first window; a later one is the result alone.
    first = window["start_line"] <= 1
    return ToolOutcome(text=f"{head}{call if first else ''}{note}{window['content']}{after if first else ''}")


def _tool_name(produced_by: str) -> str:
    """A producer's short name: the tool of ``research_toolkit.demo_utils.plot_band_ratio``."""
    return str(produced_by or "").rsplit(".", 1)[-1] or "a call"


def _argument_shown(receipt: Any, value: Any) -> str:
    """One argument as a reader takes it (user rulings 2026-12-02): a reference as written
    (``h#/pointer``), a typed parameter with its reason, a store record as ``store:bucket/key@version``,
    a path (absolute, or a file the call read named relative) as its file name (the call's own output
    folder said so), anything else as JSON."""
    from auto_research.provenance.boxes import _placed_output
    from auto_research.provenance.refs import _ref_text, typed_parameter

    text = _ref_text(value)
    if text is not None:
        return text.strip()
    typed = typed_parameter(value)
    if typed is not None:
        return f"{_argument_shown(receipt, typed[0])} (reason: {typed[1]})"
    if isinstance(value, Mapping) and {"store", "bucket", "key"} <= set(value):
        version = f"@{value['version_id']}" if value.get("version_id") else ""
        return f"{value['store']}:{value['bucket']}/{value['key']}{version}"
    if isinstance(value, str) and value:
        if _placed_output(receipt, value):
            return ("the call's own output folder" if Path(value).name == getattr(receipt, "call_id", None)
                    else Path(value).name)
        read = [str(item.path) for item in getattr(receipt, "inputs", None) or () if item.path is not None]
        if value.startswith("/") or any(path.endswith("/" + value.lstrip("./")) for path in read):
            return Path(value).name or value  # a path, or a file the call read by a relative name
    if isinstance(value, list):
        return "[" + ", ".join(_argument_shown(receipt, item) for item in value) + "]"
    if isinstance(value, Mapping):
        return "{" + ", ".join(f"{k}: {_argument_shown(receipt, v)}" for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False, default=str)


def _arguments_view(store: Any, receipt: Any) -> str:
    """A toolkit result's call as it ran (user rulings 2026-12-01/02): its arguments as recorded
    (``provenance.refs.call_arguments``), each one ``Receipt.defaulted`` names marked "the manifest's
    default", then the line opening the result. Empty for any other receipt."""
    from auto_research.provenance.calls import args_digest
    from auto_research.provenance.refs import call_arguments
    from auto_research.toolkit_contract import is_toolkit_producer

    if getattr(receipt, "kind", None) != "result" or not is_toolkit_producer(str(getattr(receipt, "produced_by", ""))):
        return ""
    args = call_arguments(store, receipt.handle) if hasattr(store, "blob_path") else {}
    defaulted = set(getattr(receipt, "defaulted", None) or ())
    if isinstance(args, Mapping) and args:
        lines = ["Arguments:"] + [f"- {name}: {_argument_shown(receipt, value)}"
                                  + (" (the manifest's default)" if name in defaulted else "")
                                  for name, value in args.items()]
    elif not getattr(receipt, "args_sha256", None):
        lines = ["Arguments: not recorded (a receipt minted before they were)."]
    elif receipt.args_sha256 == args_digest({}):
        lines = ["Arguments: none."]
    else:
        lines = ["Arguments: recorded, but they no longer read back (their stored copy is missing or changed)."]
    return "\n".join(lines + ["Result:"]) + "\n"


#: The heading of a toolkit result's provenance in ``view_receipt``.
PROVENANCE_HEAD = "Full provenance, newest first (outputs ← tool ← inputs):"


def _provenance_view(store: Any, receipt: Any) -> str:
    """A toolkit result's full provenance, newest first (user rulings 2026-12-02;
    ``provenance.boxes.provenance``, over the edges the lineage check walks), read as a lineage: one
    entry per call, ``<what it produced>  ← <tool> ← <its first input>``, each further input on its
    own line under the first input's arrow; references as written (``h#/pointer``), files as ``name
    (handle)`` or ``name (no receipt)``, store objects as ``store:bucket/key@version``. Past
    ``view_receipt_provenance_lines`` calls (``env.compaction_config``) the older ones fold into one line naming the receipt whose own
    view continues the chain, then the first ``view_receipt_provenance_origins`` origins (calls that took no earlier receipt, in the same newest-first order) and one count line for the rest. Empty for any
    other receipt."""
    from auto_research.env import compaction_config
    from auto_research.provenance.boxes import provenance
    from auto_research.toolkit_contract import is_toolkit_producer

    if getattr(receipt, "kind", None) != "result" or not is_toolkit_producer(str(getattr(receipt, "produced_by", ""))) \
            or not hasattr(store, "receipts"):
        return ""

    def taken(source: Any) -> str:
        if source.kind in ("ref", "args"):
            return source.key
        if source.kind == "file":
            return f"{source.key} ({source.target or 'no receipt'})"
        return str(source.target)

    config = compaction_config()
    calls_shown = max(1, config.provenance_lines)
    origins_shown = config.provenance_origins
    steps = provenance(store, receipt.handle)
    shown = {s.handle for s in steps if s.receipt is not None and s.receipt.kind == "result"}
    entries: list[tuple[str, list[str], bool, list[str]]] = []  # (handle, lines, an origin, receipts it took)
    made_by: dict[str, str] = {}  # a product or figure: its call's result, whose line names it
    for step in steps:
        if step.store_object is not None:
            continue  # named as an input of the step that read it
        if step.receipt is None:
            entries.append((step.handle, [f"{step.handle}  ← (no receipt of this run holds it)"], True, []))
            continue
        calls = [s for s in step.sources if s.kind == "call"]
        if calls and all(s.target in shown for s in calls):
            made_by[step.handle] = calls[0].target
            continue  # a product or figure: produced on its call's line
        outputs = [step.handle] + [r.handle for r in step.made] + [
            f"{w.store}:{w.bucket}/{w.key}@{w.version_id}" for w in step.receipt.writes if not w.delete_marker]
        inputs = list(dict.fromkeys(taken(s) for s in step.sources if s.kind != "call")) or ["no recorded input"]
        head = f"{', '.join(outputs)}  ← {_tool_name(step.receipt.produced_by)} "
        took = [s.target for s in step.sources if s.target and s.kind != "object"]
        # An origin took no earlier receipt (a reference whose value was typed still names one).
        origin = not took and not any(s.kind == "args" for s in step.sources)
        entries.append((step.handle, [f"{head}← {inputs[0]}"] + [" " * len(head) + f"← {item}"
                                                                  for item in inputs[1:]], origin, took))
    lines = [PROVENANCE_HEAD]
    for entry in entries[:calls_shown]:
        lines += entry[1]
    older = entries[calls_shown:]
    if older:
        origins = [e for e in older if e[2]]
        folded = {e[0] for e in older if not e[2]}
        # Where the walk goes on: each folded call a shown call took (a product by its call).
        frontier = list(dict.fromkeys(made_by.get(h, h) for e in entries[:calls_shown] for h in e[3]
                                      if made_by.get(h, h) in folded)) or [next(e[0] for e in older if not e[2])] \
            if folded else []
        if folded:
            lines.append(f"… {len(folded):,} earlier calls; view_receipt {', '.join(frontier)} continues the chain")
        for entry in origins[:origins_shown]:
            lines += entry[1]
        if len(origins) > origins_shown:  # the same newest-first order as the fold
            lines.append(f"… {len(origins) - origins_shown:,} more origins (calls that took no earlier receipt)")
    return "\n\n" + "\n".join(lines)

async def execute_wait_for_reply(
    run_control: Any,
    agent_key: str | None,
    arguments: Mapping[str, Any],
    *,
    outstanding: Callable[[], list[str]],
    spawn: bool = True,
) -> ToolOutcome:
    """Park until a message reaches this seat, or ``timeout_s`` passes (a seat with no coder); its
    "nothing outstanding" text names child units only for a seat holding ``spawn``.

    Returns at once when a message is already waiting, and when nothing is outstanding — no open
    question to the human, no resumed seat still in its turn — so a wait can never be the idle
    loop ``check_coder`` once was (A22).
    """
    timeout, note = _wait_timeout(arguments)
    if run_control is None or not agent_key:
        return ToolOutcome(text="Nothing can reach this seat: it has no inbox.", is_error=True)
    started = time.monotonic()
    event = run_control.steer_event(agent_key)
    pending = outstanding()
    if not run_control.has_inbox(agent_key) and pending:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except (TimeoutError, asyncio.TimeoutError):
            pass
    waited = time.monotonic() - started
    header = f"[waited {_fmt_s(waited)} of {_fmt_s(timeout)}{note}]"
    if run_control.has_inbox(agent_key):
        body = "A message for you has arrived; it is delivered right after this result."
    elif not pending:
        body = (
            "Nothing is outstanding: no question to the human is open and no member you resumed"
            + (", child unit you started or unit you asked a job" if spawn else " or unit you asked a job")
            + " is still working, so there is nothing to wait for. Carry on with your turn."
        )
    else:
        body = (
            f"No reply yet from {', '.join(pending)}. Carry on with other work, or call "
            "wait_for_reply again — a longer wait costs no more than a short one."
        )
    return ToolOutcome(text=f"{header}\n\n{body}")


# ----------------------------------------------------------------------------
# The store's catalog — a read-only query the runtime runs for the analyst lead (step 0b, S9).
# ----------------------------------------------------------------------------

#: The query's agent-facing name and its receipts' producer: a harness read, navigation (§7).
CATALOG_QUERY_TOOL = "catalog_query"


def catalog_query_tool_def(stores: Sequence[str]) -> dict:
    """The provider-neutral definition of ``catalog_query`` over ``stores`` (the stores the unit
    holds a reader login to, ``store.keys``). Domain-neutral: kind, subject, bucket and key are the
    toolkit's names, which its README explains."""
    from auto_research.store import query as catalog_query

    names = list(stores)
    return {
        "name": CATALOG_QUERY_TOOL,
        "description": (
            "Read a data store's catalog: which products the store holds, which product is current "
            "for a bucket, kind and subject, and the exact object versions one product holds. A product is "
            "one run of a toolkit tool's recipe (tool, algorithm version, settings, input versions), "
            "filed in one bucket under a kind and a subject the toolkit names; its folder carries the first "
            "8 hex digits of its recipe hash. view 'products' lists products (newest first) by bucket, kind, "
            "subject, state or recipe hash prefix, each with its tool, settings, input count, state, "
            "flags and whether it is current; view 'current' lists the current product per bucket, kind "
            "and subject; view 'objects' shows one product in full (its recipe inputs included) and its "
            "objects as records {store, bucket, key, version_id} with sha256 and size. Name those records in a tool call's record argument or in a brief's "
            "validation_data. The answer records where you looked: cite a toolkit tool's result for "
            "any value a claim rests on."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "store": {"type": "string", "enum": names,
                          "description": (f"The store to read (the one you hold: {names[0]})." if len(names) == 1
                                          else "The store to read.")},
                "view": {"type": "string", "enum": list(catalog_query.VIEWS),
                         "description": "products (default), current, or objects (needs recipe_hash)."},
                "bucket": {"type": "string", "description": "Only products in this bucket (a product has its "
                                                            "bucket once its objects are recorded)."},
                "kind": {"type": "string", "description": "Only products of this kind."},
                "subject": {"type": "string", "description": "Only products of this subject."},
                "state": {"type": "string", "enum": list(catalog_query.STATES),
                          "description": "Only products in this state; 'verified' products can be current."},
                "recipe_hash": {"type": "string",
                                "description": "A recipe hash, or its first 8 or more hex digits."},
                "limit": {"type": "integer", "minimum": 1, "maximum": catalog_query.MAX_LIMIT,
                          "description": f"Rows to show (default {catalog_query.DEFAULT_LIMIT})."},
            },
        },
    }


async def execute_catalog_query(logins: Mapping[str, Any], arguments: Mapping[str, Any]) -> ToolOutcome:
    """Run one catalog query on the store's catalog as the unit's own reader-class login
    (``logins``: store name → ``store.keys.Credentials``), in a read-only session of its own
    (``store.query.run``). A malformed query or a catalog that does not answer is an error result
    naming what to do."""
    from auto_research.store import query as catalog_query

    try:
        asked = catalog_query.check(arguments)
    except catalog_query.QueryError as exc:
        return ToolOutcome(text=f"catalog_query: {exc}.", is_error=True)
    name = asked.pop("store", None) or (next(iter(logins)) if len(logins) == 1 else None)
    login = logins.get(name) if name is not None else None
    if login is None:
        return ToolOutcome(text=f"catalog_query: name the store to read, one of {', '.join(logins)}.",
                           is_error=True)
    try:
        answer = await catalog_query.run(login.dsn(), asked, store=name)
    except catalog_query.QueryError as exc:
        return ToolOutcome(text=f"catalog_query: {exc}.", is_error=True)
    except Exception as exc:  # noqa: BLE001 — a catalog that does not answer is the call's error result
        return ToolOutcome(
            text=(f"catalog_query: store {name}'s catalog did not answer ({type(exc).__name__}: {exc}). "
                  "State the store fault in your report, or call again."),
            is_error=True,
        )
    return ToolOutcome(text=json.dumps(answer, indent=1, sort_keys=True, default=str))


WEB_SEARCH_TOOL = "web_search"


def web_search_tool_def() -> dict:
    """The provider-neutral definition for the shared ``web_search`` tool.

    Backed by a ``WebSource`` (Tavily). Attached to the reviewer, analyst lead, analyst
    workers, and the co-lead so any of them can confirm an uncertain science or code point
    against a primary source (mission analysis threads, calibration memos, demo slides,
    official docs) rather than guessing.
    """
    return {
        "name": WEB_SEARCH_TOOL,
        "description": (
            "Search the web for authoritative documentation — official analysis guides, "
            "calibration notes, official references, demo slides. Returns the top matches, each "
            "with a title, URL, and a short relevance teaser. Use it to confirm an uncertain "
            "science or code point; call web_fetch on a result's URL to read that page in full."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords describing the documentation you need.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default 5).",
                },
            },
            "required": ["query"],
        },
    }


async def execute_web_search(web_source: Any | None, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Run one ``web_search`` via ``web_source`` (in-process Tavily).

    Returns the top-k results, each as a title + URL + the provider's query-aware snippet
    (verbatim — Tavily's snippets are already concise; the top-k ``limit`` is the only cap).
    Provider faults degrade to an error outcome so a hiccup never crashes the ReAct loop;
    ``TAVILY_API_KEY`` is a launch preflight requirement, so the only ``None`` case here is a
    role that was deliberately not given the tool.
    """
    if web_source is None:
        return ToolOutcome(text="web_search not available", is_error=True)
    try:
        results = await web_source.search(
            str(arguments.get("query", "")), limit=int(arguments.get("limit", 5))
        )
    except Exception as exc:  # noqa: BLE001
        return ToolOutcome(text=f"web_search failed: {type(exc).__name__}: {exc}", is_error=True)
    lines = [f"- {r.title} {r.url}\n  {r.abstract or ''}" for r in results]
    return ToolOutcome(text="\n".join(lines) or "(no results)")


WEB_FETCH_TOOL = "web_fetch"


def web_fetch_tool_def() -> dict:
    """The provider-neutral definition for the shared ``web_fetch`` tool.

    Backed by ``WebSource.fetch`` (Tavily Extract → Markdown). The search→fetch second layer:
    ``web_search`` returns teasers, ``web_fetch`` reads one page in full. Attached to the same
    roles as ``web_search``.
    """
    return {
        "name": WEB_FETCH_TOOL,
        "description": (
            "Fetch and read one web page's full content as Markdown (e.g. a result from "
            "web_search, or a workshop/slide/reference URL). Reads BY LINE RANGE like read_file: "
            "when the page is longer than the window, the output ends with a note naming the "
            "offset to continue from — call again with that offset. Links in the page are "
            "preserved, so if the reference you need is behind a link, call web_fetch again on "
            "that link."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Absolute URL of the page to read."},
                "offset": {
                    "type": "integer",
                    "description": "1-indexed line to start at (default 1).",
                },
                "limit": {
                    "type": "integer",
                    "description": f"Maximum lines to return (default {_DEFAULT_LINE_LIMIT}).",
                },
                "depth": {
                    "type": "string",
                    "enum": ["advanced", "basic"],
                    "description": (
                        "Extraction depth: 'advanced' (default, pulls tables/embedded content) "
                        "or 'basic' (faster, plain pages)."
                    ),
                },
            },
            "required": ["url"],
        },
    }


async def execute_web_fetch(web_source: Any | None, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Fetch one URL via ``web_source.fetch`` and return it as a paged ``cat -n`` line window.

    Faults (network, extraction error, no content) degrade to an error/soft outcome rather than
    crashing the ReAct loop.
    """
    if web_source is None:
        return ToolOutcome(text="web_fetch not available", is_error=True)
    url = str(arguments.get("url", "")).strip()
    if not url:
        return ToolOutcome(text="web_fetch needs a 'url'", is_error=True)
    depth = str(arguments.get("depth") or "advanced")
    try:
        content = await web_source.fetch(url, depth=depth)
    except Exception as exc:  # noqa: BLE001
        return ToolOutcome(text=f"web_fetch failed: {type(exc).__name__}: {exc}", is_error=True)
    if not content:
        return ToolOutcome(
            text=(
                f"(no extractable content at {url} — it may be a JavaScript-rendered viewer; "
                "try a linked source or the page's underlying document URL)"
            )
        )
    try:
        page = _page_text_lines(
            content, offset=_int_arg(arguments, "offset", 1),
            limit=_int_arg(arguments, "limit", _DEFAULT_LINE_LIMIT), resume_hint="web_fetch",
        )
    except (ValueError, TypeError, OverflowError) as exc:
        return ToolOutcome(
            text=f"invalid argument: {type(exc).__name__}: {exc}. offset and limit must be plain integers.",
            is_error=True,
        )
    return ToolOutcome(text=page["content"])


# ----------------------------------------------------------------------------
# Inter-LLM report authoring — write_report / edit_report (V-4, A7). Every analyst report
# (worker→lead, lead→reviewer) is a per-round JSONL the agent ReAct-refines through TOOLS,
# so analysts keep their read-only discipline (the runtime writes; the agent never touches
# disk). Figures are cited by a per-source catalog handle ([source:index]); the runtime
# resolves cited_figures → the ordered report.figures (Figure 1 = figures[0]). Wired onto
# both providers via a ReportWorkspace (report path + citable catalog + subordinate reports).
# ----------------------------------------------------------------------------

EDIT_REPORT_TOOL = "edit_report"


#: An analyst's ``edit_report`` fields (A3; one surface since step 6a row S: what a unit does is its
#: brief). Every name must be a real field on the report model with a block in the report document
#: (``report_edit.ANALYST_BLOCKS``, whose hints the tool descriptions list); ``test_schemas.py`` pins it.
#: What an analyst hands on is a brief of its own (its report kind's ``briefs``, CLAUDE.md §9.8).
ANALYST_REPORT_FIELDS: tuple[str, ...] = ("summary", "findings", "uncertainty", "status")
#: The ``status`` values an analyst files (F9): a report that needs a person is not finished (user
#: ruling 6, 2026-11-30); the unit messages the human.
ANALYST_STATUS_VALUES: tuple[str, ...] = ("succeeded", "failed")


#: The id of a turn's result report; a brief's id is its type's (``tool_request``) or, for a tool brief
#: ``author_chain`` files, ``spec<n>`` (C3).
RESULT_REPORT = "result"
#: Who a locked brief's receipt names as its producer (``guard.receipts``, B23; imported above).
_LOCKED_BY = {
    "commit": "its link committed", "turn_end": "turn_end filed the turn",
    "link_end": "its link has ended, so no session reads it",
}


@dataclass(frozen=True)
class BriefType:
    """What a brief is (CLAUDE.md §9.8, ruling 2026-11-04): its model, its document's blocks, the text
    fields whose handles its validator checks (each must be a receipt of the run, which the next unit
    can open), whether it is minted as a receipt at its lock (``receipted``: only the tool brief, whose
    commit receipt names the version the co-lead reviewed as its parent; ruling BR Q1, 2026-11-23),
    and the route its edge needs (``route``: whether the filed result report sends it on; ``None``,
    always). A brief whose route does not apply is filed with the turn and handed to no one."""

    model: type
    blocks: tuple[Block, ...]
    texts: tuple[str, ...]
    receipted: bool = False
    route: Callable[[Any], bool] | None = None

    def handed(self, report: Any) -> bool:
        """Whether a turn that filed ``report`` hands this brief on (its route applies)."""
        return self.route is None or (report is not None and self.route(report))


#: The tool brief ``author_chain`` files per link (``spec<n>``).
TOOL_BRIEF = BriefType(ToolSpec, TOOLSPEC_BLOCKS,
                       ("science_context", "expected_behavior", "observed_issue", "notes", "proposed_checks",
                        "arguments", "returns"),
                       receipted=True)
#: The briefs a unit writes with ``write_report(report=<id>)``, by id: one per kind of outgoing edge
#: (a unit's report kind names the ones it may write, ``units.definitions.ReportKind.briefs``).
BRIEF_TYPES: Mapping[str, BriefType] = {
    "tool_request": BriefType(AnalystToolRequest, TOOL_REQUEST_BLOCKS,
                              ("science_context", "expected_behavior", "observed_issue", "notes",
                               "arguments", "returns")),
}


#: A job's brief (row RC2): the document ``ask`` carries to the asked unit, judged once at the ask
#: (class ``job``, ``agents.report_jobs``); the handles its text and its ``start_from`` lines name are
#: for the receiver to open, never admitted to its scope. Written by no report tool (no route).
JOB_BRIEF_ID = "job"
JOB_BRIEF = BriefType(JobBrief, JOB_BLOCKS, ("question", "wanted", "start_from"))
#: A task brief (row 6a N): the whole task ``spawn`` or ``rebrief`` hands a child, judged once at the
#: call (class ``brief``, ``agents.report_jobs``) and minted as the child's input receipt as written;
#: the handles it names are for the child to open. Written by no report tool (no route).
TASK_BRIEF_ID = "brief"
TASK_BRIEF = BriefType(TaskBrief, (Block("brief", "brief", "text", "the child's whole task"),), ("brief",))


def brief_version(brief_id: str, value: Any) -> str:
    """The version (sha256 of its document) of brief ``brief_id`` holding ``value`` (its model, or a
    one-field brief's text): what a consumer handed the brief records it read (§9.8)."""
    model = brief_type(brief_id).model
    if isinstance(value, str):
        value = model(**{brief_id: value})
    return BriefReport(id=brief_id, value=value).sha256


def brief_type(brief_id: str) -> BriefType:
    """The type of brief ``brief_id`` names: a chain link's tool brief (``spec<n>``), else its own."""
    if brief_id == JOB_BRIEF_ID:
        return JOB_BRIEF
    if brief_id == TASK_BRIEF_ID:
        return TASK_BRIEF
    return BRIEF_TYPES.get(brief_id) or TOOL_BRIEF


@dataclass
class BriefReport:
    """A brief of the unit's turn (CLAUDE.md §9.8): the document on one of its outgoing edges.

    One of the turn's reports (ruling Q3, 2026-11-04): written and edited like the result report,
    with ``write_report``/``edit_report`` and ``report`` set to its ``id``; its type
    (:func:`brief_type`) gives its model and document; checked by its own validator (schema on every
    edit, handles at ``turn_end``; no number grounding, a brief makes no claims); locked at
    ``turn_end`` (``locked_by``), and a tool brief also at its link's commit or its link's end. A tool
    brief (``spec<n>``, one per chain link, C3) is read live by the coding session bound to it
    (``bound``), whose coder, gate and co-lead read the current ``value``, and is minted once at its
    lock as a receipt (``receipt``) the run can view and never cite. A unit's other briefs reach the
    edge's receiver once its turn files (``Unit.filed_briefs``).
    """

    id: str
    value: Any  # the brief type's model
    locked_by: str | None = None
    receipt: str | None = None
    bound: bool = False
    #: Queued when no link could open it any more (no author credit left, or the chain stopped):
    #: locked at turn_end as what was never attempted, its validator then waived (ruling C3c).
    stranded: bool = False

    @property
    def type(self) -> BriefType:
        return brief_type(self.id)

    @property
    def blocks(self) -> tuple[Block, ...]:
        return self.type.blocks

    @property
    def sha256(self) -> str:
        """The hash of the current version's document: what every reader records, and the
        sha256 of the brief's receipt once it is minted."""
        return hashlib.sha256(self.document().encode("utf-8")).hexdigest()

    def values(self) -> dict[str, Any]:
        dumped = self.value.model_dump(mode="json")
        return {b.field: dumped.get(b.field) for b in self.blocks}

    def document(self) -> str:
        """The brief as the text document the lead edits and the coder reads."""
        return render(self.values(), self.blocks)

    def lock(self, by: str) -> None:
        if self.locked_by is None:
            self.locked_by = by


@dataclass
class ReportWorkspace:
    """Per-round report-authoring state wired onto a provider for write_report/edit_report.

    The disciplined write path: the agent never writes files — ``write_report``/``edit_report``
    parse the draft document into ``report_model``, resolve its figure lines against ``catalog``,
    and write the per-round JSONL to ``report_path``. ``catalog`` maps a source name (``"self"``
    for a worker; worker keys for the lead) → that source's append-only figure list, whose labels
    reach the model where the figures first appear (a tool result, the lead's task), B18;
    ``prior_report`` is the agent's own last-round report; ``written_report`` is set by each
    accepted write or edit so the unit's turn reads the persisted result back.
    """

    report_path: Path
    report_model: type  # e.g. AnalystReport — validated in execute_edit_report
    catalog: dict[str, list[FigureRef]]
    own_source: str = "self"
    prior_report: Any | None = None
    written_report: Any | None = None
    # Fields carried through edit_report from the tool args onto the report model, and the
    # `status` values this role may file: together they ARE the role's report surface (A3).
    # `edit_report_tool_def` is handed the same pair, so what the model is offered and what the
    # handler copies cannot drift. cited_figures/figures are handled separately (FiguredReport).
    prose_fields: tuple[str, ...] = ANALYST_REPORT_FIELDS
    status_values: tuple[str, ...] = ANALYST_STATUS_VALUES
    # Provenance (P2): the receipts this role may cite (a `ReceiptLookup`, usually a
    # `ScopedLookup` over the run's store) and the source `self:` stands for in its prose. With
    # `receipts` unset the report's numbers are not checked — only a caller with no run (Studio).
    receipts: Any | None = None
    receipt_source: str | None = None
    # A role whose prose is nested (the reviewer's sections and table rows) supplies its own
    # check, ``report -> problems``; it then replaces the default field walk, both in edit_report's
    # notes and at turn_end, so the report is checked once.
    provenance_check: Callable[[Any], list[str]] | None = None
    # The text edit_report and write_report add after the document layout, when the analysts'
    # wording (figure handles, receipts) does not describe this role's report (the reviewer's).
    edit_description: str | None = None
    # The turn's other reports (C3): briefs by id, in filing order (the lead's cycle shares its
    # dict here). `brief_ids` names the briefs its report kind may write (``write_report(report=<id>)``
    # creates one); a tool brief is filed by `author_chain`. `locked` is set when `turn_end` accepts.
    briefs: dict[str, BriefReport] = field(default_factory=dict)
    brief_ids: tuple[str, ...] = ()
    locked: bool = False
    # Handles a brief may name beyond `receipts` (what reached the unit by message).
    viewable: Callable[[str], bool] | None = None
    # The report class whose jobs judge the result report (``agents.report_jobs``, row RC0): the
    # unit definition's report kind, or ``verdict`` for the co-lead.
    report_class: str = "analyst_report"


#: The report fields the provenance check reads: prose a claim can be made in. ``status`` is an
#: instruction, not a claim; a brief is a report of its own.
_CLAIM_FIELDS: tuple[str, ...] = ("summary", "findings", "uncertainty", "answer")


def report_citations(turn: Any, report: Any) -> Any:
    """The citation pass over a result report (``provenance.BindingResult``), one pass for two jobs
    (:func:`citations_resolve`, :func:`citations_evidence`), computed once per pipeline run
    (``turn.memo``): each cited receipt resolves and is re-hashed, and every citation is checked (a
    number typed outside one is text, value boxes 2026-11-28). The report holder's own check when it has
    one (the reviewer's nested prose, ``provenance_check``; the librarian's findings, ``citations``),
    else the report's claim fields against the workspace's receipts; nothing without receipts."""
    from auto_research.provenance.bindings import BindingResult

    memo = getattr(turn, "memo", None)
    key = ("citations", id(report))
    if memo is not None and key in memo and memo[key][0] is report:
        return memo[key][1]
    holder = getattr(turn, "report", None)
    custom = getattr(holder, "provenance_check", None) or getattr(holder, "citations", None)
    receipts = getattr(holder, "receipts", None)
    if report is None:
        result = BindingResult()
    elif custom is not None:
        result = custom(report)
    elif receipts is None:
        result = BindingResult()
    else:
        prose_fields = getattr(holder, "prose_fields", ANALYST_REPORT_FIELDS)
        fields = {
            name: getattr(report, name, None)
            for name in _CLAIM_FIELDS
            if name in prose_fields or name in ("summary", "findings")
        }
        result = check_report_fields(fields, receipts, own_source=getattr(holder, "receipt_source", None))
    if memo is not None:
        memo[key] = (report, result)
    return result


def citations_resolve(turn: Any, report: Any) -> list[str]:
    """Job ``resolve``: each citation names a receipt of the run that reads as written (its bytes as
    minted, a reference reaching one value, a quote found in a receipt with text, no stray markup)."""
    return report_citations(turn, report).by_job("resolve")


def citations_evidence(turn: Any, report: Any) -> list[str]:
    """Job ``evidence``: every citation names what may stand behind it (the producer rule, the citable
    scope, unflagged receipts, papers attributed with their place, a quote from a text the tool
    declares and never its log)."""
    return report_citations(turn, report).by_job("evidence")


def _citation_lookup(turn: Any) -> Any:
    """The receipts the citation pass read (:func:`report_citations`): the workspace's ``receipts``,
    the reviewer's ``lookup`` on the turn, or the librarian's ``scope``; ``None`` when none is held."""
    holder = getattr(turn, "report", None)
    for lookup in (getattr(holder, "receipts", None), getattr(turn, "lookup", None), getattr(holder, "scope", None)):
        if lookup is not None:
            return lookup
    return None


def _placed_citations(report: Any) -> list[tuple[str, str, Any]]:
    """Every citation a report's texts hold, in field order: ``(where, as written, the parsed cite)``,
    ``where`` naming the field (a list item by its number, ``finding 2``) and the line and column the
    citation starts at (``summary, line 1:14``)."""
    from auto_research.provenance.syntax import parse

    data = report.model_dump(mode="json") if hasattr(report, "model_dump") else {}
    placed: list[tuple[str, str, Any]] = []

    def walk(value: Any, names: list[str]) -> None:
        if isinstance(value, str):
            for cite in parse(value).cites:
                line = value.count("\n", 0, cite.start) + 1
                column = cite.start - (value.rfind("\n", 0, cite.start) + 1) + 1
                placed.append((f"{' '.join(names)}, line {line}:{column}", value[cite.start:cite.end], cite))
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, [*names, str(key)])
        elif isinstance(value, list):
            single = names[-1][:-1] if names and names[-1].endswith("s") else (names[-1] if names else "item")
            for index, item in enumerate(value, 1):
                walk(item, [*names[:-1], f"{single} {index}"])

    walk(data, [])
    return placed


def _same_citation(cite: Any, binding: Any) -> bool:
    """Whether a parsed citation is the bound one (``self:`` resolved to the writer's source)."""
    if (cite.start, cite.pointer, cite.quote) != (binding.start, binding.pointer, binding.quote):
        return False
    return cite.handle == binding.handle or (
        cite.handle.startswith("self:") and binding.handle.endswith(":" + cite.handle.split(":", 1)[1]))


def _shown_receipts(report: Any) -> list[tuple[str, str]]:
    """``(how the report names it, handle)`` for each receipt a report shows whole: the reviewer's
    figures (handles) and receipt tables (``ReviewerTable.receipt``), each drawn in its box like a
    value (main's call D2 on row 7). A worker's or lead's figure is a catalog entry, never shown."""
    shown = [(f"Figure {k}, {{{{{h}}}}},", h) for k, h in enumerate(getattr(report, "figures", None) or [], 1)
             if isinstance(h, str)]
    shown += [(f"Table {k}, {{{{{t.receipt}}}}},", t.receipt)
              for k, t in enumerate(getattr(report, "tables", None) or [], 1) if getattr(t, "receipt", None)]
    return shown


#: What every lineage refusal says of the chain, and where a value that reaches the store comes from.
_NO_STORE_END = ("{named} is evidence from {tool}, and its chain reaches no store object: {tool}, and every "
                 "call whose result it took, read no store record and wrote none. ")
_FROM_THE_STORE = ("an analyst runs a tool on a store record, or on a result of a call that read one; a parent "
                   "asks a child for that run in its brief")


def citations_lineage(turn: Any, report: Any) -> list[str]:
    """Job ``evidence``, the lineage job (value boxes row 6): every citation in the evidence box
    (``provenance.boxes.box_of``) has a chain that reaches a store object (``boxes.lineage``, over
    the run's whole store: view is global, so a reviewer citing a worker's value walks the worker's
    chain), and so does every figure and receipt table the report shows whose receipt a toolkit tool
    produced (unflagged evidence, the box the page draws it in: main's call D2). Each one whose chain
    reaches none is refused, named where it is written (field, line and column) and as written, with
    what to cite instead, unless every call on its chain took only chosen inputs (``boxes.lineage``:
    then it is a choice, user ruling 6, 2026-11-28; a shown receipt's box is ``render.receipt_box``'s). A choice, a fixed value, a paper value and a
    whole-receipt cite in prose are not walked; nor is a citation of a receipt the citation pass already refused (its fix comes
    first, and ``turn_end`` is refused anyway: the next one walks it), nor a figure or table that is
    no toolkit evidence (the render job names it)."""
    import re

    from auto_research.provenance.boxes import Box, box_of
    from auto_research.report.render import receipt_box

    checked = report_citations(turn, report)
    shown = _shown_receipts(report)
    if not checked.bindings and not shown:
        return []
    lookup = _citation_lookup(turn)
    if lookup is None:  # a pass that found citations read receipts; losing them here is our fault
        raise RuntimeError("citations_lineage: the turn holds citations but no receipts to walk")
    store = getattr(lookup, "store", lookup)
    refused = " ".join(checked.problems)
    placed = _placed_citations(report)
    unreached: list[tuple[str, Any, str]] = []  # (where and how the report names it, its receipt, the fix)
    for binding in checked.bindings:
        if re.search(rf"(?<![\w:.-]){re.escape(binding.handle)}(?![\w])", refused):
            continue
        boxed = box_of(lookup, binding)
        if boxed.box is not Box.EVIDENCE or boxed.store_object is not None:
            continue
        at = next((i for i, (_, _, cite) in enumerate(placed) if _same_citation(cite, binding)), None)
        named = (f"{placed[at][0]}: {placed[at][1]}" if at is not None
                 else f"{{{{{binding.handle}#{binding.pointer}}}}}" if binding.pointer is not None
                 else f'{{{{{binding.handle} "{binding.quote}"}}}}')
        if at is not None:
            placed.pop(at)  # the same citation written twice is named at each place
        unreached.append((named, store.get(binding.handle), (
            f"Rest the claim on a value whose chain reaches the store: {_FROM_THE_STORE}. To name this result "
            f"without resting a claim on it, cite it whole as {{{{{binding.handle}}}}}.")))
    for named, handle in shown:
        receipt = store.get(handle)
        # The box the page draws it in (one decision, ``render.receipt_box``): only evidence is walked.
        boxed = receipt_box(lookup, receipt) if receipt is not None else None
        if boxed is not None and boxed.box is Box.EVIDENCE and boxed.store_object is None:
            what = "figure" if named.startswith("Figure") else "table"
            unreached.append((named, receipt, (
                f"Show a {what} made from the store: {_FROM_THE_STORE}. Or take this one out of {what}s.")))
    problems: list[str] = []
    for named, receipt, fix in unreached:
        tool = receipt.produced_by.rsplit(".", 1)[-1] if receipt is not None else "its tool"
        text = _NO_STORE_END.format(named=named, tool=tool) + fix
        if text not in problems:
            problems.append(text)
    return problems


def figure_files(turn: Any, report: Any) -> list[str]:
    """Job ``resolve`` at ``turn_end``: each placed figure's file is still on disk, for every role."""
    problems: list[str] = []
    for index, figure in enumerate(getattr(report, "figures", None) or [], 1):
        if not hasattr(figure, "path"):
            continue  # a figure *handle* (the reviewer's); its receipt is re-hashed by its own check
        path = Path(str(figure.path))
        if not path.is_file():
            problems.append(
                f"Figure {index} ({getattr(figure, 'caption', '')}) points at {path}, which is not a file "
                "on disk. Place another figure from your catalog by its label, or take its line out "
                "of # figures."
            )
    return problems


def figures_in_catalog(turn: Any, report: Any) -> list[str]:
    """Job ``resolve`` at a write: each placed figure line names a figure of the catalog."""
    workspace = turn.report
    if not _is_figured(workspace.report_model):
        return []
    return _figure_problems(workspace, [c.model_dump(mode="json") for c in getattr(report, "cited_figures", None) or []])


def report_provenance_problems(workspace: "ReportWorkspace | None", report: Any) -> list[str]:
    """A result report's ``resolve`` and ``evidence`` problems at ``turn_end`` read on their own: a
    placed figure whose file is gone, then the citation pass's problems."""
    if workspace is None or report is None:
        return []
    from auto_research.guard.jobs import UnitTurn

    turn = UnitTurn(report=workspace)
    return figure_files(turn, report) + list(report_citations(turn, report).problems)


# Matches a numbered figure reference in prose — "Figure 1", "Fig. 2", "Fig 3", "figs 4" —
# the convention the model is told to use ("refer to the k-th as 'Figure k'"). Word-boundary
# anchored so it never fires inside words like "configure".
_FIGURE_REF_RE = re.compile(r"\bfig(?:ure)?s?\.?\s*(\d+)", re.IGNORECASE)


def _referenced_figure_numbers(*texts: str | None) -> set[int]:
    """Figure numbers the prose refers to (e.g. {1, 2} for a report that says "Figure 1 … Fig. 2")."""
    numbers: set[int] = set()
    for text in texts:
        if not text:
            continue
        for match in _FIGURE_REF_RE.findall(text):
            try:
                numbers.add(int(match))
            except ValueError:  # pragma: no cover — regex guarantees digits
                pass
    return numbers


def resolve_figure_citations(
    cited: Sequence[FigureCitation], catalog: Mapping[str, list[FigureRef]]
) -> tuple[list[FigureRef], list[str]]:
    """Resolve ``{source, index}`` citations to real ``FigureRef``s against ``catalog``.

    Out-of-range / unknown-source citations are dropped with a note (never fatal); a figure
    cited twice keeps its first placement (first-wins). Returns ``(figures, drop_notes)`` — the
    ordered resolved list (report-local Figure 1..M) and human-readable drop reasons.
    """
    figures: list[FigureRef] = []
    notes: list[str] = []
    seen: set[tuple[str, str]] = set()
    for c in cited:
        lst = catalog.get(c.source)
        if lst is None:
            have = ", ".join(k for k, v in catalog.items() if v) or "none"
            notes.append(f"{c.source}:{c.index} — unknown source (citable sources: {have})")
            continue
        if not (1 <= c.index <= len(lst)):
            notes.append(f"{c.source}:{c.index} — out of range (source '{c.source}' has {len(lst)})")
            continue
        fig = lst[c.index - 1]
        key = (str(fig.path), fig.sha256)
        if key in seen:
            continue
        seen.add(key)
        figures.append(fig)
    return figures, notes


TURN_END_TOOL = "turn_end"


def turn_end_tool_def() -> dict:
    """Definition for ``turn_end`` — the universal terminal, validated before it is accepted (F5c).

    Every graph role that produces terminal material ends its turn by calling this. The harness
    then checks the material and either accepts (the loop ends) or **rejects with the reason**,
    which puts the model back in the loop with its remaining tools to fix what was named.

    Why a tool and not the absence of tool calls: a tool call means the same thing on all six
    vendors, and a finish-reason field does not — Z.AI reports a dropped inference as
    `network_error`, which the ecosystem maps to `stop`. It is also the design a research harness
    already ships (Inspect AI's `react()` runs "until the model calls a special `submit()` tool",
    injects a continuation when the model stops calling tools, and validates the submission).
    """
    return {
        "name": TURN_END_TOOL,
        "description": (
            "End your turn: you have finished the work and your material is complete. The harness "
            "checks it before accepting — if anything required is missing or malformed you get the "
            "specific reason back and stay in the loop with your tools, so fix what is named and "
            "call this again. Write your material with the tools first; this call submits it, it "
            "does not carry it. Free: calling it costs no tool budget."
        ),
        "strict": True,
        "input_schema": _strictify({
            "type": "object",
            "properties": {
                "summary": {
                    "type": "string",
                    "description": (
                        "One or two sentences on what you concluded and what a reader should do "
                        "with it. Recorded on the run ledger beside the accepted material."
                    ),
                },
            },
            "required": ["summary"],
        }),
    }


# `execute_turn_end` moved to `auto_research.guard.report` (Phase 3 step 1, B1); re-exported
# below by `__getattr__`.

#: The refusal every unit's validator gives a turn that wrote no report (worker, lead, reviewer,
#: librarian): returned alone, since nothing else can be checked yet.
NO_REPORT = (
    "No report has been written. Write it with write_report (or fill the empty draft "
    "with edit_report) — those calls are the only way your report is saved, and nothing "
    "is composed on your behalf."
)
#: The refusal of a report whose summary is empty (worker, librarian; the lead when it concludes).
EMPTY_SUMMARY = "The report's summary is empty. Write a 3–5-sentence briefing under # summary."
#: An analyst's failed report with an empty summary (main's ruling S2-11): it says what was attempted and
#: what blocked it.
EMPTY_FAILED_SUMMARY = ("The report declares status 'failed' and its summary is empty. Write under # summary "
                        "what you attempted and what blocked it.")


def written_texts(value: Any, label: str = "") -> Iterable[tuple[str, str]]:
    """``(label, text)`` for every string a report holds, labelled by its field path (``summary``,
    ``findings 2``, ``sections 1 body``; list items counted from 1)."""
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    if isinstance(value, str):
        yield label or "the report", value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from written_texts(item, f"{label} {key}".strip())
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value, 1):
            yield from written_texts(item, f"{label} {index}".strip())


def reserved_written(value: Any) -> list[str]:
    """Every ⟦ or ⟧ written in a report's texts outside a quote's span, each by its field and
    line:col (``provenance.bindings.reserved_problems``): the delimiters only the runtime draws
    around a value it shows a reader (rulings 2026-11-28), refused by every report class's parse
    job."""
    from auto_research.provenance.bindings import reserved_problems
    from auto_research.provenance.syntax import RESERVED

    return [problem for label, text in written_texts(value) if any(mark in text for mark in RESERVED)
            for problem in reserved_problems(text, label)]


def report_written(turn: Any, report: Any) -> list[str]:
    """Job ``parse`` at ``turn_end``: a report is written, and its texts hold no ⟦ or ⟧
    (:func:`reserved_written`). Nothing is composed on a unit's behalf (before F5, a loop that
    ended without one got a structured compose that sent the model the runtime-owned ``figures``
    tree, which is how four invented ``placeholder_*`` digests killed a slot): an unwritten report
    is a refusal with a reason, and nothing else can be checked yet. A brief (a ``BriefReport``) is
    judged on its value."""
    if report is None:
        return [NO_REPORT]
    return [
        *reserved_written(report.value if isinstance(report, BriefReport) else report),
    ]


def analyst_rules(turn: Any, report: Any) -> list[str]:
    """Job ``route`` of an analyst's report: a summary (a ``failed`` one saying what was attempted and
    what blocked it, main's ruling S2-11); ``succeeded`` lists findings; figures its own tools produced
    (its catalog's ``self`` slot) place one (a child's figures may be placed, never required: step 6a
    row S)."""
    workspace = turn.report
    problems: list[str] = []
    if not str(getattr(report, "summary", "") or "").strip():
        # A failed report still tells its parent what was tried and what stopped it (main's ruling S2-11).
        problems.append(EMPTY_FAILED_SUMMARY if getattr(report, "status", None) == "failed" else EMPTY_SUMMARY)
    if getattr(report, "status", None) == "succeeded" and not _filled(getattr(report, "findings", None)):
        # A4: the same door the lead's conclusion already has. A worker's results live in
        # findings, one per item with its receipts; run 32814459 filed a 'succeeded' worker report
        # whose 22,033-character summary held every result and whose findings were empty.
        problems.append(
            "The report declares status 'succeeded' and lists no findings. Write each result as a "
            "'- ' item under # findings, one item per result citing its receipts, and keep summary to "
            "the briefing; when the work could not be completed, declare status 'failed' and say "
            "in summary what blocked it."
        )
    uncited = len((getattr(workspace, "catalog", None) or {}).get("self") or ())
    if uncited and not getattr(report, "figures", None):
        problems.append(
            f"{uncited} figure(s) are in your catalog and the report places none. List the ones "
            "your findings rest on as lines under # figures, such as '- [self:1]'; each figure's "
            "[self:index] label is in the tool result that produced it."
        )
    return problems


#: The answer to a job (row RC2): its document's fields and its statuses (``AnswerReport``).
ANSWER_REPORT_FIELDS: tuple[str, ...] = ("status", "answer", "findings")
ANSWER_STATUS_VALUES: tuple[str, ...] = ("succeeded", "failed")
#: What the answer's report tools add after its layout.
ANSWER_DESCRIPTION = (
    "This is your answer to a job a unit asked you; your result report stands as filed. Write each value "
    "your answer rests on as a citation, in the forms the conventions give: a value a tool returned, "
    "{{handle#/key}}; a value a call was given, {{handle#/$args/<name>}} (it describes the call); a value a "
    'tool only printed, {{handle "exact text"}}; a paper\'s value with its place, '
    '{{lib:p4 "1.10 ± 0.08" Table 2}}. The asker reads each one in its box; a number typed outside a '
    "citation reads as plain text. A statement without a value cites what it rests on as {{handle}}. "
    "Rest each value on a receipt you produced or one a report you received cites. turn_end names each "
    "citation it cannot accept."
)


def answer_rules(turn: Any, report: Any) -> list[str]:
    """Job ``route`` of the answer to a job (row RC2): ``succeeded`` holds the answer or a finding;
    ``failed`` says why the job cannot be answered."""
    answer = str(getattr(report, "answer", "") or "").strip()
    if getattr(report, "status", None) == "succeeded" and not answer and not _filled(getattr(report, "findings", None)):
        return ["The answer declares status 'succeeded' and holds no answer. Write it under # answer, "
                "each value it rests on a citation, with the results it rests on as '- ' items under # findings."]
    if getattr(report, "status", None) != "succeeded" and not answer:
        return ["The answer declares status 'failed' and # answer is empty. Write under # answer why the job "
                "cannot be answered with what you have, so the unit that asked can plan its next step."]
    return []


def _result_problems(result_class: str, workspace: Any) -> list[str]:
    """The result report's ``turn_end`` jobs of ``result_class`` over ``workspace``, read on their own
    (its briefs are :func:`turn_brief_problems`'s): the problems' texts."""
    from auto_research.agents.report_jobs import class_jobs
    from auto_research.guard.jobs import RESULT, UnitTurn, run

    turn = UnitTurn(report=workspace)
    return [p.text for p in run([(RESULT, workspace.written_report, class_jobs(result_class))], "turn_end", turn)]


def analyst_report_problems(workspace: ReportWorkspace | None) -> list[str]:
    """An analyst's result report as its ``turn_end`` judges it (its class's jobs), texts."""
    return [] if workspace is None else _result_problems("analyst_report", workspace)


def _written_report(workspace: "ReportWorkspace | None") -> Any | None:
    """The report ``edit_report`` persisted for this round, or ``None`` if none was written.

    The single reader of a workspace's result, so "did this role produce a report" has one
    answer everywhere. ``None`` is the honest failure the caller acts on: nothing is composed
    on a model's behalf ([F6]).
    """
    return getattr(workspace, "written_report", None) if workspace is not None else None


#: How an analyst places a figure (A1): its own by ``[self:index]``, a child's by the child's name, as the
#: child's delivered report labels it (step 6a row S).
_FIGURE_SOURCE = (
    "Each figure line is '- [self:index]' for a figure your tools produced, by the label its tool result "
    "gives it, or '- [<child>:index]' for a figure a child's report placed, by the label its delivered "
    "report gives it. When your own tools produced figures, place at least one; turn_end checks this."
)

#: What the analysts' edit tools add after the layout: how numbers and figures are cited.
_ANALYST_EVIDENCE = (
    "Each tool result is labelled [receipt <handle>]. Write a value a tool returned as its reference, "
    "{{handle#/key}}, which the runtime fills in and boxes; a value a call was given (an identifier, a band, "
    "a setting) as {{handle#/$args/<name>}}, which describes how a result was made; a value a tool only "
    'printed as a quote, {{handle "exact text"}}. A typed number is plain text and supports no finding. A '
    "statement without a value cites what it rests on as {{handle}}. Compute any derived value with a tool. "
    "turn_end names each citation it cannot accept."
)


#: The co-lead's verdict (``ToolReviewVerdict``) as a document (RC3): it files the verdict in its
#: own loop and submits it with ``turn_end``, like every report.
VERDICT_BLOCKS: tuple[Block, ...] = (
    Block("approved", "approved", "bool",
          "true when you would trust the tool's output and it may be committed; false to reject it"),
    Block("issues", "issues", "list",
          "with approved false: one '- ' item per reason to reject, each specific and actionable; "
          "empty when you approve"),
    Block("checks_adequate", "checks_adequate", "bool",
          "false when a reason to reject lies in the tests themselves, else true"),
    Block("rationale", "rationale", "text", "the evidence your verdict rests on"),
    Block("commit_summary", "commit_summary", "line",
          "with approved true: one short imperative line naming what the tool adds; it becomes the "
          "commit subject"),
)
#: The verdict's fields, its report surface's ``prose_fields``.
VERDICT_FIELDS: tuple[str, ...] = tuple(b.field for b in VERDICT_BLOCKS)

#: The overseer's verdict on a spawn (``OverseerVerdict``) as a document: filed in its own loop and
#: submitted with ``turn_end``, like every report.
OVERSEER_BLOCKS: tuple[Block, ...] = (
    Block("approved", "approved", "bool",
          "true to let the spawn go as written; false to return it to the unit that asked for it"),
    Block("reasons", "reasons", "text",
          "with false, what to change in the brief or the grant, specific enough to act on; with true, "
          "what makes the cut sound, in a sentence or two"),
)
#: The overseer verdict's fields, its report surface's ``prose_fields``.
OVERSEER_FIELDS: tuple[str, ...] = tuple(b.field for b in OVERSEER_BLOCKS)


def report_blocks(prose_fields: Sequence[str], report_model: type | None = None) -> tuple[Block, ...]:
    """The document blocks of a report surface (A7): the analysts' (figures always), the co-lead's
    verdict's, else the reviewer's. A surface field with no block is a typo in a surface constant
    and raises."""
    from auto_research.schemas import OverseerVerdict, ToolReviewVerdict

    if report_model is None or _is_figured(report_model):
        blocks = blocks_for(prose_fields, ANALYST_BLOCKS, always=("cited_figures",))
    elif issubclass(report_model, ToolReviewVerdict):
        blocks = blocks_for(prose_fields, VERDICT_BLOCKS)
    elif issubclass(report_model, OverseerVerdict):
        blocks = blocks_for(prose_fields, OVERSEER_BLOCKS)
    elif issubclass(report_model, AnswerReport):
        blocks = blocks_for(prose_fields, ANSWER_BLOCKS)
    else:
        blocks = blocks_for(prose_fields, REVIEWER_BLOCKS)
    missing = set(prose_fields) - {b.field for b in blocks}
    if missing:  # pragma: no cover — caught at import by the tests
        raise ValueError(f"the report document has no block for {sorted(missing)}")
    return blocks


def _role_extra(prose_fields: Sequence[str], report_model: type | None, description: str | None) -> str:
    if description is not None:
        return description
    if report_model is not None and not _is_figured(report_model):
        return ""
    return f"{_FIGURE_SOURCE} {_ANALYST_EVIDENCE}"


def _role_status_values(prose_fields: Sequence[str], status_values: Sequence[str]) -> tuple[str, ...]:
    return tuple(status_values) if "status" in prose_fields else ()


def edit_report_tool_def(
    prose_fields: tuple[str, ...] = ANALYST_REPORT_FIELDS,
    status_values: tuple[str, ...] = ANALYST_STATUS_VALUES,
    report_model: type | None = None,
    description: str | None = None,
    briefs: Sequence[str] = (),
    specs: bool = False,
) -> dict:
    """Definition for ``edit_report`` — Edit over the report draft document (A7).

    ``prose_fields`` selects this role's blocks and must match the workspace's own ``prose_fields``;
    ``description`` (the reviewer's) replaces the analysts' evidence text after the edit text.
    ``briefs`` (the brief ids the role's report kind writes) and ``specs`` (the lead with authoring
    on, C3) add the ``report`` target and each brief's layout (:func:`_with_briefs`).
    """
    return _with_briefs(edit_tool_def(
        EDIT_REPORT_TOOL, report_blocks(prose_fields, report_model),
        _role_status_values(prose_fields, status_values),
        _role_extra(prose_fields, report_model, description),
    ), briefs, specs)


def write_report_tool_def(
    prose_fields: tuple[str, ...] = ANALYST_REPORT_FIELDS,
    status_values: tuple[str, ...] = ANALYST_STATUS_VALUES,
    report_model: type | None = None,
    description: str | None = None,
    briefs: Sequence[str] = (),
    specs: bool = False,
) -> dict:
    """Definition for ``write_report`` — Write the whole report draft document (A7)."""
    return _with_briefs(write_tool_def(
        report_blocks(prose_fields, report_model),
        _role_status_values(prose_fields, status_values),
        _role_extra(prose_fields, report_model, description),
    ), briefs, specs)


#: What each brief a unit writes is for, in the ``report`` argument (its receiver reads it verbatim).
_BRIEF_PURPOSE = {
    "tool_request": (
        "a capability the toolkit lacks, or a tool that misbehaves: the request goes to your parent "
        "with your report, and the unit that briefs the coding pipeline decides the package, the build "
        "and the checks. Write it only when the task needs one"),
}

_SPEC_TEXT = (
    "Each tool brief author_chain files (one per link, ids spec1, spec2, ...) is a report of its "
    "own: write or edit it the same way, with report set to its id. While its link's coding "
    "session runs, the coder reads each revision at its next turn as a diff, and the CI pipeline and the "
    "co-lead read the current version at each submission; the link's commit locks its brief, and "
    "turn_end locks every report of the turn. A brief's document:\n"
)


def _with_briefs(definition: dict, briefs: Sequence[str], specs: bool = False) -> dict:
    """Add the ``report`` target and each brief document's layout to a report tool (C3, §9.8):
    ``briefs`` the ids the unit writes with ``write_report`` (its report kind's), ``specs`` the tool
    briefs ``author_chain`` files."""
    if not briefs and not specs:
        return definition
    ids = [*briefs, *(["spec1, spec2, ... as author_chain lists them"] if specs else [])]
    # The briefs' layouts ride the ``report`` argument, so the tool's own description stays within
    # the 2048 characters an MCP client shows of it (the Claude CLI cuts the rest).
    definition["description"] += "\n\nA brief is a report too: the report argument says how to write one."
    parts = [
        f"The report to change: {RESULT_REPORT} (the default) for your report, or a brief's id "
        f"({'; '.join(ids)}) for that brief. A brief is a report of its own on the edge to the unit "
        "that receives it: write it with write_report and that id, edit it the same way; turn_end "
        "checks and locks every report of the turn."
    ]
    for brief_id in briefs:
        parts.append(f"The {brief_id} brief is {_BRIEF_PURPOSE[brief_id]}. Its document:\n"
                     + layout(BRIEF_TYPES[brief_id].blocks))
    if specs:
        parts.append(_SPEC_TEXT + layout(TOOLSPEC_BLOCKS))
    definition["input_schema"]["properties"]["report"] = {"type": "string", "description": "\n\n".join(parts)}
    return definition


def _is_figured(model: type) -> bool:
    """Whether a report model places figures by ``cited_figures`` (the analysts' reports)."""
    return isinstance(model, type) and issubclass(model, FiguredReport)


# -- write_report / edit_report: the report as one text document (A5/A7), and its notes (A2) -----
#
# One shared implementation (`agents/report_edit.py`) for every role: write_report replaces the
# draft document, edit_report replaces an exact match in it, and every reply shows the changed lines
# of the draft as stored. Each refusal names what is wrong and changes nothing. Parameter markup a
# model writes into a text field is saved as the text it is, by ruling (human, 2026-10-18: "make no
# special case").


def _filled(items: Sequence[Any] | None) -> list[Any]:
    """The items of a list field that say something (a blank finding is no finding)."""
    return [item for item in (items or []) if str(item).strip()]


def _findings_chars(findings: Sequence[Any] | None) -> int:
    """The characters ``findings`` holds: each item's text, or a literature finding's claim."""
    return sum(len(str(getattr(item, "claim", item)).strip()) for item in _filled(findings))


def report_shape_notes(
    summary: str | None,
    findings: Sequence[Any] | None,
    *,
    findings_required: bool,
    carries_results: bool = True,
    cite: str = "citing its receipts",
) -> list[str]:
    """Warnings on a report whose results sit in ``summary`` rather than ``findings`` (A1/A2).

    Never refusals. ``findings_required`` is whether ``turn_end`` will refuse this report with no
    findings (an analyst's or librarian's 'succeeded'): then an empty
    ``findings`` is named with that rule. Otherwise, by ruling (human, 2026-10-18), a summary longer
    than the findings combined draws a warning — for a report that carries results
    (``carries_results``: the callers pass ``findings_required``, so an honest 'failed', which has no
    results to move, draws none).
    ``cite`` says how this role's findings cite their support (receipts for the analysts, document
    handles for the librarian). Shown by ``edit_report`` on every save and by ``turn_end``
    (:func:`report_warnings`).
    """
    if findings_required and not _filled(findings):
        return [
            f"findings is empty. Write each result as a '- ' item under # findings, one item per result {cite}, and keep "
            "summary to the briefing; turn_end refuses this report while findings is empty."
        ]
    summary_chars = len(str(summary or "").strip())
    findings_chars = _findings_chars(findings)
    if carries_results and summary_chars > findings_chars:
        return [
            f"Warning: summary ({summary_chars} characters) is longer than findings "
            f"({findings_chars} characters combined). summary is a 3–5-sentence briefing; move "
            f"the results into findings, one item per result {cite}."
        ]
    return []


def _findings_required(workspace: ReportWorkspace, report: Any) -> bool:
    """turn_end's rule: an analyst report needs findings when it declares 'succeeded'."""
    return getattr(report, "status", None) == "succeeded"


def _shape_notes_for(workspace: ReportWorkspace, report: Any) -> list[str]:
    # A report carries results exactly where turn_end requires findings: an honest 'failed' has
    # none to move, so it draws no summary warning.
    required = _findings_required(workspace, report)
    return report_shape_notes(
        getattr(report, "summary", None), getattr(report, "findings", None),
        findings_required=required, carries_results=required,
    )


def report_warnings(workspace: "ReportWorkspace | None") -> list[str]:
    """The warnings ``turn_end`` adds for an analyst's written report (it files the report anyway)."""
    report = _written_report(workspace)
    if report is None or not _is_figured(workspace.report_model):
        return []
    return [note for note in _shape_notes_for(workspace, report) if note.startswith("Warning:")]


def _report_values(workspace: ReportWorkspace, report: Any | None) -> dict[str, Any]:
    """The draft's fields as JSON values, the ones the document renders."""
    if report is None:
        return {}
    # Only what the model wrote: a field left at its default (status 'failed') renders empty.
    dumped = report.model_dump(mode="json")
    return {
        b.field: dumped.get(b.field) if b.field in report.model_fields_set else None
        for b in _blocks(workspace)
    }


def _blocks(workspace: ReportWorkspace) -> tuple[Block, ...]:
    return report_blocks(workspace.prose_fields, workspace.report_model)


def report_document(workspace: ReportWorkspace, report: Any | None = None) -> str:
    """The draft as the one text document the model edits (A7)."""
    return render(_report_values(workspace, report if report is not None else workspace.written_report),
                  _blocks(workspace))


def _figure_problems(workspace: ReportWorkspace, citations: list[dict]) -> list[str]:
    """A placed figure the catalog does not hold, named by its line."""
    problems: list[str] = []
    for k, entry in enumerate(citations, 1):
        _, notes = resolve_figure_citations([FigureCitation.model_validate(entry)], workspace.catalog)
        problems.extend(f"# figures line {k}: {note}" for note in notes)
    return problems


def _draft_outline(workspace: ReportWorkspace, report: Any | None) -> str:
    # What an empty block reads as, where that is a decision: the default is a value too.
    unset = {
        "status": "reads as 'failed'", "accepted": "reads as false",
    }
    return outline(_report_values(workspace, report), _blocks(workspace), unset)


# `execute_edit_report` and `execute_write_report` moved to `auto_research.guard.report` (B1);
# re-exported below by `__getattr__`.


def _edit_brief(workspace: ReportWorkspace, arguments: Mapping[str, Any], tool: str) -> ToolOutcome:
    """Apply one write or edit to a brief of the turn (C3, §9.8): its schema decides, never its
    numbers. A brief the unit's report kind names (``workspace.brief_ids``) is created by its first
    write; a tool brief only by ``author_chain``."""
    target = str(arguments.get("report"))
    brief = workspace.briefs.get(target)
    if brief is None and target in workspace.brief_ids:
        brief = BriefReport(id=target, value=None)
    if brief is None:
        others = [*workspace.brief_ids, *(b for b in workspace.briefs if b not in workspace.brief_ids)]
        filed = f" and the briefs {', '.join(others)}" if others else ""
        return ToolOutcome(
            text=(
                f"{tool}: this turn has no report {target!r}. Its reports are {RESULT_REPORT} (your "
                f"report, the default){filed}."
            ),
            is_error=True,
        )
    if (tool == WRITE_REPORT_TOOL and not brief.type.receipted and brief.locked_by is None
            and not workspace.locked and not str(arguments.get("content") or "").strip()):
        # An empty write withdraws an open brief of the unit's own (a tool brief is withdrawn by its
        # chain, never here): the turn files without it and hands nothing on that edge.
        if workspace.briefs.pop(target, None) is None:
            return ToolOutcome(text=f"{tool}: brief {target} is not written, so there is nothing to withdraw.")
        return ToolOutcome(text=f"{tool}: brief {target} is withdrawn; the turn files without it and hands "
                                "nothing on for it. Write it again to file one.")
    if brief.locked_by is not None or (workspace.locked and target not in workspace.briefs):
        spec = brief.type.receipted
        return ToolOutcome(
            text=(
                f"{tool}: brief {target} is locked ({_LOCKED_BY.get(brief.locked_by or 'turn_end', brief.locked_by)}) "
                "and stands as it is"
                + (f"; view it as receipt {brief.receipt}" if brief.receipt else "")
                + (". Brief a further change as a new link with author_chain." if spec else ".")
            ),
            is_error=True,
        )
    result = change(brief.values() if brief.value is not None else {}, brief.blocks, tool, arguments)
    problems = list(result.problems)
    new = None
    if not problems:
        kept = ({"id": brief.value.id, "created_at": brief.value.created_at}
                if brief.value is not None and "created_at" in type(brief.value).model_fields else {})
        try:
            new = brief.type.model.model_validate({**result.values, **kept})
        except ValidationError as exc:
            problems.extend(brief_validation_problems(exc, brief.blocks))
    from auto_research.agents.report_jobs import brief_class, preview_problems, write_problems
    from auto_research.guard.jobs import Problem, grouped

    found = [Problem(target, "parse", p) for p in problems]
    if new is not None:
        found = write_problems(brief_class(target), target, BriefReport(id=target, value=new), workspace)
    if found:
        on_file = (f"\nBrief {target} on file reads:\n" + brief.document().rstrip("\n")
                   if brief.value is not None else f"\nBrief {target} is not written yet.")
        return ToolOutcome(
            text=f"{tool}: brief {target} is unchanged.\n" + "\n".join(grouped(found)) + on_file,
            is_error=True,
        )
    before = brief.sha256 if brief.value is not None else None
    brief.value = new
    workspace.briefs.setdefault(target, brief)
    name = getattr(new, "proposed_tool_name", None)
    lines = reply_lines(tool, result, brief.document())
    lines.append(
        f"Brief {target}{f' ({name})' if name else ''} is version {brief.sha256[:8]}"
        + (" (unchanged)" if brief.sha256 == before else "")
        + ("; its running coding session reads this version: the coder at its next turn, as a "
           "diff, and the CI pipeline and the co-lead at the next submission." if brief.bound else ".")
    )
    if brief.stranded:
        lines.append(
            f"No link can open brief {target} any more, so turn_end locks it as written, as what "
            "was never attempted."
        )
    elif (ahead := preview_problems(brief_class(target), target, brief, workspace)):
        lines.append("turn_end will refuse until these are fixed:")
        lines.extend(grouped(ahead))
    return ToolOutcome(text="\n".join(lines))


def brief_validation_problems(exc: ValidationError, blocks: Sequence[Block]) -> list[str]:
    """A brief's model refusing its blocks, one clean reason per block (its lines are checked as
    they are parsed, so what is left is a block missing, or a rule across blocks)."""
    names = {b.field: b.name for b in blocks}
    required = {b.field for b in blocks if b.required}
    problems: list[str] = []
    for err in exc.errors():
        loc = err.get("loc") or ()
        block = names.get(str(loc[0])) if loc else None
        msg = str(err.get("msg", "")).removeprefix("Value error, ")
        if block is None:
            problems.append(f"the brief does not validate: {msg}.")
        elif str(loc[0]) in required and err.get("type") == "missing":
            problems.append(f"the brief does not validate: # {block} is not written; this brief needs it, "
                            "with the line [] when there is none.")
        elif err.get("type") == "missing" or err.get("type", "").endswith("too_short"):
            problems.append(f"the brief does not validate: # {block} is empty; this brief needs it.")
        else:
            problems.append(f"the brief does not validate: # {block}: {msg}.")
    return problems


_SPEC_ID = re.compile(r"^spec([1-9][0-9]*)$")


def depends_on_problems(brief_id: str, dependencies: Sequence[Any], chain: Iterable[str]) -> list[str]:
    """A tool brief's ``depends_on`` links that name no earlier link of its chain (row RC1): a link is
    a brief id (``spec<n>``) filed before ``brief_id`` in the same turn's chain. A committed tool is
    named by ``tool`` and taken as written."""
    own = _SPEC_ID.match(brief_id)
    earlier = [b for b in chain if (m := _SPEC_ID.match(b)) and (own is None or int(m[1]) < int(own[1]))]
    return [
        f"# depends_on line {k}: {dependency.link!r} is not an earlier link of this chain (its earlier "
        f"links: {', '.join(earlier) or 'none'}); name an earlier link by its brief id, or a tool "
        'already committed as {"tool": "<name>"}.'
        for k, dependency in enumerate(dependencies, 1)
        if dependency.link is not None and dependency.link not in earlier
    ]


def _stripped(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return [_stripped(v) for v in value]
    if isinstance(value, dict):
        return {k: _stripped(v) for k, v in value.items()}
    return value


def _as_brief_value(spec: Any) -> tuple[Any | None, list[str]]:
    """``spec`` as its brief document reads it back (C3), or what does not survive the trip.

    A value filed through ``author_chain`` that the document would change or refuse — a ':' in a
    check's kind, a text line written as a '# ' header — is refused at filing, by field, so no later
    edit changes what the lead filed without saying so. Surrounding whitespace is normalised.
    """
    filed = spec.model_dump(mode="json")
    document = render({b.field: filed.get(b.field) for b in TOOLSPEC_BLOCKS}, TOOLSPEC_BLOCKS)
    values, problems = parse_document(document, TOOLSPEC_BLOCKS)
    if problems:
        return None, problems
    try:
        back = type(spec).model_validate({**values, "id": spec.id, "created_at": spec.created_at})
    except ValidationError as exc:
        return None, [f"the brief does not read back: {exc}"]
    returned = back.model_dump(mode="json")
    lost = [b.field for b in TOOLSPEC_BLOCKS
            if _stripped(filed.get(b.field)) != _stripped(returned.get(b.field))]
    return (None, [
        f"{field} reads back differently from its brief document; rephrase it (a text line that "
        "reads as a '# ' block header)" for field in lost
    ]) if lost else (back, [])


def _brief_viewable(workspace: ReportWorkspace | None) -> Callable[[str], bool]:
    """What a brief may name: any receipt of the run (view is global, ruling 2026-10-27: a brief names
    results so its reader opens them; citing stays scoped), one rule for every brief kind. Read from
    the run's store behind the unit's lookup; with no store, the workspace's own ``viewable``."""
    scope = getattr(workspace, "receipts", None)
    store = getattr(scope, "store", scope)
    if store is not None and callable(getattr(store, "get", None)):
        return lambda h: store.get(h) is not None
    extra = getattr(workspace, "viewable", None)
    return lambda h: bool(extra is not None and extra(h))


def brief_problems(brief: BriefReport, viewable: Callable[[str], bool]) -> list[str]:
    """A brief's validator (C3, §9.8): the handles its text fields name are receipts of this run the
    unit can open (its type's ``texts``). Its schema is checked on every edit, a ⟦ or ⟧ by its
    class's parse job (:func:`report_written`); its numbers are prescriptions, so nothing grounds
    them."""
    from auto_research.provenance.refs import brief_handle_problems

    texts = {}
    for name in brief.type.texts:
        value = getattr(brief.value, name, "") or ""
        # A typed line names a receipt by its ``handle`` (a job's ``start_from``, RC2), cited as a handle is.
        texts[name] = ("\n".join(str(getattr(c, "description", None) or "") + (
                                     f" {{{{{c.handle}}}}}" if getattr(c, "handle", None) else "") for c in value)
                       if isinstance(value, list) else str(value))
    return [p for name, text in texts.items()
            for p in brief_handle_problems(name, text, viewable)]


def brief_handles(turn: Any, brief: BriefReport) -> list[str]:
    """Job ``resolve`` of every brief: the handles its text fields name are receipts of the run."""
    return brief_problems(brief, _brief_viewable(turn.report))


def depends_on_links(turn: Any, brief: BriefReport) -> list[str]:
    """Job ``resolve`` of a tool brief at a write: each ``depends_on`` link is an earlier link of its
    chain."""
    return depends_on_problems(brief.id, getattr(brief.value, "depends_on", None) or [],
                               getattr(turn.report, "briefs", None) or {})


def bound_name(turn: Any, brief: BriefReport) -> list[str]:
    """Job ``route`` of a tool brief at a write: while its link's coding session runs, its tool's name
    and package stay as bound. The branch, the submission snapshots and the coder's view of the
    package are keyed by these (ruling (b), C3)."""
    filed = (getattr(turn.report, "briefs", None) or {}).get(brief.id)
    if filed is None or not filed.bound or filed.value is None:
        return []
    return [
        f"# {name} stays {getattr(filed.value, name)!r} while this link's coding session runs; brief a "
        "different tool as a new link with author_chain."
        for name in ("proposed_tool_name", "target_domain")
        if getattr(brief.value, name) != getattr(filed.value, name)
    ]


class CodingProgramDoesNotStart(RunIncident):
    """A coder member's coding program did not start for the second time in the run (ruling C3,
    follow-ups review): every link would fail the same way, so it is the run's incident
    (``units.pipeline.Chain.advance`` raises it after closing that link)."""


def _unanswered(exc: BaseException) -> bool:
    """Whether a store call's exception says the store did not answer: the connection failed, timed
    out or closed, or the store answered with a server error (5xx). A refusal the store answered (a
    403), a malformed parameter or our own bug is not one, and stays what it is."""
    from botocore.exceptions import ClientError, HTTPClientError
    from botocore.exceptions import ConnectionError as TransportError

    if isinstance(exc, (TransportError, HTTPClientError, ConnectionError, TimeoutError)):
        return True
    status = (getattr(exc, "response", None) or {}).get("ResponseMetadata", {}).get("HTTPStatusCode")
    return isinstance(exc, ClientError) and isinstance(status, int) and status >= 500


async def brief_records(turn: Any, brief: BriefReport) -> list[str]:
    """Job ``resolve`` of a brief at ``turn_end``: each ``validation_data`` record (a job's ``start_from``
    record, RC2) is an object version
    the store holds, read through the unit's view of the store's records (``turn.records``; its admin
    client retries as configured), off the event loop. A unit holding no store keys checks nothing here
    (the CI pipeline checks every record before a test runs); a store that does not answer is
    :class:`StoreUnreachable`."""
    from auto_research.store.records import RetiredText, StoreUnreachable

    records = [(name, k, record) for name in ("validation_data", "start_from")
               for k, record in enumerate(getattr(brief.value, name, None) or [], 1)
               if getattr(record, "store", None) is not None]
    view = getattr(turn, "records", None)
    if not records or view is None:
        return []
    problems: list[str] = []
    for name, k, record in records:
        fields = {part: getattr(record, part) for part in ("store", "bucket", "key", "version_id")}
        try:
            missing = await asyncio.to_thread(view.version_problem, f"{name} line {k}", fields)
        except Exception as exc:
            if not _unanswered(exc):
                raise
            raise StoreUnreachable(f"the store did not answer the check of {record.store} {record.bucket}/"
                                   f"{record.key} ({type(exc).__name__}: {exc})") from exc
        if isinstance(missing, RetiredText):  # the human retired its product: the store's own words
            problems.append(f"# {missing.removeprefix('argument ')}.")
        elif missing is not None:
            problems.append(
                f"# {name} line {k}: store {record.store!r} holds no version {record.version_id!r} "
                f"of {record.bucket}/{record.key}; name a record as the catalog query lists it.")
    return problems


async def depends_on_tools(turn: Any, brief: BriefReport) -> list[str]:
    """Job ``resolve`` of a tool brief at ``turn_end``: each ``depends_on`` tool is a tool committed to
    the unit's coding pipeline's target toolkit (``turn.pipeline_target``; its authoring branch,
    ``toolkit_contract.committed_tools``, read off the event loop). Only a unit holding a pipeline
    files a tool brief, so a turn that names ``depends_on`` tools with no target is a wiring fault
    of ours: raised (the unit's recorded failure), never passed as checked."""
    named = [(k, d.tool) for k, d in enumerate(getattr(brief.value, "depends_on", None) or [], 1)
             if d.tool is not None]
    if not named:
        return []
    contract = getattr(turn, "pipeline_target", None)
    if contract is None:
        raise RuntimeError(f"brief {brief.id}: its depends_on tools have no coding-pipeline target to be "
                           "checked against (UnitTurn.pipeline_target unset)")
    from auto_research.toolkit_contract import committed_tools
    committed = await asyncio.to_thread(committed_tools, contract)
    return [f'# depends_on line {k}: {{"tool": "{tool}"}} is not a tool committed to {contract.name}; name '
            'a committed tool as its manifest names it, or an earlier link of this chain as {"link": "spec<n>"}.'
            for k, tool in named if tool not in committed]


def dependency_states(brief: BriefReport, briefs: Mapping[str, BriefReport]) -> list[str]:
    """Each earlier link a tool brief's ``depends_on`` names, with its state as a fact for the coder
    and the co-lead (user ruling 6, 2026-11-23): ``spec1: committed``, or ``spec1: not committed``
    (its link ended without a commit, or has not opened); the dependent link goes on as briefed."""
    lines = []
    for dependency in getattr(brief.value, "depends_on", None) or []:
        if dependency.link is not None:
            filed = briefs.get(dependency.link)
            state = "committed" if filed is not None and filed.locked_by == "commit" else "not committed"
            lines.append(f"{dependency.link}: {state}")
    return lines


def turn_brief_problems(workspace: ReportWorkspace | None) -> list[str]:
    """Every open brief's ``turn_end`` jobs read on their own, each text led by ``brief <id>: `` (a
    locked brief was checked at its lock; a stranded one is never handed on, so it blocks nothing)."""
    if workspace is None:
        return []
    from auto_research.agents.report_jobs import brief_class, class_jobs
    from auto_research.guard.jobs import UnitTurn, run

    turn = UnitTurn(report=workspace)
    reports = [(b.id, b, class_jobs(brief_class(b.id))) for b in workspace.briefs.values()
               if b.locked_by is None and not b.stranded]
    return [f"brief {p.report}: {p.text}" for p in run(reports, "turn_end", turn)]


# `lock_turn_reports` moved to `auto_research.guard.report` (B1); re-exported below by
# `__getattr__`.


# ----------------------------------------------------------------------------
# Lead-only tool-authoring tools (§9.3, B-topology). The analyst lead drives a live
# AuthoringSession: it steers the coder (message to the coder, E12), submits to the deterministic
# gate + provider-decorrelated co-lead review (submit_for_review), and — slice 4 — debates a review challenge
# (respond_to_review). Masked to the lead alone (a session is wired only on its provider).
# ----------------------------------------------------------------------------

SUBMIT_TOOL = "submit_for_review"
RESPOND_TO_REVIEW_TOOL = "respond_to_review"


def submit_tool_def() -> dict:
    """Lead-only: run the gate + co-lead review over the coder's current work; commit on
    gate-pass ∧ review-pass (the lead never self-approves)."""
    return {
        "name": SUBMIT_TOOL,
        "description": (
            "Submit the coder's current work to the toolkit's CI pipeline and the independent "
            "co-lead review. The pipeline is mechanical (its jobs: change scope, environments, "
            "no-fabrication, structure, minting, the change's own tests, and the toolkit's earlier "
            "fast tests, which the change keeps passing) — you satisfy it by fixing the code through "
            "message to the coder. The review judges whether the plan and its tests are right and "
            "strict enough. On pipeline-pass AND review-pass the tool is committed automatically; "
            "approval rests with the pipeline and the co-lead. If the pipeline fails, fix and submit "
            "again; if the review rejects, either message the coder to address "
            "it or respond_to_review to debate it. This is the ONLY way to finish: your authored "
            "tool is committed solely through this call — if your turn ends without calling it (or "
            "respond_to_review), the work is discarded as a failure. When the tool and its tests are "
            "right, call it; if after your best effort it genuinely cannot be made mergeable, say so "
            "explicitly in one line rather than stopping silently. While the coder is still "
            "working, this first waits for it to stop, then runs the CI pipeline. Takes no arguments."
        ),
        "input_schema": {"type": "object", "properties": {}},
    }


def _fmt_s(seconds: float | None) -> str:
    """``95`` → ``1m35s``; the unit a lead reads to pace itself."""
    if seconds is None:
        return "?"
    seconds = int(round(seconds))
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}m{secs:02d}s" if minutes else f"{secs}s"


async def execute_coder_message(
    session: Any, text: str, *, mid_turn: bool = False
) -> ToolOutcome:
    """Deliver the lead's ``message(to="coder")`` and **return at once** — the one lead->coder
    path (B3; ``drive_coder`` until E12 folded it into ``message``).

    The coder works beside the lead rather than under it. A real link's turn takes minutes, and
    the lead used to spend all of them blocked inside this call — unable to read the diff it had
    just asked for, or to think about the next link. It now gets the text acknowledged and keeps
    its turn; `wait_for_reply` parks until the coder has something to say, and
    `submit_for_review` stays **blocking** by ruling (the gate runs pytest twice through a
    blocking `subprocess.run`, and the CI framing says you wait for the ticket).

    **A working coder is reached too**, and the session picks the primitive. By default the text is
    **queued** for the coder's next turn; ``mid_turn`` steers it into the running one (Codex
    `turn_steer`, or a second `query()` on the Claude SDK's live client), and so does any text sent
    while the coder has an open question, because that text is most likely the answer. Queued is
    the default because slot 6 (2026-09-15) steered its coder 47 times mid-turn: steering had
    become the lead's way of staying busy while it had no way to wait.

    A session that predates B — a test double's — has no `send`, so this falls back to the
    blocking call.
    """
    instructions = (text or "").strip()
    if not instructions:
        return ToolOutcome(
            text="message to the coder needs text: what the coder should do next.", is_error=True
        )
    if not hasattr(session, "send"):
        response = await session.drive(instructions)
        return ToolOutcome(
            text=(response or "").strip()
            or "(coder produced no narration; inspect the worktree with read_file, or "
            "submit_for_review to run the CI pipeline.)"
        )
    outcome = await session.send(instructions, mid_turn=bool(mid_turn))
    if outcome == "answered":
        text = (
            "Delivered inside the turn the coder is running, as the answer to its question. "
            "Call wait_for_reply to hear back."
        )
    elif outcome == "steered":
        text = (
            "Delivered inside the turn the coder is running; it changes course without stopping. "
            "Call wait_for_reply to hear back."
        )
    elif outcome == "queued":
        text = (
            "Queued: the coder is mid-turn, so this becomes its next turn when the current one "
            "ends. Call wait_for_reply to hear when that turn ends."
        )
    else:
        text = (
            "Sent; the coder is working on it now and you keep your turn. Read the library, plan "
            "the next link or draft your report, and call wait_for_reply when you are ready to hear "
            "back — it returns as soon as the coder stops or asks you something."
        )
    return ToolOutcome(text=text)


def wait_for_reply_tool_def(*, spawn: bool = True) -> dict:
    """Definition for ``wait_for_reply`` — park until something reaches this seat (E12).

    One wait for every seat. For the lead while a coder is working it also returns when the
    coder's turn ends, which is what ``wait_coder`` was before the channel generalised it.
    """
    floor, default, maximum = coder_wait_limits_s()
    return {
        "name": WAIT_FOR_REPLY_TOOL,
        "description": (
            "Wait for a reply. Returns as soon as a message reaches you — the human's answer, "
            "another member's text, " + ("a child unit's report, " if spawn else "")
            + "the answer to a job you asked, a notice "
            "that a member you resumed ended its turn, a human steer — or, while a coder is "
            "working for you, when its turn ends (with its narration); otherwise after timeout_s, saying what is still outstanding. Waiting "
            "costs nothing while it waits, so prefer long waits: the default is "
            f"{default}s, anything under {floor}s is raised to {floor}s, and the longest is "
            f"{maximum}s. Call it when you have nothing else to do, and read the time it reports "
            "to pace yourself."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "timeout_s": {
                    "type": "integer",
                    "description": (
                        f"Longest to wait, in seconds (default {default}, raised to at least "
                        f"{floor}, at most {maximum}). It returns earlier on any event."
                    ),
                },
            },
            "required": [],
        },
    }


def _wait_timeout(arguments: Mapping[str, Any]) -> tuple[int, str]:
    """The timeout a wait actually uses, and a note when it differs from the one asked for."""
    floor, default, maximum = coder_wait_limits_s()
    raw = arguments.get("timeout_s")
    try:
        requested = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        requested = default
    if requested < floor:
        return floor, f" (asked {requested}s, raised to the {floor}s minimum)"
    if requested > maximum:
        return maximum, f" (asked {requested}s, lowered to the {maximum}s maximum)"
    return requested, ""


def _coder_clock(session: Any) -> str:
    """How long the coder has been on its current turn, for the lead to pace itself."""
    elapsed = getattr(session, "current_instruction_elapsed_s", lambda: None)()
    if elapsed is None:
        return f"coder {getattr(session, 'drive_status', 'idle')}"
    return f"coder working, {_fmt_s(elapsed)} into its current turn"


def _read_coder_news(session: Any) -> tuple[list[str], bool, bool]:
    """Everything the coder has for the lead right now, consumed once.

    Returns ``(parts, failed, turn_read)`` — ``turn_read`` is whether a finished turn's narration
    was among them, which is what decides the closing line a wait adds.
    """
    parts: list[str] = []
    failed = False
    turn_read = False
    if getattr(session, "has_unread_result", lambda: False)():
        turn_read = True
        text, error = session.take_drive_result()
        if error is not None and getattr(session, "start_failed", None) is not None:
            failed = True
            parts.append(_start_failed_text(session))
        elif error is not None:
            failed = True
            # The coder DIED and the lead is told so. On 2026-09-09 a Claude-harness session
            # whose credential ran out returned the CLI's own billing string with `is_error`
            # discarded, and the lead spent three drives steering a corpse at $0 before giving
            # up — then recorded the failure with a confidently wrong cause.
            parts.append(
                f"The coder session FAILED and is not usable: {error}\n"
                "This is a harness or credential fault, not something to steer around: write "
                "your report and say what happened."
            )
        else:
            parts.append(
                "The coder's turn ended. Its narration:\n\n"
                + ((text or "").strip() or "(no narration; inspect the worktree with read_file)")
            )
    # The coder's questions no longer ride this result: they reach the lead's inbox as messages
    # (E12) and are delivered at its next boundary, like every other text a seat receives.
    return parts, failed, turn_read


def _start_failed_text(session: Any) -> str:
    """What the holder reads when its link's coding program did not start (no chain closed it, or
    as it is read with the coder's news), then the messages it sent that reached no program."""
    return (f"The coding program for {session.tool_spec.proposed_tool_name} did not start "
            f"({session.start_failed}). This is an infrastructure fault, outside the coder's work and "
            "yours; no review submission was used." + _undelivered_text(session))


def _undelivered_text(session: Any) -> str:
    """The holder's messages that reached no program because it did not start, word for word."""
    held = tuple(getattr(session, "start_failed_undelivered", ()) or ())
    if not held:
        return ""
    return ("\n\nThese messages you sent it reached no program, word for word:\n"
            + "\n".join(f"{k}. {text}" for k, text in enumerate(held, 1)))


async def _close_unstarted(session: Any, chain: Any) -> ToolOutcome | None:
    """When the session's coding program did not start (``AuthoringSession.start_failed``), close
    its link at once through ``chain`` (the chain's closing sentence states the cause, the
    ``start_failed`` close and the refund) and list the messages that reached no program; ``None``
    otherwise. Nothing runs on the tree and no submission is counted. The chain advances once
    (``start_failed_told``); with no chain (``drive_authoring``) the notice claims no close."""
    if getattr(session, "start_failed", None) is None:
        return None
    if getattr(session, "has_unread_result", lambda: False)():
        session.take_drive_result()  # the failure this text reports, consumed once
    chained = chain is not None and getattr(chain, "advance_chain", None) is not None
    if getattr(session, "start_failed_told", False) or not chained:
        told = getattr(session, "start_failed_told", False)
        session.start_failed_told = True
        return ToolOutcome(text=_start_failed_text(session), is_error=told)
    session.start_failed_told = True
    advanced = await _advance(chain, session)
    return ToolOutcome(text=advanced.lstrip("\n") + _undelivered_text(session))


async def execute_wait_coder(session: Any, arguments: Mapping[str, Any], chain: Any = None) -> ToolOutcome:
    """Park inside the tool call until the coder has something for the lead (replaces polling).

    ``check_coder`` answered at once and was rate-limited, and a refusal costs a model turn as
    surely as an answer: slot 6 (2026-09-15) made 134 checks (114 refused), 47 mid-turn steers,
    31 refused submits and 9 refused ``turn_end`` calls at a 3-10 s cadence, because a loop with
    no way to let time pass emits a tool call to do it. The fix every harness that solved this
    converged on (Codex ``wait_agent``) is a **blocking wait with early wake**: parked, it costs
    nothing; it returns the moment the coder's turn ends or a message lands (the coder's question
    reaches the lead's inbox, E12);
    and a short timeout is raised to a floor instead of being refused, so no calling pattern can
    reintroduce a tight loop. Every return states elapsed time, which is the lead's clock.
    """
    if not hasattr(session, "wait_for_event"):
        return ToolOutcome(
            text="This coder session does not run in the background; a message to the coder returns "
            "its narration directly.",
            is_error=True,
        )
    timeout, note = _wait_timeout(arguments)
    started = time.monotonic()
    reason = await session.wait_for_event(timeout)
    waited = time.monotonic() - started
    header = f"[waited {_fmt_s(waited)} of {_fmt_s(timeout)}{note}; {_coder_clock(session)}]"
    closed = await _close_unstarted(session, chain)
    if closed is not None:
        closed.text = header + "\n\n" + closed.text
        return closed
    parts, failed, turn_read = _read_coder_news(session)
    if reason == "steer":
        parts.append(
            "A message for you has arrived (the coder's question, the human, or another member); "
            "it is delivered right after this result."
        )
    elif reason == "timeout":
        parts.append(
            f"No news in {_fmt_s(timeout)}: the coder is still working. Carry on with other work, "
            "or call wait_for_reply again — a longer wait costs no more than a short one."
        )
    elif reason == "idle" and not parts:
        parts.append(
            "The coder is not working and has nothing unread, so there is nothing to wait for. "
            "Give it work with message to the coder, inspect the tree with read_file, or submit_for_review."
        )
    elif turn_read and not failed and getattr(session, "drive_status", None) == "working":
        parts.append("It has already started its next turn on the message(s) you queued.")
    elif turn_read and not failed:
        parts.append(
            "It has stopped. Inspect the tree with read_file, message the coder the next change, or "
            "submit_for_review."
        )
    return ToolOutcome(text=header + "\n\n" + "\n\n".join(parts), is_error=failed)


async def _wait_before_submit(session: Any) -> tuple[str, ToolOutcome | None]:
    """Hold a submit until the coder stops, so the gate never judges a half-written tree.

    Returns ``(narration_prefix, None)`` to proceed, or ``("", outcome)`` when the lead needs
    to act first (a message arrived — the coder's question among them — it failed, or it is still working
    at the maximum wait). Nothing here spends a submission.
    """
    _, _, maximum = coder_wait_limits_s()
    started = time.monotonic()
    narration: list[str] = []
    while getattr(session, "drive_status", None) == "working":
        remaining = maximum - (time.monotonic() - started)
        if remaining <= 0:
            return "", ToolOutcome(
                text=(
                    f"Not submitted: the coder is still working after {_fmt_s(maximum)} "
                    f"({_coder_clock(session)}). Call wait_for_reply, then submit once it stops."
                    + ("\n\n" + "\n\n".join(narration) if narration else "")
                )
            )
        reason = await session.wait_for_event(remaining)
        parts, failed, _ = _read_coder_news(session)
        if failed or reason == "steer":
            if reason == "steer":
                parts.append(
                    "A message for you has arrived (the coder's question, the human, or another "
                    "member); it is delivered right after this."
                )
            return "", ToolOutcome(
                text=(
                    "Not submitted yet — something needs you first:\n\n"
                    + "\n\n".join(narration + parts)
                    + ("" if failed else "\n\nsubmit_for_review again once that is settled.")
                ),
                is_error=failed,
            )
        narration.extend(parts)
    waited = time.monotonic() - started
    if not narration and waited < 1:
        return "", None
    prefix = f"[waited {_fmt_s(waited)} for the coder to stop before running the CI pipeline]\n\n"
    if narration:
        prefix += "\n\n".join(narration) + "\n\n"
    return prefix, None


async def execute_submit(session: Any, chain: Any = None) -> ToolOutcome:
    """Run the gate, then (gate-pass) the co-lead review, over the session's current tree; commit
    on gate-pass ∧ review-pass (§9.9 commit ⇔ gate ∧ review — the lead never self-approves).
    Returns a verdict the lead diagnoses: a gate failure (fix by messaging the coder), a review
    rejection (message the coder, or respond_to_review), or a successful commit. Bounded by ``session.submit_cap``
    (each submit runs the gate twice + a co-lead review — expensive).

    **Waits for a working coder first.** The gate reads the WORKING TREE, so a gate run while
    the coder is mid-write would run pytest twice and a paid co-lead review over a half-written
    tool and reject it for a defect nobody wrote. It used to *refuse* instead, and a refusal
    returns at once and costs a model turn: slot 6 (2026-09-15) was refused 31 times. Waiting is
    what the lead meant by submitting, and nothing is spent until the gate actually runs."""
    prefix = ""
    if getattr(session, "drive_status", None) == "working":
        if not hasattr(session, "wait_for_event"):
            return ToolOutcome(
                text=(
                    "The coder is still working, and the CI pipeline reads the working tree. Submit "
                    "once it has stopped."
                ),
                is_error=True,
            )
        prefix, blocked = await _wait_before_submit(session)
        if blocked is not None:
            return await _close_unstarted(session, chain) or blocked
    closed = await _close_unstarted(session, chain)
    if closed is not None:  # the program never started: no gate runs, no submission is counted
        return closed
    outcome = await _submit_now(session, chain)
    if prefix:
        outcome.text = prefix + outcome.text
    return outcome


async def _submit_now(session: Any, chain: Any) -> ToolOutcome:
    """The gate + review + commit half of :func:`execute_submit`, over a tree nobody is writing."""
    if getattr(session, "last_commit_sha", None) is not None and not _has_pending_changes(session):
        # The tool already landed and nothing has changed since. Submitting again would scan an
        # empty changeset and then ask `approve_edit` to commit nothing, which exits non-zero and
        # raises out of this tool call ([F6]: `_react` does not catch tool exceptions). Observed
        # live before the base ref advanced on commit: the lead submitted after its own commit
        # and the §9.9 backstop reverted the approved commit, so the cycle silently repeated —
        # three times on one link, at a full gate + co-lead review each. Budget-free, because
        # answering a question is not a submission.
        return ToolOutcome(
            text=(
                f"{session.tool_spec.proposed_tool_name} is already committed "
                f"({(session.last_commit_sha or '')[:10]}) and nothing has changed since. "
                "Authoring for this tool is done — move on to the next link, or message the coder "
                "first if you want to change something and then submit that."
            )
        )
    if session.submits_used >= session.submit_cap:
        # The CI budget for THIS tool is spent. Before A7 this was where a chain died: the only
        # other actions open were whole-cycle terminals, so a lead holding 11 unspent author
        # credits ended the entire analysis (slot 1, 2026-09-11), and a lead in the identical
        # position paid a debate round and a full worker rerun to say the same thing (slot 2).
        # Now the link closes, the next one opens, and the lead is still in its turn.
        # The facts are read off the session, after the close: the commits it landed (a session
        # that had committed twice was told "it did not commit", run polevo-20261104) and the
        # patch its uncommitted work was saved to when the close reset the tree (C2).
        name = session.tool_spec.proposed_tool_name
        advanced = await _advance(chain, session)
        commits = list(getattr(session, "commits", ()))
        landed = (
            f"are used. This session committed {name} ({', '.join(sha[:10] for sha in commits)}); "
            + ("that commit stays" if len(commits) == 1 else "those commits stay")
            + " on the authoring branch."
            if commits else "are used and it did not commit."
        )
        patch = getattr(session, "reset_patch", None)
        if getattr(session, "reset_failed", False):
            # C2b: the reset raised, so the work may still be in the tree workers import.
            saved = (
                " Clearing this session's uncommitted changes from the toolkit failed, so the "
                "toolkit tree may still hold them"
                + (f"; they are saved as a patch at {patch}." if patch else ".")
            )
        elif getattr(session, "reset_save_failed", False):
            # C2c: the tree is clean, and the work has no patch to recover it from.
            saved = (
                " This session's uncommitted changes were cleared from the toolkit; saving them as "
                "a patch failed."
            )
        else:
            saved = (
                f" This session's uncommitted changes were cleared from the toolkit and saved as a "
                f"patch at {patch}." if patch else ""
            )
        return ToolOutcome(
            text=(
                f"CI BUDGET SPENT — all {session.submit_cap} review submissions for {name} "
                f"{landed}{saved} This attempt is over; reconsider the plan and the wiring rather "
                "than resubmitting. An honest failure is an acceptable, correct outcome — never "
                "fabricate to force a pass." + advanced
            )
        )
    unready = await _brief_unready(session, chain)
    if unready is not None:
        return unready
    session.submits_used += 1
    gate = await session.run_gate_step()
    if not gate.passed and gate.infrastructure:
        return _gate_infrastructure_failure(gate, session)
    if not gate.passed:
        failed = [
            f"- [{c.layer}] {c.name}: {c.detail}"
            for c in (*gate.layer_a, *gate.layer_b)
            if not c.passed
        ]
        from auto_research.sandbox.merge_flow import gate_jobs_line

        body = "\n".join(filter(None, (gate_jobs_line(gate), *failed))) or gate.reason
        return ToolOutcome(
            text=(
                "CI PIPELINE FAILED — mechanical checks you satisfy by fixing the code. Fix the underlying "
                f"cause by messaging the coder (keep every check at its strength), then submit_for_review "
                f"again:\n{body}"
            )
        )
    try:
        review = await session.run_review_step(gate)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # The tree could not be read for the review: an honest error to the lead, never a crash.
        return ToolOutcome(text=f"The co-lead review could not read the changeset: {exc}. "
                                "Fix the tree with the coder, then submit_for_review.", is_error=True)
    except Exception as exc:
        failed = _colead_failure(exc, SUBMIT_TOOL, chain, session)
        if failed is None:
            raise
        outcome, refund = failed
        if refund:
            session.submits_used -= 1  # a passing failure: the submission is not counted
        return outcome
    if not review.approved:
        issues = "\n".join(f"- {i}" for i in review.issues) or review.rationale
        return ToolOutcome(
            text=(
                "CI PIPELINE PASSED, but the independent co-lead REVIEW REJECTED the tool:\n"
                f"{issues}\n\n{review.rationale}\n\nEither message the coder to address these, or "
                "respond_to_review to defend the design if you believe a challenge is unfounded."
            )
        )
    return await _commit_and_advance(
        session, review, chain,
        lambda name, sha: (
            f"COMMITTED {name} → {sha}. The CI pipeline passed and the co-lead approved — the tool is on the "
            "authoring branch. Authoring for this tool is done."
        ),
    )


#: Passing co-lead failures a coding session refunds before they count (ruling C3c).
COLEAD_REFUNDS = 3
#: Passing CI-pipeline infrastructure failures a coding session refunds before they count (S7, ruling B).
INFRA_REFUNDS = 3


def _gate_infrastructure_failure(gate: Any, session: Any) -> ToolOutcome:
    """A CI pipeline that could not judge the change for a cause outside it (``GateReport.infrastructure``:
    its throwaway store did not start, or the real store did not answer), as the lead reads it. As a
    co-lead failure (C3c): a passing one is refunded, up to ``INFRA_REFUNDS`` per session; after those,
    and for one likely to recur, the submission counts, so the link's own caps bound the retries."""
    cause = "; ".join(c.detail for c in gate.layer_b if c.name.startswith("infrastructure.") and not c.passed)
    refunded = int(getattr(session, "infra_refunds", 0) or 0)
    if gate.infrastructure == "passing" and refunded < INFRA_REFUNDS:
        session.infra_refunds = refunded + 1
        session.submits_used -= 1
        return ToolOutcome(text=(
            f"The CI pipeline could not judge the change: {cause}. This lies outside the change; nothing was "
            "committed and this call is not counted against your budget. Call submit_for_review again."),
            is_error=True)
    why = ("it is likely to recur until a human acts" if gate.infrastructure == "recurring"
           else f"after {INFRA_REFUNDS} such failures on this link were not counted")
    return ToolOutcome(text=(
        f"The CI pipeline could not judge the change: {cause}. This lies outside the change, and {why}, so "
        "this call counts against your budget. Nothing was committed. Say so in your report."), is_error=True)


def _colead_failure(
    exc: BaseException, tool: str, chain: Any, session: Any = None,
) -> tuple[ToolOutcome, bool] | None:
    """A co-lead review whose model call failed, or that ended without a filed verdict
    (``roles.VerdictUnfiled``, RC3), as the error result of the lead's ``tool`` (C3b), and whether
    the call is refunded.

    The co-lead is not a unit: its failure ends neither the lead's turn nor the run. A passing
    failure (overload, rate, an unreachable vendor, or a vendor's transient stop that left the
    verdict unfiled) is refunded, so the lead may call again, up to ``COLEAD_REFUNDS`` per session;
    after those, and for one likely to recur (a refusal, a model call that fails before the vendor,
    a budget spent without filing), it is counted, so the link's own caps bound the retries. The
    lead's text names the cause. ``None`` — raised as before — for an account-wide failure (ruling
    (c)), any other exception, and outside a chain (``drive_authoring``, whose path backs published
    measurements).
    """
    from auto_research.agents.roles import ModelCallFailed, VerdictUnfiled
    from auto_research.models.providers._streaming import AttemptTimeout
    from auto_research.models.retry import is_transient_provider_error

    if chain is None or not isinstance(exc, ModelCallFailed) or exc.account_wide:
        return None
    cause = f"{type(exc.cause).__name__}: {str(exc.cause)[:300]}"
    unfiled = isinstance(exc, VerdictUnfiled)
    if unfiled:
        what, passing = f"ended without a verdict: {exc.reason}", exc.stop == "transient"
    else:
        # A call past its backstop is likely to recur: counted, never refunded (user ruling
        # 2026-12-02); it falls to the counted text below, which names its limit.
        what, passing = (f"did not run: its vendor did not answer ({cause})",
                         is_transient_provider_error(exc.cause, exc.provider)
                         and not isinstance(exc.cause, AttemptTimeout))
    refunded = int(getattr(session, "colead_refunds", 0) or 0)
    if passing and refunded >= COLEAD_REFUNDS:
        return ToolOutcome(
            text=(
                f"The co-lead review {what}. After "
                f"{COLEAD_REFUNDS} such failures on this link were not counted, this call counts "
                "against your budget, as will each further one. Nothing was committed. Say so in "
                "your report if it recurs."
            ),
            is_error=True,
        ), False
    if passing:
        if session is not None:
            session.colead_refunds = refunded + 1
        return ToolOutcome(
            text=(
                f"The co-lead review {what}. Nothing was "
                f"committed, and this call is not counted against your budget. Call {tool} again "
                "to have the work reviewed."
            ),
            is_error=True,
        ), True
    if unfiled:
        return ToolOutcome(
            text=(
                f"The co-lead review {what}. Nothing was committed; this call counts against your "
                "budget. Say so in your report if it recurs."
            ),
            is_error=True,
        ), False
    return ToolOutcome(
        text=(
            f"The co-lead review did not run: its model call failed ({cause}), and the same "
            f"request is likely to fail again. Nothing was committed; this call counts against "
            "your budget. Say so in your report if it recurs."
        ),
        is_error=True,
    ), False


async def _brief_unready(session: Any, chain: Any) -> ToolOutcome | None:
    """The brief's validator, run before a submission spends anything (C3 ruling): the commit it
    may lead to locks the brief, and ``turn_end`` checks only the briefs still open."""
    brief = getattr(session, "brief", None)
    viewable = getattr(chain, "brief_viewable", None)
    if brief is None or viewable is None:
        return None
    from types import SimpleNamespace

    from auto_research.agents.report_jobs import brief_class, class_jobs
    from auto_research.guard.jobs import UnitTurn, arun, grouped

    # The brief's turn-end jobs, as turn_end would run them, over the chain's briefs.
    holder = SimpleNamespace(briefs=getattr(chain, "briefs", None) or {}, receipts=None, viewable=viewable)
    problems = await arun([(brief.id, brief, class_jobs(brief_class(brief.id)))], "turn_end",
                          UnitTurn(report=holder, records=getattr(chain, "records", None),
                                   pipeline_target=getattr(session, "target", None)))
    if not problems:
        return None
    return ToolOutcome(
        text=(
            f"Not submitted: brief {brief.id} needs a fix first, since a commit locks it:\n"
            + "\n".join(grouped(problems))
            + f"\nFix it with edit_report, report set to {brief.id}, then submit again. Nothing "
            "was spent."
        ),
        is_error=True,
    )


async def _commit_and_advance(
    session: Any, review: Any, chain: Any, headline: Callable[[str, str], str]
) -> ToolOutcome:
    """Land the approved tree and close the link: the one commit tail of both review verdicts.

    ``submit_for_review`` (an approval) and ``respond_to_review`` (a persuaded co-lead) each call
    this once gate ∧ review hold, so a commit always reports the environment note and opens the
    next link (C1: the rebuttal's own copy of this tail lacked the advance, run polevo-20261104).
    ``headline(tool, short_sha)`` is each path's own first sentence. The commit receipt is minted
    by the guard around both tools (``guard.receipts.guard_commit``).
    """
    name = session.tool_spec.proposed_tool_name
    try:
        sha = await session.commit(review.commit_summary.strip() or name)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        if getattr(exc, "account_wide", False):
            raise  # a co-lead failure hitting every agent (the landing's re-review) is a run incident
        return ToolOutcome(text=f"Not committed: {exc}. Call submit_for_review to judge the tree as it is now.",
                           is_error=True)
    return ToolOutcome(
        text=headline(name, sha[:10]) + getattr(session, "env_note", "") + await _advance(chain, session)
    )


async def _advance(chain: Any, session: Any = None) -> str:
    """Close the link ``session`` ran and open what it unblocks, as a line appended to the tool
    result.

    The chain advances on a *tool result* rather than by ending the round, which is the whole of
    A7: the lead reads "that one is done, here is the next" in the same conversation and keeps
    working. Returns "" when there is no chain (``drive_authoring``'s standalone path, which owns
    its own single session and must be left byte-identical — it backs published measurements).
    """
    if chain is None or chain.advance_chain is None:
        return ""
    return "\n\n" + await chain.advance_chain(session)


def _has_pending_changes(session: Any) -> bool:
    """Whether the session holds unlanded work; True for a session that cannot answer.

    A stub session in a test (or any object without the method) is treated as having work, so
    the guard above never changes behaviour for a caller that does not model a tree.
    """
    check = getattr(session, "pending_changes", None)
    return True if check is None else bool(check())


def respond_to_review_tool_def() -> dict:
    """Lead-only: debate the co-lead's most recent rejection (§9.3 — the lead persuades, never
    overrides). Budget-free in the lead's loop; bounded by ``session.debate_cap``."""
    return {
        "name": RESPOND_TO_REVIEW_TOOL,
        "description": (
            "Respond to the co-lead's most recent review rejection — defend the design or a specific "
            "test choice when you believe the challenge is unfounded or already addressed. The "
            "independent co-lead reconsiders your argument and re-issues its verdict: it concedes "
            "only if genuinely persuaded (a sound argument, or evidence the issue is already handled) "
            "and holds firm against pressure. If it is persuaded and the CI pipeline still passes, the tool "
            "commits. Use this for a genuine disagreement; when the co-lead is right, fix the code by messaging "
            "the coder instead. Write 'message' as Markdown."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "description": (
                        "Your argument to the co-lead, in Markdown — address its specific issues, "
                        "citing where the code/tests already handle them or why the concern is wrong."
                    ),
                },
            },
            "required": ["message"],
        },
    }


async def execute_respond_to_review(
    session: Any, arguments: Mapping[str, Any], chain: Any = None
) -> ToolOutcome:
    """Re-run the co-lead review with the lead's rebuttal in view (§9.3 debate). On a concede, the
    immovable gate is re-validated before committing (the tree may have changed); commit ⇔ gate ∧
    review still holds. Bounded by ``session.debate_cap``.

    A persuaded commit goes through :func:`_commit_and_advance`, as a direct approval does in
    :func:`_submit_now`, so it closes the link and opens the next (C1). The coder's narration from
    the wait leads every outcome of the review (C2), as :func:`execute_submit` does."""
    message = str(arguments.get("message") or "").strip()
    if not message:
        return ToolOutcome(
            text="respond_to_review needs 'message': your argument to the co-lead.", is_error=True
        )
    if session.last_gate is None or session.last_review is None:
        return ToolOutcome(
            text="There is no co-lead review to respond to yet — call submit_for_review first.",
            is_error=True,
        )
    if session.debates_used >= session.debate_cap:
        return ToolOutcome(
            text=(
                f"You have used all {session.debate_cap} debate turns. Either address the issues "
                "by messaging the coder, or conclude — an honest failure is an acceptable outcome."
            )
        )
    # The co-lead re-reads the tree: hold until the coder stops, as a submit does. A session with
    # no blocking wait (a benchmark's, a double's) is answered as `execute_submit` answers it.
    if getattr(session, "drive_status", None) == "working" and not hasattr(session, "wait_for_event"):
        return ToolOutcome(
            text=(
                "The coder is still working, and the co-lead reads the working tree. Respond once "
                "it has stopped."
            ),
            is_error=True,
        )
    prefix, blocked = await _wait_before_submit(session)
    if blocked is not None:
        return blocked
    outcome = await _respond_now(session, message, chain)
    if prefix:
        outcome.text = prefix + outcome.text
    return outcome


async def _respond_now(session: Any, message: str, chain: Any) -> ToolOutcome:
    """The review + re-gate + commit half of :func:`execute_respond_to_review`, over a tree nobody
    is writing."""
    unready = await _brief_unready(session, chain)
    if unready is not None:
        return unready
    session.debates_used += 1
    try:
        review = await session.run_review_step(session.last_gate, lead_rebuttal=message)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # The tree could not be read for the review: an honest error to the lead, never a crash.
        return ToolOutcome(text=f"The co-lead review could not read the changeset: {exc}. "
                                "Fix the tree with the coder, then submit_for_review.", is_error=True)
    except Exception as exc:
        failed = _colead_failure(exc, RESPOND_TO_REVIEW_TOOL, chain, session)
        if failed is None:
            raise
        outcome, refund = failed
        if refund:
            session.debates_used -= 1  # a passing failure: the turn is not counted
        return outcome
    if not review.approved:
        issues = "\n".join(f"- {i}" for i in review.issues) or review.rationale
        return ToolOutcome(
            text=(
                "The co-lead HELD its position after your rebuttal:\n"
                f"{issues}\n\n{review.rationale}\n\nAddress these by messaging the coder, or accept the "
                "challenge and conclude (an honest failure is acceptable)."
            )
        )
    # Persuaded — re-validate the immovable gate (the tree may have changed) before committing.
    gate = await session.run_gate_step()
    if not gate.passed and gate.infrastructure:
        cause = "; ".join(c.detail for c in gate.layer_b if c.name.startswith("infrastructure.") and not c.passed)
        return ToolOutcome(text=(
            f"The co-lead is persuaded, but the CI pipeline could not judge the change again: {cause}. This "
            "lies outside the change; nothing was committed. Call submit_for_review to run the pipeline "
            "and the review again."), is_error=True)
    if not gate.passed:
        failed = "\n".join(
            f"- [{c.layer}] {c.name}: {c.detail}"
            for c in (*gate.layer_a, *gate.layer_b)
            if not c.passed
        ) or gate.reason
        from auto_research.sandbox.merge_flow import gate_jobs_line

        failed = "\n".join(filter(None, (gate_jobs_line(gate), failed)))
        return ToolOutcome(
            text=(
                "The co-lead is persuaded, but the CI pipeline no longer passes (did the tree change?):\n"
                f"{failed}\nFix it by messaging the coder, then submit_for_review."
            )
        )
    return await _commit_and_advance(
        session, review, chain,
        lambda name, sha: (
            f"The co-lead was PERSUADED and the CI pipeline passed — COMMITTED {name} → {sha}. "
            "Authoring for this tool is done."
        ),
    )


# ----------------------------------------------------------------------------
# The analyst lead's cycle forms (§9.3). The lead runs ONE ReAct loop per analysis cycle
# and states each decision by filing a form; the branch it picks IS the decision, and every
# question on that form carries its own description — the channel a Pydantic ``#`` comment
# never reached (a run died on that, 2026-09-01).
#
# Every form is DECLARED for the whole cycle and the **handler** enforces the stage: a
# declared set that shrinks mid-conversation is the "Tool reference not found" run-killer
# (2026-07-29), so an out-of-stage call comes back as a correction to act on rather than as a
# tool that vanished. The honest terminal is reachable from every stage (§9.6).
# ----------------------------------------------------------------------------

AUTHOR_CHAIN_TOOL = "author_chain"

#: The lead's only form. It is a **brief**, not a decision: a task handed to a coding subagent,
#: the way a ``ToolSpec`` always was. Filing it does not end anything — the loop continues, and
#: the lead ends its turn with ``turn_end`` once its report is written (A4/A7).
#:
#: What used to live here: ``hold_authoring``, ``request_another_round``, ``submit_adjudication``
#: and ``submit_terminal_report``, plus a three-stage desk deciding which were callable when. All
#: five are gone. The report carries the decision now, which is the same contract an analyst
#: already writes — and two of the four handlers validated nothing anyway, copying an
#: already-validated report onto the cycle and differing from each other by one field the report
#: itself carries.
#:
#: The defect that forced this: a decision tool ended the round the instant it was accepted, and
#: while authoring the only two the lead could call were both whole-cycle terminals. So "this
#: link is dead, try the next" was inexpressible. Slot 1 of the 2026-09-11 batch ended a whole
#: analysis with 11 of 12 author credits unspent; slot 2, from the identical position, paid a
#: debate round and a full worker rerun to say the same thing. Same missing action, twice.
LEAD_FORM_TOOLS: frozenset[str] = frozenset({AUTHOR_CHAIN_TOOL})

#: The coding pipeline's tool names (``units.pipeline.PIPELINE_TOOLS``): a read-only source declares
#: them before its other extra tools, among the tools the report tools follow (``guard.report``).
CODING_PIPELINE_NAMES: frozenset[str] = frozenset(
    {WAIT_FOR_REPLY_TOOL, SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, AUTHOR_CHAIN_TOOL})


def _nullable(schema: dict) -> dict:
    """A schema that also permits ``null``, as ``anyOf`` with a literal type on every branch.

    Strict mode requires **every** non-nullable property to appear in ``required``, so a field the
    Pydantic model treats as optional has to be *nullable* rather than absent. ``anyOf`` is chosen
    over a type array because it is what all four dialects are measured or documented to take: it
    is on Anthropic's supported list, Qwen accepts it 5/5, and DeepSeek's validator requires each
    branch to carry a literal ``type`` — which both branches here do.
    """
    description = schema.pop("description", "")
    return {"anyOf": [schema, {"type": "null"}], "description": description}


def _strictify(schema: dict) -> dict:
    """Make an ``input_schema`` satisfy strict mode's two structural requirements, recursively.

    Strict mode (``strict: true``) is what turns a declared schema into an enforced one — the
    provider constrains sampling so the arguments cannot violate it. Both providers require the
    same two things of every object: ``additionalProperties: false``, and **every** property
    listed in ``required``. Optionality is then expressed by nullability (see :func:`_nullable`),
    not by omission from ``required``.

    Applied at definition time rather than written by hand at each level, because the requirement
    is "every object, however deep" and a hand-maintained version drifts the moment a field is
    added. A schema that keeps an unsupported keyword earns a 400 with details, so this is
    checked by construction rather than hoped for.
    """
    if not isinstance(schema, dict):
        return schema
    out = dict(schema)
    for key in ("anyOf", "allOf"):
        if isinstance(out.get(key), list):
            out[key] = [_strictify(branch) for branch in out[key]]
    if isinstance(out.get("items"), dict):
        out["items"] = _strictify(out["items"])
    properties = out.get("properties")
    if isinstance(properties, dict):
        out["properties"] = {name: _strictify(sub) for name, sub in properties.items()}
        out["required"] = list(out["properties"])
        out["additionalProperties"] = False
    return out


def _field_desc(model: type, name: str) -> str:
    """The ``description`` Pydantic carries for ``model``'s field ``name``.

    One source of prose for both the schema and the form: the field descriptions added to
    ``schemas/toolspec.py`` are what the model reads here, so the worker's view and the lead's
    view of the same object cannot drift apart.
    """
    field_info = model.model_fields[name]
    return str(field_info.description or "")


def _field_enum(model: type, name: str) -> list[str]:
    """The allowed values of a ``Literal`` field on ``model`` (e.g. ``disposition``)."""
    return [str(v) for v in get_args(model.model_fields[name].annotation)]


def _validation_data_schema() -> dict:
    """The ``validation_data`` array — records in a store a tool's checks run against."""
    fields = list(ValidationDataset.model_fields)
    return {
        "type": "array",
        "minItems": 1,
        "description": _field_desc(ToolSpec, "validation_data"),
        "items": {
            "type": "object",
            "properties": {
                name: {"type": "string", "description": _field_desc(ValidationDataset, name)} for name in fields
            },
            "required": fields,
        },
    }


def _proposed_checks_schema() -> dict:
    """The ``proposed_checks`` array — the must-have tests the lead owns (§9.4 open menu)."""
    return {
        "type": "array",
        "description": _field_desc(ToolSpec, "proposed_checks"),
        "items": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": _field_desc(ProposedCheck, "kind")},
                "description": {
                    "type": "string",
                    "description": _field_desc(ProposedCheck, "description"),
                },
                "tolerance": _nullable({
                    "type": "number",
                    "description": _field_desc(ProposedCheck, "tolerance"),
                }),
            },
        },
    }


def _string(model: type, name: str, *, nullable: bool = False) -> dict:
    schema = {"type": "string", "description": _field_desc(model, name)}
    return _nullable(schema) if nullable else schema


def _arguments_schema() -> dict:
    """The ``arguments`` array — the tool's signature, an object per argument (row RC1)."""
    scalar = [{"type": "string"}, {"type": "number"}, {"type": "boolean"}]
    return {
        "type": "array",
        "description": _field_desc(ToolSpec, "arguments"),
        "items": {
            "type": "object",
            "properties": {
                "name": _string(ToolArgument, "name"),
                "kind": {"type": "string", "enum": _field_enum(ToolArgument, "kind"),
                         "description": _field_desc(ToolArgument, "kind")},
                "type": _string(ToolArgument, "type", nullable=True),
                "default": {
                    "anyOf": [*scalar, {"type": "array", "items": {"anyOf": [*scalar, {"type": "null"}]}},
                              {"type": "null"}],
                    "description": _field_desc(ToolArgument, "default"),
                },
                "description": _string(ToolArgument, "description", nullable=True),
            },
        },
    }


def _returns_schema() -> dict:
    """The ``returns`` array — the keys the tool returns (row RC1)."""
    return {
        "type": "array",
        "description": _field_desc(ToolSpec, "returns"),
        "items": {
            "type": "object",
            "properties": {
                "key": _string(ToolReturn, "key"),
                "type": _string(ToolReturn, "type", nullable=True),
                "description": _string(ToolReturn, "description", nullable=True),
                "role": _nullable({"type": "string", "enum": list(get_args(BriefReturnRole)),
                                   "description": _field_desc(ToolReturn, "role")}),
            },
        },
    }


def _depends_on_schema() -> dict:
    """The ``depends_on`` array — earlier links or committed tools this link builds on (row RC1)."""
    return {
        "type": "array",
        "description": _field_desc(ToolSpec, "depends_on"),
        "items": {
            "type": "object",
            "properties": {
                "link": _string(Dependency, "link", nullable=True),
                "tool": _string(Dependency, "tool", nullable=True),
            },
        },
    }


def _tool_spec_schema() -> dict:
    """One chain link — the opening prompt of one coding session.

    Hand-written rather than ``ToolSpec.model_json_schema()`` on purpose: that emits
    ``$defs``/``$ref``, and reference resolution inside a nested position is measured to be
    per-vendor (2026-08-24). A flat, literal object array is the shape all five vendors were
    probed to accept and fill (2026-09-02). ``id``/``created_at`` are set by the runtime and
    are absent here.
    """
    return {
        "type": "object",
        "properties": {
            "science_context": {
                "type": "string",
                "description": _field_desc(ToolSpec, "science_context"),
            },
            "expected_behavior": {
                "type": "string",
                "description": _field_desc(ToolSpec, "expected_behavior"),
            },
            "proposed_tool_name": {
                "type": "string",
                "description": _field_desc(ToolSpec, "proposed_tool_name"),
            },
            "target_domain": {
                "type": "string",
                "description": _field_desc(ToolSpec, "target_domain"),
            },
            "disposition": {
                "type": "string",
                "enum": _field_enum(ToolSpec, "disposition"),
                "description": _field_desc(ToolSpec, "disposition"),
            },
            "request_kind": {
                "type": "string",
                "enum": _field_enum(ToolSpec, "request_kind"),
                "description": _field_desc(ToolSpec, "request_kind"),
            },
            "observed_issue": _nullable({
                "type": "string",
                "description": _field_desc(ToolSpec, "observed_issue"),
            }),
            "arguments": _arguments_schema(),
            "returns": _returns_schema(),
            "depends_on": _depends_on_schema(),
            "validation_data": _validation_data_schema(),
            "proposed_checks": _proposed_checks_schema(),
            "replication_tolerance": _nullable({
                "type": "number",
                "description": _field_desc(ToolSpec, "replication_tolerance"),
            }),
            "notes": _nullable(
                {"type": "string", "description": _field_desc(ToolSpec, "notes")}
            ),
        },
        # `required` is deliberately absent: `_strictify` sets it to EVERY property, because
        # strict mode requires exactly that and expresses optionality through nullability instead
        # (see `_nullable`). Listing a subset here would be overwritten and would misdescribe the
        # contract to anyone reading it.
    }


def author_chain_tool_def() -> dict:
    """Definition for ``author_chain`` — file the ordered chain and open the coding session.

    The chain is one list, ``links`` (ruling 2026-11-30). An earlier version split it into a
    required ``first_link`` and an ``additional_links`` tail so that "author, with nothing to
    author" could not be generated. That split repeated the link object twice in one strict schema and took
    the tool over Anthropic's documented cap of 16 union-typed parameters across a request's strict
    schemas (``models.schema_limits``; a live worker's first call refused,
    LV6 2026-11-30). One list holds the link object once. It carries no ``minItems`` by ruling
    (DeepSeek's strict mode refuses it, and any unit on any vendor may hold the tool); the handler
    refuses an empty list with what to file instead.
    """
    return {
        "name": AUTHOR_CHAIN_TOOL,
        "description": (
            "File the ordered chain of tool briefs to author now: each link becomes a brief report "
            "of its own (spec1, spec2, ... in filing order), and every link whose depends_on links "
            "have ended opens its own coding session at once, one credit each. A brief stays yours to "
            "revise with edit_report or write_report, report set to its id, until its link commits "
            "or your turn ends. Each link IS the opening prompt of one coding session: a coder reads "
            "it and writes that tool, so write it as instructions to an engineer — the signature, "
            "the exact procedure, the edge cases, the tests it must add. A worker surfaces only "
            "the FIRST gap it hits, while you read the whole analysis prescription: file the "
            "COMPLETE dependency chain in dependency order (acquire, then reduce, then analyse, "
            "then plot), keeping a data/analysis tool and its companion plotter as separate links "
            "in the same chain. Read the target lib/ source with read_file/list_dir before filing, "
            "so each link's target_domain and disposition reflect what is already there. Give a link "
            "that needs an earlier link's code that link in depends_on: it opens once that link has "
            "ended, its coder seeing the committed code; links without depends_on open side by side "
            "and land one at a time. You then steer each one with message to its coder and finish it "
            "with submit_for_review, naming the session as coder while several are open. "
            "If the request resolves without new code, write your report and end your turn."
        ),
        "strict": True,
        "input_schema": _strictify({
            "type": "object",
            "properties": {
                "links": {
                    "type": "array",
                    "description": (
                        "The chain's tool briefs in dependency order (acquire before reduce before "
                        "analyse before plot), at least one: each link is one tool to author, filed "
                        "as brief spec1, spec2, ... in this order."
                    ),
                    "items": _tool_spec_schema(),
                },
                "rationale": {
                    "type": "string",
                    "description": (
                        "Why this chain, in a line or two — what you read in lib/ and what the "
                        "analysis still needs; an empty string when one line would add nothing."
                    ),
                },
                "coder_member": _nullable({
                    "type": "string",
                    "description": (
                        "The coder role's member that writes the chain's tools, by its name in the "
                        "configuration; null takes the first member that passes the vendor rule "
                        "(coder, co-lead and you each from a different vendor)."
                    ),
                }),
                "colead_member": _nullable({
                    "type": "string",
                    "description": (
                        "The analyst_colead role's member that reviews each submission, by its name in "
                        "the configuration; null takes the first member that passes the vendor rule."
                    ),
                }),
            },
        }),
    }


#: The typed blocks whose items the strict form fills with every key (null for an unused one).
_TYPED_LISTS = ("arguments", "returns", "depends_on", "proposed_checks")


def _unwritten_nulls(link: Any) -> Any:
    """A link as filed under strict mode, where every item key is required: a null item value reads
    as not written (so an argument filed with ``default`` null has no default; a default of None is
    written in the brief document as ``"default": null``)."""
    if not isinstance(link, dict):
        return link
    return {**link, **{
        name: [{k: v for k, v in item.items() if v is not None} if isinstance(item, dict) else item
               for item in link[name]]
        for name in _TYPED_LISTS if isinstance(link.get(name), list)
    }}


async def execute_author_chain(chain: Any, arguments: Mapping[str, Any]) -> ToolOutcome:
    """Write the brief into ``chain`` (the holder's ``units.pipeline.Chain``). Each link is validated
    into a real :class:`ToolSpec`, so a malformed brief comes back as a correction the holder can
    fix in-loop ([F11]).

    This does **not** end the turn (A4/A7). Writing a brief is an action inside the cycle, like
    writing the report: the lead can write one, watch it fail, and write another without the
    round unwinding under it.
    """
    from types import SimpleNamespace

    from auto_research.agents.report_jobs import TOOL_BRIEF_CLASS, write_problems

    # One list (ruling 2026-11-30), no minItems by ruling (DeepSeek's strict mode refuses it): the
    # handler refuses an empty list.
    links = arguments.get("links")
    raw = list(links) if isinstance(links, list) else []
    if not raw:
        return ToolOutcome(
            text=(
                "author_chain was not run, and nothing was filed. File at least one link: put the "
                "brief for each tool to author in 'links', in dependency order. If the request "
                "resolves without new code, write your report and end your turn instead."
            ),
            is_error=True,
        )
    specs: list[ToolSpec] = []
    problems: list[str] = []
    for position, item in enumerate(raw, 1):
        try:
            specs.append(ToolSpec.model_validate(_unwritten_nulls(item)))
        except ValidationError as exc:
            fields = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
            )
            label = f"links[{position - 1}]"
            problems.append(f"{label}: {fields}")
        except (TypeError, AttributeError) as exc:
            label = f"links[{position - 1}]"
            problems.append(f"{label}: {type(exc).__name__}: {exc}")
    # Each link's brief id, as filing will name it: a link's depends_on names only an earlier one.
    ids = [f"spec{len(chain.specs) + k}" for k in range(1, len(specs) + 1)]
    for position, spec in enumerate(list(specs) if not problems else []):
        # A brief is edited as its document, so it is filed as the document reads it back (C3).
        back, lost = _as_brief_value(spec)
        label = f"links[{position}]"
        if not lost:  # the tool brief's write-stage jobs, as an edit of it runs them (row RC0)
            filing = SimpleNamespace(briefs={**chain.briefs, **dict.fromkeys(ids)})
            lost = [p.text for p in write_problems(TOOL_BRIEF_CLASS, ids[position],
                                                   BriefReport(id=ids[position], value=back), filing)]
        if lost:
            problems.extend(f"{label}: {p}" for p in lost)
        else:
            specs[position] = back
    if problems:
        return ToolOutcome(
            text="These chain links are incomplete — fix them and file again:\n"
            + "\n".join(f"- {p}" for p in problems),
            is_error=True,
        )
    choose = getattr(chain, "choose_layout", None)
    refused = choose(arguments.get("coder_member") or None, arguments.get("colead_member") or None) \
        if choose is not None else None
    if refused is not None:
        # The pipeline's layout is checked when the chain opens (CLAUDE.md §9.7 Kind B, row K6): nothing is filed.
        return ToolOutcome(text=f"author_chain was not run, and nothing was filed: {refused}. File the "
                                "chain again naming a pair that passes, or leave both members null.",
                           is_error=True)
    pool = getattr(chain, "pool", None)
    if pool is not None and pool.left() <= 0:
        # No link could open (CLAUDE.md §9.7 Kind B): nothing is filed, so the turn's decision stays as it was.
        return ToolOutcome(
            text=(
                f"The author credits for {pool.toolkit} are spent for this run, so no coding session "
                "can open and nothing was filed. Write your report with edit_report — say which "
                "capability is still missing — and call turn_end."
            ),
            is_error=True,
        )
    # One brief report per link (C3), queued after any links still waiting (ruling (a)).
    waiting = list(chain.queue)
    filed = []
    for spec in specs:
        brief_id = f"spec{len(chain.specs) + 1}"
        chain.briefs[brief_id] = BriefReport(id=brief_id, value=spec)
        filed.append(brief_id)
    chain.queue.extend(filed)
    chain.brief = AuthoringDecision(
        should_author=True,
        tool_specs=[brief.value for brief in chain.specs.values()],
        rationale=str(arguments.get("rationale") or "").strip(),
    )
    names = ", ".join(f"{bid} ({chain.briefs[bid].value.proposed_tool_name})" for bid in filed)
    after = ""
    if waiting:
        after += f" They open after the links still waiting ({', '.join(waiting)})."
    opened = ""
    if chain.advance_chain is not None:
        # Every link ready to open opens now, beside any session already running (row K5); a link
        # whose depends_on names a link still open waits for it to end.
        ready = chain.open_ready() if chain.session_open else chain.advance_chain()
        opened = "\n\n" + await ready
    return ToolOutcome(
        text=(
            f"Brief accepted — {len(specs)} link(s), filed as briefs {names}, in order.{after} "
            "Revise a brief with edit_report or write_report, report set to its id. Your turn "
            "continues; when the chain is done, or you decide it is not worth continuing, write "
            "your report and call turn_end." + opened
        )
    )


# ----------------------------------------------------------------------------
# Analyst science tools — the existing ToolkitRegistry + PersistentSandbox.
# ----------------------------------------------------------------------------

def _toolkit_roots_text(contracts: Any = None) -> list[str]:
    """The roots of ``contracts`` (default every toolkit the bound contract declares), resolved, as
    model-facing text: where a role's tool descriptions say a toolkit (and its README briefings) lives."""
    from auto_research.toolkit_contract import toolkits

    return [str(Path(contract.root).resolve()) for contract in (contracts if contracts is not None else toolkits())]


class SandboxToolProvider:
    """Analyst tool surface: ``ToolkitRegistry`` tools run in a ``PersistentSandbox``.

    Mirrors the per-call routing/argument-resolution the old ``execute_tools`` did:
    map the provider-safe function name back to the dotted ``kind``, auto-inject
    ``cwd`` for ``bash_exec``, pin each ``record`` argument to a store version for toolkit tools,
    then call the sandbox. The model self-corrects on errors via the ReAct loop (it sees the
    error text and re-issues), so there is no separate retry here. Every executed
    ``ToolResult`` accumulates in ``results`` for memory/peer-summary use.
    """

    # Class-level defaults so a provider built without __init__ (tests) reads as unreceipted.
    receipts: Any | None = None
    receipt_source: str | None = None
    extra_tools: Sequence[ExtraTool] = ()
    sandbox: Any | None = None
    #: ``(store, bucket, key) -> version_id`` (``provenance.inputs.CurrentVersion``): pins a ``record``
    #: argument the model wrote without a version, before the call. Supplied by the store seam;
    #: ``None``: this provider reaches no store, so a record arrives with its version_id.
    record_versions: Callable[[str, str, str], str] | None = None
    #: The unit's view of the stores' records (``store.records.StoreRecords``): checks a version a
    #: record names, and brackets every sandbox call to record what it read and wrote in a store.
    #: ``None``: this provider reaches no store.
    store_records: Any | None = None
    cwd: Path | None = None

    def __init__(
        self,
        registry: Any,  # ToolkitRegistry — avoid import cycle
        sandbox: Any,  # PersistentSandbox
        *,
        cwd: Path | None = None,
        timeout_s: int = 300,
        web_source: Any | None = None,
        figure_sink: list[FigureRef] | None = None,
        report_workspace: ReportWorkspace | None = None,
        receipts: Any | None = None,
        receipt_source: str | None = None,
        extra_tools: Sequence[ExtraTool] = (),
        record_versions: Callable[[str, str, str], str] | None = None,
        store_records: Any | None = None,
        opener: Any | None = None,
    ) -> None:
        self.registry = registry
        self.sandbox = sandbox
        # The unit's opener (``sandbox.opener.Opener``, step 3): its ``read_file`` and the hashing of
        # its calls' inputs are answered inside its own jail. ``None``: it reads nothing, and so it
        # may mint nothing: a receipt without its inputs would lose its ancestry unseen.
        if receipts is not None and opener is None:
            raise ValueError("a provider that mints receipts hashes its calls' inputs through its unit's "
                             "opener: pass opener= (units.wiring.unit_opener)")
        self.opener = opener
        self.store_records = store_records
        self.record_versions = record_versions or (
            store_records.current_version if store_records is not None else None)
        self.cwd = cwd
        # Provenance (P1): the run's ReceiptStore and this agent's source key. Every tool call
        # mints receipts; the model sees each result labelled with its handle.
        self.receipts = receipts
        self.receipt_source = receipt_source
        self.extra_tools = list(extra_tools)
        # V-4: the agent's append-only figure catalog (its "self" source). Figures produced by
        # tool calls are appended here (deduped by path+sha), so they persist across debate rounds
        # and the agent places them by the [self:index] label its tool result names (B18).
        self.figure_sink = figure_sink
        # V-4: the per-round report-authoring workspace. When set, exposes write_report/edit_report
        # so the worker ReAct-refines its report through tools (never writing files itself).
        self.report_workspace = report_workspace
        # Optional Tavily/web QuerySource — when supplied, exposes the shared web_search tool so
        # the worker can confirm an authoritative-doc point (mission threads, calibration memos)
        # rather than guessing (its prompt promises this). In-process, never in the sandbox.
        self.web_source = web_source
        self.timeout_s = timeout_s
        self.results: list[ToolResult] = []

    def tool_definitions(self) -> list[dict]:
        # Tool search (config ``tool_search_enabled``): every *registry* tool is marked
        # ``defer_loading``, so its schema stays out of the model's context until the model
        # discovers it through the provider's search tool; the harness tools appended below
        # stay resident, which also satisfies both providers' "at least one non-deferred
        # tool" requirement. No per-tool exceptions — deferring uniformly keeps the rule
        # legible and costs at most one search turn at the start of a run. The adapters read
        # the flag and drop it from the wire when the provider has no tool search.
        defer = tool_search_config().enabled
        defs = [
            ({**d, "defer_loading": True} if defer else d)
            for d in self.registry.tool_definitions()
        ]
        # The one paged read every role has (the builtin server's 64 KB read is gone, 2026-10-17).
        contracts = getattr(self.registry, "contracts", None)
        roots = _toolkit_roots_text(contracts() if callable(contracts) else None)
        defs.append(read_file_tool_def(
            f"Give a path inside the allow-list (your folder, the toolkit{'s' if len(roots) > 1 else ''} "
            f"at {', '.join(roots)}, "
            "the analysis software); a relative path is read from your folder. The toolkit's "
            "README.md files (its root and each package) brief its domain. Files your shell wrote "
            "to /tmp are its own: read those with bash_exec.",
            path_hint="Path to the file: absolute, or relative to your folder.",
        ))
        if self.web_source is not None:
            defs.append(web_search_tool_def())
            defs.append(web_fetch_tool_def())
        # The report tools (write_report, edit_report and the universal terminal turn_end, F5c)
        # are the guard's report tool set, composed here with the report workspace
        # (`guard.report.compose`), B1.
        if getattr(self.sandbox, "environment", None) is not None:
            defs.append(list_env_tool_def())
            defs.append(use_env_tool_def())
        defs.extend(definition for definition, _ in getattr(self, "extra_tools", ()))
        return defs

    #: How the guard receipts each in-process tool's outcome (``guard.receipts.Mint``): every read
    #: here is the record of where the worker looked, its error outcomes minted flagged failed.
    MINTED: dict[str, Mint] = {
        WEB_SEARCH_TOOL: Mint("result", errors=True), WEB_FETCH_TOOL: Mint("web"),
        READ_FILE_TOOL: Mint("result", errors=True), LIST_ENV_TOOL: Mint("result", errors=True),
        USE_ENV_TOOL: Mint("result", errors=True),
    }

    def scope(self) -> Scope:
        """The unit the guard receipts this provider's calls for, read at each call."""
        return Scope(store=self.receipts, source=self.receipt_source, cwd=self.cwd,
                     records=self.store_records, record_versions=self.record_versions, opener=self.opener)

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Run one call through the tool-boundary guard (``guard.receipts``), which validates,
        brackets and receipts it; this provider supplies only the execution."""
        extra = await _run_extra_tool(getattr(self, "extra_tools", ()), name, arguments)
        if extra is not None:
            return extra
        if name in self.MINTED:
            return await guard_call(name, arguments, self.scope(), partial(self._run_in_process, name),
                                    self.MINTED[name])
        return await guard_toolkit_call(self, name, arguments, self.scope())

    # ── execution: in-process tools ──

    async def _run_in_process(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome | NotRun:
        if name == WEB_SEARCH_TOOL:
            return await execute_web_search(self.web_source, arguments)
        if name == WEB_FETCH_TOOL:
            return await execute_web_fetch(self.web_source, arguments)
        if name == LIST_ENV_TOOL:
            return await asyncio.to_thread(execute_list_env, self.sandbox, arguments)
        if name == USE_ENV_TOOL:
            return await asyncio.to_thread(partial(execute_use_env, self.sandbox, arguments))
        # read_file: opened by the worker's opener, in its own view (its reach and its own /tmp), and
        # read here from the descriptor it hands back.
        raw = str(arguments.get("path", "") or "")
        target = Path(raw) if Path(raw).is_absolute() or self.cwd is None else Path(self.cwd) / raw
        opener = self.opener
        refused: list[bool] = []

        def checked_read() -> ToolOutcome:
            try:
                if not raw or opener is None:
                    raise OutsideReach(raw)
                return execute_read_file(target, arguments, opener=opener)
            except OutsideReach:
                refused.append(True)
                return ToolOutcome(
                    text=(f"path not permitted: {raw or '(none)'} — outside the agent filesystem "
                          "allow-list (your folder, the toolkit, the analysis software)."),
                    is_error=True,
                )

        outcome = await _bounded(checked_read, target)
        return NotRun(outcome) if refused else outcome  # refused before any read: nothing to receipt

    # ── execution: calls the sandbox runs (``guard.receipts.ToolBackend``) ──

    def tool_entry(self, name: str) -> ToolEntry:
        """What the guard reads of the tool ``name`` names: its registry kind and manifest entry."""
        kind = self.registry.kind_for_function(name)
        if not self.registry.is_known(kind):
            return ToolEntry(producer=kind, known=False)
        if self.registry.is_mcp(kind):
            return ToolEntry(producer=kind, mcp=True)
        spec = self.registry.spec(kind)
        return ToolEntry(producer=kind, schema=spec.get("args_schema"), module=spec.get("module"),
                         fn=spec.get("fn"), writes=tuple(spec.get("writes") or ()), returns=spec.get("returns"))

    def refused(self, entry: ToolEntry, arguments: Mapping[str, Any]) -> ToolOutcome | None:
        """The builtin listing answers the same reach as ``read_file``: its target is asked of the
        worker's opener before anything is prepared, and a path the reach does not answer is refused
        (a missing path inside the reach goes on to the shell, which says so). ``bash_exec`` is not
        checked: it runs in the unit's shell server, whose jail is its fence."""
        if entry.producer == "mcp.builtin.list_dir":
            target = arguments.get("path")
            if target is not None and self._outside(str(target)):
                return ToolOutcome(
                    text=(f"path not permitted: {target} — outside the agent filesystem allow-list "
                          f"(your folder, the toolkit, the analysis software)."),
                    is_error=True,
                )
        return None

    def _outside(self, target: str) -> bool:
        """Whether the worker's opener answers ``target`` as nothing in its reach (no opener: nothing is)."""
        if self.opener is None:
            return True
        try:
            self.opener.stat(target)
        except OSError as exc:
            return _absent(exc) and _outside_reach(self.opener, Path(target))
        return False

    async def shell_environment(self) -> tuple[Any | None, ToolOutcome | None]:
        """The environment the worker pointed its shell at (``use_env``), looked up by name on every
        call so a rebuilt one is the current build; ``(None, None)`` for its own."""
        chosen = getattr(self.sandbox, "shell_environment", None)
        if chosen is None:
            return None, None
        available = await asyncio.to_thread(_available_environments, self.sandbox)
        match = next((env for env in available if env.name == chosen), None)
        if match is None:
            return None, ToolOutcome(
                text=f"Environment {chosen} is no longer available; call use_env to choose another.",
                is_error=True,
            )
        return match, None

    async def route(self, entry: ToolEntry, args: Mapping[str, Any]) -> tuple[Any | None, str | None, bool]:
        return await self._route_environment(entry.producer, args, (entry.schema or {}).get("properties", {}))

    def _call_timeout(self, kind: str) -> int:
        """The tool's declared ceiling (tool_config.yaml; default 300s), the hard SIGTERM backstop
        that lets a long-running tool run beyond the protective 300s cap (calls over it die with
        exit 124) — see ToolkitRegistry. Fixed per tool, NOT model-tunable: a tool's *own* timeout
        argument is the caller's graceful runtime knob, and the ceiling is set a bit above it so the
        tool times out cleanly before this hard kill."""
        ceiling_fn = getattr(self.registry, "call_timeout_ceiling", None)
        return ceiling_fn(kind) if ceiling_fn is not None else self.timeout_s

    async def run(self, call: Call) -> Mapping[str, Any]:
        entry = call.entry
        timeout = self._call_timeout(entry.producer)
        if entry.mcp:
            sent = call.sent
            if entry.shell and call.shell_env is not None:
                sent = {key: value for key, value in call.args.items() if key != "shell_env"}
                sent["command"] = _in_environment(
                    call.shell_env, str(call.args.get("command", "")), self._root_of(entry.producer),
                )
            return await self.sandbox.call_mcp_tool(entry.producer, sent, timeout_s=timeout)
        return await self.sandbox.call_tool(
            entry.module, entry.fn, call.sent, timeout_s=timeout,
            **({"environment": call.route} if call.route is not None else {}),
        )

    async def stamps(self, entry: ToolEntry, ran: bool) -> Stamps:
        """Where the call ran: the sandbox's environment for a toolkit tool and the builtin shell
        (same activation); unknown for a configured MCP server of its own. A shell (MCP) call runs in
        its server's process, launched once with the activation captured then and shared by every
        worker: not the REPL's state, so unstamped."""
        own_server = entry.producer.startswith("mcp.")
        env_fp = None if own_server or not ran else await asyncio.to_thread(_sandbox_env_fingerprint, self.sandbox)
        environment = getattr(self.sandbox, "call_environment", None) or getattr(self.sandbox, "environment", None)
        return Stamps(
            env=env_fp,
            env_default=getattr(self.sandbox, "environment", None) is None and not own_server,
            environment=environment.name if environment is not None else None,
            # The commit the REPL that ran it imported (S4: the value its keyed tools hold).
            commit=(self.sandbox.call_commit
                    if ran and not own_server and hasattr(self.sandbox, "call_commit") else ...),
            toolkit_root=self._root_of(entry.producer),
        )

    def _root_of(self, kind: str) -> Path | None:
        """The checkout of the toolkit serving ``kind`` (``ToolkitRegistry.root_of``; for the shell,
        the worker's toolkit's), ``None`` when the registry names none."""
        root_of = getattr(self.registry, "root_of", None)
        return root_of(kind) if root_of is not None else None

    def finish(self, call: Call, raw: Mapping[str, Any], figures: list, exit_code: int,
               elapsed: float) -> Finish:
        """The worker's part of the result: the shell's environment and the sandbox's notice before
        the tool's text, the figures' citable labels after it; the call recorded in ``results``."""
        prefix = ""
        if call.entry.shell and call.shell_env is not None:
            prefix += f"[shell in {call.shell_env.name}]\n"
        take_notice = getattr(self.sandbox, "take_notice", None)
        notice = take_notice() if callable(take_notice) else None
        if notice:
            prefix += f"{notice}\n"
        # V-4: accumulate produced figures into the agent's append-only "self" catalog (deduped by
        # path+sha), so they persist across rounds and stay citable by their [self:index] label.
        figure_labels: list[str] = []
        if self.figure_sink is not None and figures:
            existing = {(str(f.path), f.sha256): k for k, f in enumerate(self.figure_sink, 1)}
            for fig in figures:
                key = (str(fig.path), fig.sha256)
                if key not in existing:
                    self.figure_sink.append(fig)
                    existing[key] = len(self.figure_sink)
                figure_labels.append(f"[self:{existing[key]}] {fig.caption}")
        result = ToolResult(
            tool_name=call.entry.producer,
            stdout=raw.get("stdout", ""),
            stderr=raw.get("stderr", ""),
            exit_code=exit_code,
            figures=figures,
            elapsed_s=elapsed,
        )
        self.results.append(result)
        # B18: the one place a figure's citable label appears; place it in the report as a
        # '- [self:k]' line under # figures.
        suffix = ("\n[figures — place one with its label under # figures] " + " | ".join(figure_labels)
                  if figure_labels else "")
        return Finish(prefix=prefix, suffix=suffix, result=result)

    async def _route_environment(
        self, kind: str, args: Mapping[str, Any], schema_props: Mapping[str, Any],
    ) -> tuple[Any | None, str | None, bool]:
        """Where a toolkit call runs (env plan B3b): ``(environment or None for the REPL's own,
        error text or None, untested)``. The tested environment is the one the tool's package names
        (``tool_config.yaml`` ``env:`` → ``ar-<env>``), else the REPL's own; the caller's ``env``
        (when the tool declares no argument of that name) picks another from the catalogue and
        marks the call untested. A pipeline environment runs only in the jail: its activation is
        coder-written."""
        own = getattr(self.sandbox, "environment", None)
        tool_env = getattr(self.registry, "tool_env", None)
        tested_id = tool_env(kind) if callable(tool_env) else None
        tested = f"ar-{tested_id}" if tested_id else (own.name if own is not None else None)
        chosen = args.get("env") if "env" not in schema_props else None
        if isinstance(chosen, str) and chosen.strip().lower() in ("", "null", "none"):
            chosen = None  # an empty choice is no choice (some vendors write "null" into a string)
        if chosen is not None and not isinstance(chosen, str):
            return None, "Give env as an environment name from list_env.", False
        want = chosen.strip() if chosen else tested
        untested = want != tested
        if want is None or own is None or want == own.name:
            return None, None, untested
        available = await asyncio.to_thread(_available_environments, self.sandbox)
        match = next((env for env in available if env.name == want), None)
        if match is None:
            reach = getattr(self.sandbox, "reach", None)
            if reach is not None and not reach.allows_environment(want):
                # Outside the unit's reach (its definition names the environments it uses; step 5, G1).
                return None, (f"Environment {want} lies outside your reach: your definition names the "
                              "environments you use, and list_env lists them."
                              + ("" if chosen else " It is this tool's tested environment: give env one "
                                 "list_env lists (the result is flagged untested env), or name the "
                                 "tool in a tool_request brief.")), False
            return None, (f"Environment {want} is not available here (list_env lists what is)."
                          + ("" if chosen else " It is this tool's tested environment and has not been "
                             "built: say so in a tool_request brief.")), False
        # A build of an earlier definition kept in use (its rebuild failed, D3b) is not the tested one.
        return match, None, untested or bool(getattr(match, "superseded", False))


# ----------------------------------------------------------------------------
# Monitor tools — the `/status` reporter reads the run's own ledger (§J1).
# ----------------------------------------------------------------------------

# Defaults chosen so every result is bounded *by construction* rather than by prompting. An
# agent reading its own run log is the one place a harness can feed itself without limit —
# openai/codex#27131 is exactly that, a session log re-ingested into runaway token growth — so
# no tool here can return an unbounded slice, whatever arguments the model passes.
_HISTORY_LIMIT = 80
_HISTORY_MAX_LIMIT = 400
_EVENT_WINDOW_CHARS = 8_000
_EVENT_MAX_WINDOW_CHARS = 32_000
_GREP_LIMIT = 40


def _read_ledger(path: Path | None) -> list[dict]:
    """Every event in the run's monitor JSONL, tolerant of a torn final line.

    Re-read per call rather than cached: the run is still appending while `/status` is asked, so
    a fresh read is both simpler and more current. A hard kill can leave a half-written last
    line, which is skipped (the ledger is append-only, so nothing earlier is affected).
    """
    from auto_research.monitor.events import read_rows

    return [] if path is None else list(read_rows(path))


def _elapsed_seconds(event: dict, origin: str | None) -> float | None:
    """Seconds from the run's first event to this one (None when either stamp is unreadable)."""
    stamp = event.get("created_at")
    if not (isinstance(stamp, str) and isinstance(origin, str)):
        return None
    try:
        return (
            datetime.fromisoformat(stamp) - datetime.fromisoformat(origin)
        ).total_seconds()
    except ValueError:
        return None


def _history_row(event: dict, origin: str | None) -> str:
    """One ledger event as one line: ``seq · Lxx · $cost · +elapsed · team · actor · summary``.

    Cost and elapsed ride along because two of the three things `/status` is asked — where the
    run is, what it has produced, what it has spent — are answerable from the index alone; without
    them the model has to open an event to learn something the row could have told it.
    """
    elapsed = _elapsed_seconds(event, origin)
    cost = event.get("cost_usd_total")
    return " · ".join(
        [
            f"#{event.get('sequence', '?')}",
            f"L{event.get('level', '?')}",
            f"${float(cost):.2f}" if isinstance(cost, (int, float)) else "$-",
            f"+{int(elapsed // 60)}m" if elapsed is not None else "+?",
            str(event.get("team", "?")),
            str(event.get("actor") or "-"),
            f"{event.get('event', '?')} — {event.get('summary', '')}",
        ]
    )


class MonitorToolProvider:
    """Read-only tools over one run's monitor JSONL, for the `/status` reporter.

    The ledger is the run's single source of truth (§J1) — every node, verdict, tool call, gate
    result, HITL command and priced model call, in order, with its `data` payload. The old
    `/status` flattened the last 80 events into `[Lx] team · event — summary` strings and dropped
    every payload, so a question like "what did the reviewer decide?" could see *that* a verdict
    happened and never what it said. These three tools let the reporter search the index and then
    open what it found, instead of being handed a fixed window someone else chose.

    Read-only by construction, not by instruction: no tool takes a path, so there is nothing to
    confine — the provider is built with the run's own ledger path and can reach nothing else
    (``read_file`` here reads that one file by line range).
    """

    def __init__(self, jsonl_path: Path | None) -> None:
        self.jsonl_path = Path(jsonl_path) if jsonl_path is not None else None

    def tool_definitions(self) -> list[dict]:
        return [
            {
                "name": "brief_history",
                "description": (
                    "Index of the run's event log: one line per event, newest last. Filter, then "
                    "open anything interesting with ledger_event. Levels run 1 (most important) "
                    "to 10 (chattiest), so max_lvl=4 means significant events only."
                ),
                "input_schema": {
                    "type": "object",
                    "description": (
                        "All filters combine (AND). Start broad (max_lvl=4) to see the shape of "
                        "the run, then narrow with event_prefix or actor."
                    ),
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": (
                                f"Rows to return (default {_HISTORY_LIMIT}, max "
                                f"{_HISTORY_MAX_LIMIT}), counted from the end that `order` names."
                            ),
                        },
                        "order": {
                            "type": "string",
                            "enum": ["tail", "head"],
                            "description": (
                                "Which end to take: 'tail' (default) for what just happened, "
                                "'head' for how the run began. Rows always read oldest→newest."
                            ),
                        },
                        "min_lvl": {
                            "type": "integer",
                            "description": "Keep events at this level or chattier (1-10).",
                        },
                        "max_lvl": {
                            "type": "integer",
                            "description": (
                                "Keep events at this level or MORE important (1-10). 4 is the "
                                "significant-events line: spawns, turn starts, verdicts, gate "
                                "results, commits, human questions."
                            ),
                        },
                        "min_seq": {
                            "type": "integer",
                            "description": "Keep events with sequence >= this.",
                        },
                        "max_seq": {
                            "type": "integer",
                            "description": "Keep events with sequence <= this.",
                        },
                        "event_prefix": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Keep events whose dotted name starts with any of these — event "
                                "names are hierarchical (`analyst.brief.tool_result`), so a prefix "
                                "selects one kind of activity: `analyst.` every analyst's events, "
                                "`reviewer.` the reviewer's, `spawn.` the briefs handed to children "
                                "and their reports (a unit's start is its `unit.spawn` line), "
                                "`route.` the line opening each of the root's turns."
                            ),
                        },
                        "actor": {
                            "type": "string",
                            "description": (
                                "Keep one unit's events, by its instance name (a spawned unit's is "
                                "the name its parent gave it, on its `unit.spawn` line), so this "
                                "separates units of one definition that a prefix or team filter "
                                "would merge."
                            ),
                        },
                        "team": {
                            "type": "string",
                            "description": "Keep one team's events (the ledger's own grouping).",
                        },
                        "contains": {
                            "type": "string",
                            "description": (
                                "Keep events whose summary contains this text "
                                "(case-insensitive). Searches summaries only — to search inside "
                                "event payloads use ledger_grep."
                            ),
                        },
                    },
                },
            },
            {
                "name": "ledger_event",
                "description": (
                    "One event in full, including its data payload — the verdict text, the gate "
                    "reasons, the tool arguments. Windowed: a payload can be very large."
                ),
                "input_schema": {
                    "type": "object",
                    "description": (
                        "Get the sequence number from brief_history or ledger_grep first. The "
                        "reply names the payload's total size and the next offset, so a large "
                        "event can be walked window by window."
                    ),
                    "properties": {
                        "sequence": {
                            "type": "integer",
                            "description": "The event's sequence number (the #N in a history row).",
                        },
                        "max_chars": {
                            "type": "integer",
                            "description": (
                                f"Payload characters to return (default {_EVENT_WINDOW_CHARS}, "
                                f"max {_EVENT_MAX_WINDOW_CHARS})."
                            ),
                        },
                        "bias": {
                            "type": "integer",
                            "description": (
                                "Character offset into the payload (default 0). Negative reads "
                                "from the end — where a long tool dump keeps its errors and "
                                "results."
                            ),
                        },
                    },
                    "required": ["sequence"],
                },
            },
            {
                "name": "ledger_grep",
                "description": (
                    "Search inside event payloads and return matching events as index rows — the "
                    "only way to find an event by its content rather than its name."
                ),
                "input_schema": {
                    "type": "object",
                    "description": (
                        "Returns index rows, never raw payload text: open a hit with ledger_event "
                        "to read it. Use for names, identifiers, error strings, paths."
                    ),
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "Case-insensitive substring to find in the payload.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": f"Maximum matches (default {_GREP_LIMIT}).",
                        },
                        "max_lvl": {
                            "type": "integer",
                            "description": "Search only events at this level or more important.",
                        },
                    },
                    "required": ["pattern"],
                },
            },
            # The run's log as text, one event per line: the same paged read every role has, so
            # a whole-ledger read is bounded however long the events are.
            read_file_tool_def("It reads this run's event log (monitor.jsonl), one JSON event per line.",
                               path_hint=None, max_chars=_EVENT_MAX_WINDOW_CHARS),
        ]

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if name == READ_FILE_TOOL:
            if self.jsonl_path is None:
                return ToolOutcome(text="The run's event log is empty or unreadable.")
            # This provider's own bound (`ledger_event`'s largest window), not the general one.
            return await _bounded_read(self.jsonl_path, arguments, max_chars=_EVENT_MAX_WINDOW_CHARS)
        events = _read_ledger(self.jsonl_path)
        if not events:
            return ToolOutcome(text="The run's event log is empty or unreadable.")
        origin = events[0].get("created_at")
        if name == "brief_history":
            return ToolOutcome(text=self._history(events, origin, arguments))
        if name == "ledger_event":
            return ToolOutcome(text=self._event(events, arguments))
        if name == "ledger_grep":
            return ToolOutcome(text=self._grep(events, origin, arguments))
        return ToolOutcome(text=f"unknown tool: {name}", is_error=True)

    def _history(self, events: list[dict], origin: str | None, args: Mapping[str, Any]) -> str:
        rows = [e for e in events if _ledger_match(e, args)]
        if not rows:
            return "No events match those filters."
        limit = min(max(1, int(args.get("limit") or _HISTORY_LIMIT)), _HISTORY_MAX_LIMIT)
        head = str(args.get("order") or "tail") == "head"
        window = rows[:limit] if head else rows[-limit:]
        body = "\n".join(_history_row(e, origin) for e in window)
        note = (
            f"\n\n[{len(window)} of {len(rows)} matching events "
            f"({'oldest' if head else 'newest'} {len(window)}); {len(events)} in the log]"
        )
        return body + note

    def _event(self, events: list[dict], args: Mapping[str, Any]) -> str:
        try:
            wanted = int(args.get("sequence"))
        except (TypeError, ValueError):
            return "ledger_event needs a numeric `sequence` (the #N from a history row)."
        match = next((e for e in events if e.get("sequence") == wanted), None)
        if match is None:
            return f"No event #{wanted} in this log (it holds {len(events)} events)."
        # ensure_ascii=False: payloads carry σ, ±, degree signs and unit strings, and \u03c3 is
        # both unreadable to the reporter and more tokens than the character it escapes.
        payload = json.dumps(
            match.get("data") or {}, indent=2, sort_keys=True, default=str, ensure_ascii=False
        )
        window = min(
            max(1, int(args.get("max_chars") or _EVENT_WINDOW_CHARS)), _EVENT_MAX_WINDOW_CHARS
        )
        bias = int(args.get("bias") or 0)
        start = max(0, len(payload) + bias) if bias < 0 else min(bias, len(payload))
        chunk = payload[start : start + window]
        header = "\n".join(
            f"{key}: {match.get(key)}"
            for key in ("sequence", "created_at", "level", "team", "actor", "event", "summary",
                        "cost_usd_total")
        )
        footer = f"\n\n[data chars {start}–{start + len(chunk)} of {len(payload)}"
        footer += (
            f"; continue with bias={start + len(chunk)}]"
            if start + len(chunk) < len(payload)
            else "; end of payload]"
        )
        return f"{header}\n\ndata:\n{chunk}{footer}"

    def _grep(self, events: list[dict], origin: str | None, args: Mapping[str, Any]) -> str:
        pattern = str(args.get("pattern") or "").lower()
        if not pattern:
            return "ledger_grep needs a `pattern`."
        limit = min(max(1, int(args.get("limit") or _GREP_LIMIT)), _HISTORY_MAX_LIMIT)
        ceiling = args.get("max_lvl")
        hits = []
        for event in events:
            if ceiling is not None and int(event.get("level", 10)) > int(ceiling):
                continue
            blob = json.dumps(
                event.get("data") or {}, default=str, ensure_ascii=False
            ).lower()  # match on the real characters, not their \uXXXX escapes
            if pattern in blob:
                hits.append(event)
                if len(hits) >= limit:
                    break
        if not hits:
            return f"No event payload contains {pattern!r}."
        body = "\n".join(_history_row(e, origin) for e in hits)
        return f"{body}\n\n[{len(hits)} match(es); open one with ledger_event]"


def _ledger_match(event: dict, args: Mapping[str, Any]) -> bool:
    """Whether one event passes every supplied `brief_history` filter (unset filters pass)."""
    level = int(event.get("level", 10))
    sequence = int(event.get("sequence", 0))
    checks = (
        (args.get("min_lvl") is None or level >= int(args["min_lvl"])),
        (args.get("max_lvl") is None or level <= int(args["max_lvl"])),
        (args.get("min_seq") is None or sequence >= int(args["min_seq"])),
        (args.get("max_seq") is None or sequence <= int(args["max_seq"])),
        (args.get("actor") is None or event.get("actor") == args["actor"]),
        (args.get("team") is None or event.get("team") == args["team"]),
        (
            not args.get("event_prefix")
            or any(
                str(event.get("event", "")).startswith(p)
                for p in _as_list(args["event_prefix"])
            )
        ),
        (
            args.get("contains") is None
            or str(args["contains"]).lower() in str(event.get("summary", "")).lower()
        ),
    )
    return all(checks)


def _as_list(value: Any) -> list[str]:
    """Accept a single string or a list — models pass either for an array-typed argument."""
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value or []]


# ----------------------------------------------------------------------------
# Read-only inspection tools — reviewer / analyst-lead (in-process, no sandbox).
# ----------------------------------------------------------------------------


#: How far past a full window a file read keeps counting lines, to name the total in its footer;
#: a longer file's footer says more lines follow instead (so a read never costs O(file)).
_COUNT_AHEAD_CHARS = 20_000_000


def _page(
    lines: Iterable[tuple[str, int]], offset: int = 1, limit: int = _DEFAULT_LINE_LIMIT, *,
    resume_hint: str = "read_file", max_chars: int = _MAX_WINDOW_CHARS,
) -> dict:
    """A ``cat -n`` window over ``lines`` — ``(shown text, full length)`` pairs, read once.

    At most ``limit`` lines from ``offset`` (1-indexed, clamped to the last line) and at most
    ``max_chars`` characters (whole lines; the first line always). A line longer than
    ``_MAX_LINE_CHARS`` is cut with a ``… [+N chars]`` marker. When lines remain, the footer names
    the next ``offset`` and the tool (``resume_hint``) to continue with, so no cut is silent (F8);
    the total is named when counting it stays within ``_COUNT_AHEAD_CHARS`` past the window.
    """
    limit = max(1, limit)
    offset = max(1, offset)
    window: list[str] = []
    size = 0
    total = 0
    full_at: int | None = None
    ahead = 0
    last: tuple[str, int] | None = None
    counted = True
    for total, (text, length) in enumerate(lines, 1):
        last = (text, length)
        if full_at is not None:
            ahead += length + 1  # the newline too: a file of empty lines is not free to count
            if ahead > _COUNT_AHEAD_CHARS:
                counted = False
                break
            continue
        if total < offset:
            continue
        shown = _cut_line(text, length)
        if window and (len(window) >= limit or size + len(shown) + len(f"{total:>6}\t") + 1 > max_chars):
            full_at = total
            continue
        row = f"{total:>6}\t{shown}"
        window.append(row)
        size += len(row) + 1
    start = offset
    if not window and total and last is not None:  # offset past the end: the last line
        start = total
        window = [f"{total:>6}\t{_cut_line(*last)}"]
    elif not total:
        start = 1
    end = start + len(window) - 1 if window else 0
    truncated = full_at is not None or end < total
    body = "\n".join(window)
    if truncated:
        of = f" of {total}" if counted else "; more lines follow"
        body += f"\n\n[read lines {start}–{end}{of}; call {resume_hint} with offset={end + 1} to continue]"
    return {"content": body, "total_lines": total if counted else None, "start_line": start,
            "end_line": end, "truncated": truncated}


def _cut_line(text: str, length: int) -> str:
    text = text[:_MAX_LINE_CHARS]
    return text if length <= _MAX_LINE_CHARS else f"{text}… [+{length - _MAX_LINE_CHARS:,} chars]"


def _bounded_lines(handle: Any) -> Iterable[tuple[str, int]]:
    """``(first _MAX_LINE_CHARS characters, full length)`` per line, never holding a whole long line
    (a file with no newline can be gigabytes). Ends at ``\n``; a trailing ``\r`` is dropped."""
    while True:
        chunk = handle.readline(_MAX_LINE_CHARS + 1)
        if not chunk:
            return
        head, length = chunk, len(chunk)
        while not chunk.endswith("\n"):
            chunk = handle.readline(1 << 20)
            if not chunk:
                break
            length += len(chunk)
        if (chunk.endswith("\n") and length):
            length -= 1
            if head.endswith("\n"):
                head = head[:-1]
        if head.endswith("\r"):
            head, length = head[:-1], length - 1
        yield head, length


def _page_text_lines(
    text: str, offset: int = 1, limit: int = _DEFAULT_LINE_LIMIT, *, resume_hint: str = "read_file"
) -> dict:
    """:func:`_page` over a text already in memory (``web_fetch``'s extracted page)."""
    return _page(((line, len(line)) for line in text.splitlines()), offset, limit, resume_hint=resume_hint)


def _read_lines(
    path: Path, offset: int = 1, limit: int = _DEFAULT_LINE_LIMIT, *, max_chars: int = _MAX_WINDOW_CHARS,
    opener: Any | None = None,
) -> dict:
    """Read a file by line range (``cat -n`` style), streaming it in bounded chunks. A file that is
    not a regular file (a FIFO would block) or holds a NUL in its first 8 KB (binary: read it with
    a toolkit tool) raises ``OSError``; so does any read failure — the caller answers it. With
    ``opener`` (the unit's, ``sandbox.opener.Opener``) the file is opened in the unit's own view and
    read here from the descriptor it hands back (:func:`_open_in_reach`); without one, on the host
    (the status monitor's own ledger)."""
    target = Path(path)
    if opener is not None:
        with _open_in_reach(opener, target) as raw:
            if b"\x00" in raw.read(8192):
                raise OSError(f"{target} is a binary file; read it with a toolkit tool")
            raw.seek(0)
            with io.TextIOWrapper(raw, encoding="utf-8", errors="replace") as handle:  # universal newlines
                return _page(_bounded_lines(handle), offset, limit, resume_hint="read_file", max_chars=max_chars)
    if not target.exists():
        raise FileNotFoundError(f"{target} does not exist")
    if target.is_dir():
        raise IsADirectoryError(f"{target} is a folder; list it with list_dir")
    if not target.is_file():
        raise OSError(f"{target} is not a regular file")
    with open(target, "rb") as raw:
        if b"\x00" in raw.read(8192):
            raise OSError(f"{target} is a binary file; read it with a toolkit tool")
    with open(target, encoding="utf-8", errors="replace") as handle:  # universal newlines
        return _page(_bounded_lines(handle), offset, limit, resume_hint="read_file", max_chars=max_chars)


def read_file_tool_def(
    where: str, *, path_hint: str | None = "Absolute path to the file.", max_chars: int = _MAX_WINDOW_CHARS,
) -> dict:
    """The one ``read_file`` definition every role is given; ``where`` says what it may read.
    ``path_hint=None``: the tool reads one fixed file and takes no path."""
    properties: dict[str, Any] = {}
    takes_path = path_hint is not None
    if takes_path:
        properties["path"] = {"type": "string", "description": path_hint}
    properties["offset"] = {"type": "integer", "description": "1-indexed line to start at (default 1)."}
    properties["limit"] = {"type": "integer", "description": f"Maximum lines to return (default {_DEFAULT_LINE_LIMIT})."}
    return {
        "name": "read_file",
        "description": (
            f"Read a UTF-8 text file by line range. {where} Returns lines numbered cat -n style, at "
            f"most {_DEFAULT_LINE_LIMIT} lines or {max_chars:,} characters per call; a line "
            f"longer than {_MAX_LINE_CHARS:,} characters is cut with a note. When the file goes on, "
            "the output ends with a note naming the offset to continue from: call again with that "
            "offset to read on."
        ),
        "input_schema": {"type": "object", "properties": properties, "required": ["path"] if takes_path else []},
    }


#: A read that has not returned by then (a hung network mount) is answered and left behind.
_READ_TIMEOUT_S = 60


async def _bounded(read: Callable[[], ToolOutcome], target: Path) -> ToolOutcome:
    """``read`` off the event loop, answered within ``_READ_TIMEOUT_S`` (the thread is left to end)."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(read), timeout=_READ_TIMEOUT_S)
    except asyncio.TimeoutError:
        return ToolOutcome(text=f"{target}: the read did not finish in {_READ_TIMEOUT_S} s.", is_error=True)


async def _bounded_read(target: Path, arguments: Mapping[str, Any], *, max_chars: int = _MAX_WINDOW_CHARS) -> ToolOutcome:
    """:func:`execute_read_file` off the event loop, answered within ``_READ_TIMEOUT_S``."""
    return await _bounded(partial(execute_read_file, target, arguments, max_chars=max_chars), target)


class OutsideReach(Exception):
    """A path the unit's opener answered absent that names no place of its reach: the read is refused
    as before, with the refusal text, rather than answered as a missing file."""


def _outside_reach(opener: Any, path: Path) -> bool:
    """Whether ``path``, as written, names no place of ``opener``'s unit: not absolute, or inside none
    of its roots (as configured or resolved) nor its ``/tmp`` (an opener's own, empty ``/tmp`` is no
    place). Only how a refused read is told: the decision is the opener's, in the unit's view."""
    if not Path(path).is_absolute():
        return True
    named = Path(os.path.normpath(path))
    roots = {Path(root) for root in (*opener.policy.ro, *opener.roots)}
    if opener.owns_tmp:
        roots.discard(Path("/tmp"))
    return not any(named == root or named.is_relative_to(root) for root in roots)


def _absent(exc: OSError) -> bool:
    return exc.errno in (errno.ENOENT, errno.EINVAL)


def _open_in_reach(opener: Any, target: Path) -> Any:
    """``target`` opened by the unit's opener (``Opened``, read here from its descriptor). Raises
    :class:`OutsideReach` for a path outside the reach, else ``OSError`` in a host read's words."""
    try:
        return opener.open(target)
    except OSError as exc:
        if _absent(exc) and _outside_reach(opener, target):
            raise OutsideReach(str(target)) from None
        if exc.errno == errno.ENOENT:
            raise FileNotFoundError(f"{target} does not exist") from None
        if exc.errno == errno.EISDIR:
            raise IsADirectoryError(f"{target} is a folder; list it with list_dir") from None
        if exc.errno == errno.EINVAL:
            raise OSError(f"{target} is not a regular file") from None
        raise


def _list_in_reach(opener: Any, target: Path) -> list[str]:
    """The names in folder ``target``, listed by the unit's opener. Raises :class:`OutsideReach` for
    a path outside the reach, else ``OSError``."""
    try:
        return opener.list(target)
    except OSError as exc:
        if _absent(exc) and _outside_reach(opener, target):
            raise OutsideReach(str(target)) from None
        raise


def _int_arg(arguments: Mapping[str, Any], name: str, default: int) -> int:
    """An integer argument a model wrote: missing, ``None`` or ``""`` is the default; ``"150, "`` or
    ``1e400`` raises, for the caller to answer."""
    value = arguments.get(name)
    return default if value is None or value == "" else int(value)


def execute_read_file(
    target: Path, arguments: Mapping[str, Any], *, max_chars: int = _MAX_WINDOW_CHARS,
    opener: Any | None = None,
) -> ToolOutcome:
    """Read ``target`` by line range for any role (through the unit's ``opener``, :func:`_read_lines`);
    a malformed argument is the model's to fix. A path outside the reach raises :class:`OutsideReach`
    for the caller to refuse."""
    try:
        page = _read_lines(
            target, offset=_int_arg(arguments, "offset", 1),
            limit=_int_arg(arguments, "limit", _DEFAULT_LINE_LIMIT), max_chars=max_chars, opener=opener,
        )
    except OSError as exc:
        return ToolOutcome(text=f"{type(exc).__name__}: {exc}", is_error=True)
    except (ValueError, TypeError, OverflowError) as exc:
        # A malformed argument (live: offset='150, ') is the model's slip to correct.
        return ToolOutcome(
            text=f"invalid argument: {type(exc).__name__}: {exc}. offset and limit must be plain integers.",
            is_error=True,
        )
    return ToolOutcome(text=page["content"] or "(empty)")


class ReadOnlyToolProvider:
    """Lightweight in-process tools for the reviewer/lead to investigate before deciding.

    ``read_file`` / ``list_dir`` are answered by the unit's ``opener`` (``sandbox.opener.Opener``,
    step 3) inside its own jail, which mounts exactly its reach; ``roots`` names that reach's folders
    in the tools' descriptions. Without an opener nothing is readable. ``text_search`` queries the
    local knowledge base via the retrieval backend. No science sandbox is involved.
    """

    receipts: Any | None = None
    receipt_source: str | None = None
    extra_tools: Sequence[ExtraTool] = ()
    #: The unit's coding pipeline (``units.pipeline.Pipeline``) when the turn holds one: its tools
    #: arrive among ``extra_tools``, its ``coder`` address is read here by the channel. ``None``: none.
    pipeline: Any | None = None

    def __init__(
        self,
        *,
        roots: Sequence[Path],
        retrieval: Any | None = None,
        web_source: Any | None = None,
        include_text_search: bool = True,
        include_open_paper: bool = True,
        catalog: Mapping[str, Any] | None = None,
        authoring_session: Any | None = None,
        report_workspace: ReportWorkspace | None = None,
        turn_end_validator: Callable[[], list[str]] | None = None,
        receipts: Any | None = None,
        receipt_source: str | None = None,
        extra_tools: Sequence[ExtraTool] = (),
        opener: Any | None = None,
        pipeline: Any | None = None,
    ) -> None:
        # Provenance (P1): read results are receipted like any tool output, as the record of where
        # a role looked; only a toolkit tool's return or a commit is evidence (`is_evidence`, human
        # ruling 2026-09-25). Role-specific tools arrive through `extra_tools`.
        self.receipts = receipts
        self.receipt_source = receipt_source
        self.extra_tools = list(extra_tools)
        self.roots = [Path(r).resolve() for r in roots]
        self.opener = opener
        self.turn_end_validator = turn_end_validator
        self.retrieval = retrieval
        # V-4: the analyst lead's per-round report-authoring workspace (write_report/edit_report).
        # Set per adjudication by the lead (its per-worker figure catalog + subordinate reports);
        # None outside adjudication (so decide_authoring/drive_authoring never see the report tools).
        self.report_workspace = report_workspace
        # One fixed authoring session this source drives (``drive_authoring``, benchmarks): its drive
        # tools (``units.pipeline.session_tools``) join the extra tools. A unit's turn reaches its
        # sessions through its coding pipeline instead (``pipeline``, row K4). None ⇒ neither.
        self.authoring_session = authoring_session
        if authoring_session is not None:
            from auto_research.units.pipeline import session_tools

            self.extra_tools += session_tools(lambda: authoring_session, scope=self.scope)
        self.pipeline = pipeline
        # The analyst lead (not the reviewer) reads the stores' catalogs (``catalog_query``) to see
        # what data the stores hold before it briefs a tool: store name → its own reader-class login
        # (``store.keys.Credentials``, step 0b S9). Empty or None ⇒ the tool is not declared.
        self.catalog = dict(catalog or {})
        # Optional Tavily/web QuerySource — when supplied (analyst lead), exposes a
        # web_search tool so the lead can consult authoritative documentation (mission
        # threads, calibration memos) before triaging a tool request or answering the
        # author, rather than guessing (CLAUDE.md §9.3 escalation ladder).
        self.web_source = web_source
        # The papers knowledge base is irrelevant to pure code review, so the §9.3
        # co-lead reviewer omits text_search (roots = the toolkit worktree instead).
        # text_search + open_paper are gated together as the knowledge-base toolset.
        self.include_text_search = include_text_search
        # The reviewer reads papers as receipted text through its own read_paper (extra_tools);
        # the native-PDF open_paper stays off for it (human ruling, 2026-09-24).
        self.include_open_paper = include_open_paper
        # Paths opened via open_paper this session — the reviewer's cited_paths are
        # intersected with this so a citation can only name a paper actually read.
        self.opened_paths: list[Path] = []

    def for_turn(
        self,
        *,
        web: bool = True,
        catalog: bool = True,
        extra_tools: Sequence[ExtraTool] = (),
        **turn: Any,
    ) -> "ReadOnlyToolProvider":
        """A provider for one unit turn (Phase 3 step 1, C2): this one's configuration (its roots,
        opener, knowledge base, receipts and flags) with the turn's own fields in ``turn``
        (``report_workspace``, ``cycle``, ``receipts``, ``receipt_source``, ``include_text_search``,
        ``include_open_paper``), its web source and catalog kept as ``web`` and ``catalog`` say, and
        ``extra_tools`` after this one's. The papers it opens are recorded on this one's list. This
        provider is never changed, so a later turn starts from the same configuration."""
        fields: dict[str, Any] = {
            "include_text_search": self.include_text_search,
            "include_open_paper": self.include_open_paper,
            "receipts": self.receipts,
            "receipt_source": self.receipt_source,
            "opener": self.opener,
            **turn,
        }
        provider = ReadOnlyToolProvider(
            roots=self.roots,
            retrieval=self.retrieval,
            web_source=self.web_source if web else None,
            catalog=self.catalog if catalog else None,
            extra_tools=[*getattr(self, "extra_tools", ()), *extra_tools],
            **fields,
        )
        provider.opened_paths = self.opened_paths
        return provider

    def _roots_text(self) -> str:
        toolkit_roots = _toolkit_roots_text()
        return ", ".join(f"{r} (the toolkit; its README.md files brief its domain)"
                         if str(r) in toolkit_roots else str(r) for r in self.roots)

    def tool_definitions(self) -> list[dict]:
        from auto_research.agents.paper_tools import READ_PAPER_TOOL

        roots_text = self._roots_text()
        extras = [definition for definition, _ in getattr(self, "extra_tools", ())]
        # read_file names the PDF reader the turn declares, none when it declares neither.
        pdf = ("open_paper" if self.include_text_search and self.include_open_paper
               else READ_PAPER_TOOL if any(d.get("name") == READ_PAPER_TOOL for d in extras) else None)
        definitions = [
            read_file_tool_def(
                f"Give an absolute path inside one of the permitted roots: {roots_text}. Text only"
                + (f"; read a local PDF with {pdf} instead." if pdf else "."),
                path_hint="Absolute path to the file, inside a permitted root.",
            ),
            {
                "name": "list_dir",
                "description": (
                    "List the entries of a directory. Give an absolute path inside one of the "
                    f"permitted roots: {roots_text}."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Absolute path to the directory, inside a permitted root.",
                        }
                    },
                    "required": ["path"],
                },
            },
        ]
        if self.include_text_search:
            definitions.append(
                {
                    "name": "text_search",
                    "description": (
                        "Full-text search the local knowledge base of ingested papers; returns "
                        "the file paths of the best matches."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Keywords or a phrase to match against ingested papers.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Maximum number of paper paths to return (default 5).",
                            },
                        },
                        "required": ["query"],
                    },
                }
            )
        if self.include_text_search and self.include_open_paper:
            definitions.append(
                {
                    "name": "open_paper",
                    "description": (
                        "Open a local PDF to read it, as your model reads a paper, before citing. "
                        "Pass a path "
                        "from text_search. The papers you open and actually use are exactly the "
                        "ones to list in the verdict's cited_paths; the report's References "
                        "section links to those files. A paper too large for the model's provider "
                        "is reported back with the reason, so you can cite it from its "
                        "text_search metadata instead."
                    ),
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Absolute path to a local PDF returned by text_search.",
                            }
                        },
                        "required": ["path"],
                    },
                }
            )
        if self.web_source is not None:
            definitions.append(web_search_tool_def())
            definitions.append(web_fetch_tool_def())
        if self.catalog:
            definitions.append(catalog_query_tool_def(sorted(self.catalog)))
        # The coding pipeline's tools are extra tools (``units.pipeline``, row K4), declared for the
        # whole turn the pipeline is enabled in, never with a live session: a declared set that
        # shrinks mid-conversation is the "Tool reference not found" run-killer (2026-07-29).
        # The report tools (write_report and edit_report with a report workspace, turn_end with a
        # turn_end_validator) are the guard's report tool set (`guard.report.compose`), B1.
        # The coding pipeline's tools first (they sit before the report tools), then the others.
        definitions.extend(d for d in extras if d.get("name") in CODING_PIPELINE_NAMES)
        definitions.extend(d for d in extras if d.get("name") not in CODING_PIPELINE_NAMES)
        return definitions

    def _refusal(self, target: Path, action: str = "Use an absolute path") -> ToolOutcome:
        return ToolOutcome(
            text=f"path not permitted: {target}. {action} inside one of the permitted roots: {self._roots_text()}",
            is_error=True,
        )

    #: How the guard receipts what a read-only role reads (``guard.receipts.Mint``): the record of
    #: where it looked, never evidence; each under its own harness name, the catalog query included
    #: (``provenance.store.is_evidence``). An error outcome is not minted.
    MINTED: dict[str, Mint] = {
        "read_file": Mint("result"), "list_dir": Mint("result"), "text_search": Mint("result"),
        CATALOG_QUERY_TOOL: Mint("result"), WEB_SEARCH_TOOL: Mint("result"), WEB_FETCH_TOOL: Mint("web"),
    }

    def scope(self) -> Scope:
        """The unit the guard receipts this provider's calls for, read at each call."""
        return Scope(store=self.receipts, source=self.receipt_source, opener=self.opener)

    async def execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Run one call through the tool-boundary guard (``guard.receipts``); this provider supplies
        only the execution."""
        extra = await _run_extra_tool(getattr(self, "extra_tools", ()), name, arguments)
        if extra is not None:
            return extra
        return await guard_call(name, arguments, self.scope(), partial(self._execute, name),
                                self.MINTED.get(name))

    async def _execute(self, name: str, arguments: Mapping[str, Any]) -> ToolOutcome:
        if name == CATALOG_QUERY_TOOL and self.catalog:
            return await execute_catalog_query(self.catalog, arguments)
        if name in ("read_file", "list_dir"):
            target = Path(str(arguments.get("path", "")))
            opener = self.opener

            def read() -> ToolOutcome:
                # Answered inside the unit's jail by its opener, off the loop (a hung mount blocks).
                try:
                    if opener is None:
                        raise OutsideReach(str(target))
                    if name == "read_file":
                        return execute_read_file(target, arguments, opener=opener)
                    try:
                        names = _list_in_reach(opener, target)
                    except OSError as exc:
                        return ToolOutcome(text=f"{type(exc).__name__}: {exc}", is_error=True)
                    return ToolOutcome(text=json.dumps(names) or "(empty)")
                except OutsideReach:
                    return self._refusal(target)

            return await _bounded(read, target)

        if name == "text_search":
            from auto_research.retrieval import text_search_paths

            try:
                paths = await text_search_paths(
                    str(arguments.get("query", "")),
                    limit=int(arguments.get("limit", 5)),
                    backend=self.retrieval,
                )
            except Exception as exc:  # noqa: BLE001 — keep the loop alive
                return ToolOutcome(
                    text=f"text_search failed: {type(exc).__name__}: {exc}", is_error=True
                )
            text = "\n".join(str(p) for p in paths) or "(no local matches)"
            return ToolOutcome(text=text)

        if name == "open_paper" and self.include_text_search and self.include_open_paper:
            target = Path(str(arguments.get("path", "")))
            resolved = target.resolve()
            if resolved not in self.opened_paths and len(self.opened_paths) >= _OPEN_PAPER_CAP:
                return ToolOutcome(
                    text=(
                        f"open_paper limit reached ({_OPEN_PAPER_CAP} papers). Decide and cite "
                        "from the papers already opened."
                    ),
                    is_error=True,
                )

            def head_and_digest() -> tuple[bytes, str]:
                # Opened by the unit's opener, in its own view; hashed here from the descriptor.
                if self.opener is None:
                    raise OutsideReach(str(target))
                with _open_in_reach(self.opener, target) as handle:
                    head = handle.read(1024)
                    handle.seek(0)
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        digest.update(chunk)
                return head, digest.hexdigest()

            try:
                # No size cap here. Whether a PDF fits is a *provider* question — bytes, pages,
                # and how much other media the request already carries — and only the adapter sees
                # all of that (`models/providers/_media.py`). A blanket 8 MB rule refused papers
                # every provider would have accepted, and still missed the limits that matter.
                # Same %PDF- signature check the downloader uses, so only real PDFs attach.
                head, digest = await asyncio.to_thread(head_and_digest)
                if b"%PDF-" not in head:
                    return ToolOutcome(
                        text=f"not a readable PDF: {target}", is_error=True
                    )
                doc = document_from_file(target, sha256=digest)
            except OutsideReach:
                return self._refusal(target, "Open a paper path")
            except OSError as exc:
                return ToolOutcome(text=f"{type(exc).__name__}: {exc}", is_error=True)
            if resolved not in self.opened_paths:
                self.opened_paths.append(resolved)
            return ToolOutcome(
                text=f"opened '{doc.title}' ({target}); the paper follows in this conversation.",
                documents=[doc],
            )

        if name == WEB_SEARCH_TOOL:
            return await execute_web_search(self.web_source, arguments)
        if name == WEB_FETCH_TOOL:
            return await execute_web_fetch(self.web_source, arguments)

        return ToolOutcome(text=f"unknown tool: {name}", is_error=True)


#: The report executors and the lock, moved to the guard (Phase 3 step 1, B1): read from there on
#: first use, since `guard.report` imports this module.
_MOVED_TO_GUARD_REPORT = frozenset(
    {"execute_turn_end", "execute_edit_report", "execute_write_report", "lock_turn_reports"}
)


def __getattr__(name: str) -> Any:
    if name in _MOVED_TO_GUARD_REPORT:
        from auto_research.guard import report

        return getattr(report, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
