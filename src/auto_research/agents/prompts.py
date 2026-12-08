"""Runtime prompt loading for agent roles."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

# Role names here MUST mirror the role keys in config/models.yaml (one name per role,
# no divergent aliases) so the two configs stay maintainable together. Not every model
# role needs a prompt; ``session_compactor`` is a prompt with no model role (the compaction
# fork runs on each seat's own model).
PromptRole = Literal[
    "reviewer",
    "librarian_io",
    "analyst",
    "analyst_colead",
    "coder",
    "status_monitor",
    "session_compactor",
    "overseer",
]

PROMPT_FILENAMES: dict[PromptRole, str] = {
    "reviewer": "reviewer.md",
    "librarian_io": "librarian_io.md",
    # Every analyst (step 6a row S): what a unit does is its brief; its spans render for what it holds.
    "analyst": "analyst.md",
    # Phase 2: the provider-decorrelated GPT co-lead's code-review system prompt
    # (CLAUDE.md §9.3 step 4). Loaded by the review hook for the structured verdict.
    "analyst_colead": "analyst_colead.md",
    # Phase 2: the Sonnet author's system prompt (CLAUDE.md §9.3). Loaded by merge_flow
    # and passed to the Claude Agent SDK; same governance check as the other prompts.
    "coder": "coder.md",
    # The light role answering the HITL `/status` command over the run's event log. It is a
    # runtime LLM like any other, so its prompt lives here rather than inline in `hitl/commands.py`
    # (§4: runtime agents are configured only from `prompts/`), which also puts it under
    # `load_prompt`'s governance-reference check.
    "status_monitor": "status_monitor.md",
    # Not a model role: the instruction appended to a seat's own conversation when it forks to
    # compact its context (``agents/compaction.py``, ``harness/context.py``).
    "session_compactor": "session_compactor.md",
    # The unit that reviews each spawn before it goes (every run's seat): a unit
    # definition's prompt, read alone (it cites nothing and holds no channel, so no conventions).
    "overseer": "overseer.md",
}

FORBIDDEN_RUNTIME_REFERENCES = ("CLAUDE.md", "DOCS.md", "AGENTS.md")

#: The roles that are team units: each one's system prompt is the shared conventions, then its own.
UNIT_ROLES: frozenset[PromptRole] = frozenset({"reviewer", "librarian_io", "analyst"})
#: The roles a unit definition may name as its prompt: the team units, and the overseer and the co-lead,
#: units whose own file is their whole prompt.
UNIT_PROMPT_ROLES: frozenset[PromptRole] = UNIT_ROLES | {"overseer", "analyst_colead"}

#: What every unit follows (receipts, evidence, how to write a number, the channel, the one exit).
CONVENTIONS_FILENAME = "conventions.md"

#: How a unit granted the coding pipeline (kind B) plans, briefs and drives it, read after the
#: role's own file (row K4).
CODING_PIPELINE_FILENAME = "coding_pipeline.md"


def prompts_dir(root: Path | None = None) -> Path:
    """Return the directory containing runtime prompt files."""

    if root is not None:
        return root
    return Path(__file__).resolve().parents[3] / "prompts"


#: Our own loop's runtime (``units.runtime.OWN_RUNTIME``): its units read no runtime note.
OWN_RUNTIME = "auto_research"


def runtime_filename(runtime: str) -> str:
    """The note of an agent runtime's own tool names a unit on it reads (``runtime_<package>.md``)."""
    return f"runtime_{runtime}.md"


#: A note line kept only for a unit holding the tool it names: ``- [<tool>] <text>`` (``<tool>``: our
#: name of a tool the runtime's own replaces, or ``any``: kept when any tool line is).
_TOOL_LINE = re.compile(r"^- \[([A-Za-z0-9_]+)\] (.*)$")


def render_note(text: str, tools: Iterable[str]) -> str:
    """A runtime note for a unit holding ``tools`` (``units.runtimes.note_tools``): each untagged line
    as it is; each ``- [<tool>] ...`` line, as ``- ...``, when the unit holds ``<tool>`` (identical
    lines once); a ``- [any] ...`` line when a tool line of its own paragraph was kept."""
    held = set(tools)
    out: list[str] = []
    for paragraph in text.split("\n\n"):
        lines = paragraph.splitlines()
        matches = [_TOOL_LINE.match(line) for line in lines]
        kept_any = any(m and m.group(1) != "any" and m.group(1) in held for m in matches)
        kept = [line if m is None else f"- {m.group(2)}" for line, m in zip(lines, matches)
                if m is None or m.group(1) in held or (m.group(1) == "any" and kept_any)]
        if kept:
            out.append("\n".join(_once(kept)))
    return "\n\n".join(out).strip()


#: The channel tools a unit may hold or not (``units.spawn.held_channel``: ``spawn`` by its grant,
#: ``rebrief`` with it or with children of its own, row 6a X; ``ask`` and ``message`` every unit holds,
#: user ruling 2026-11-30): a prompt describes one only inside a span ``<?<condition> <text>?>``
#: (:func:`render_channel`).
CHANNEL_TOOLS: frozenset[str] = frozenset({"spawn", "rebrief"})
#: Every term a span's condition may name: the channel tools a grant decides, and what else a definition
#: decides that one prompt describes for some units only (step 6a row S, one ``analyst.md``):
#: ``author_tools`` (the unit holds a coding pipeline) and ``retire`` (its tool sets include ``retire``,
#: module retire). Every team unit executes (user ruling 2026-12-04 1), so no span turns on its backend.
SPAN_TERMS: frozenset[str] = CHANNEL_TOOLS | {"author_tools", "retire"}
#: A span's condition (``|`` any of, ``&`` all of, ``!`` not held) and its text, after one space.
_SPAN = re.compile(r"<\?([a-z_!&|]+) (.*?)\?>", re.DOTALL)


def render_channel(text: str, held: Iterable[str] | None = None, *, extra: Iterable[str] = ()) -> str:
    """``text`` for a unit holding the channel tools ``held`` (``None``: every one of
    :data:`CHANNEL_TOOLS`) and the other span terms ``extra`` (:data:`SPAN_TERMS`): each span
    ``<?<condition> <text>?>`` replaced by its text when the condition holds, else by nothing, so a
    prompt describes only what the unit holds. A condition naming another term, or a span left
    unclosed, raises ``ValueError``."""
    holds = (CHANNEL_TOOLS if held is None else frozenset(held) & CHANNEL_TOOLS) | (frozenset(extra) & SPAN_TERMS)

    def keep(condition: str) -> bool:
        terms = [term for alternative in condition.split("|") for term in alternative.split("&")]
        unknown = sorted({term[1:] if term.startswith("!") else term for term in terms} - SPAN_TERMS)
        if unknown:
            raise ValueError(f"a prompt span names {', '.join(unknown)}, which is no span term "
                             f"({', '.join(sorted(SPAN_TERMS))})")
        return any(all((term[1:] not in holds) if term.startswith("!") else (term in holds)
                       for term in alternative.split("&")) for alternative in condition.split("|"))

    rendered = _SPAN.sub(lambda match: match.group(2) if keep(match.group(1)) else "", text)
    if "<?" in rendered or "?>" in rendered:
        raise ValueError("a prompt holds a channel span that does not close (<?<condition> <text>?>)")
    return rendered


def _once(lines: list[str]) -> list[str]:
    """``lines`` with a repeated list item dropped (two of our tools mapped to one of the runtime's)."""
    seen: set[str] = set()
    out = []
    for line in lines:
        if line.startswith("- ") and line in seen:
            continue
        seen.add(line)
        out.append(line)
    return out


def load_prompt(role: PromptRole, *, root: Path | None = None, runtime: str | None = None,
                tools: Iterable[str] = (), pipeline: bool = False, channel: Iterable[str] | None = None,
                retire: bool = False) -> str:
    """Load one runtime prompt and reject build-time governance references.

    A unit role's prompt is ``conventions.md`` followed by the role's own file: what every unit
    follows, then its job and the scope it owns in the graph. A unit on another agent runtime than
    our own (``runtime``, its member's package) reads that runtime's tool-name note between the two
    (``runtime_<package>.md``: the runtime's own tools for the tool names the prompts use), when the
    runtime has one, rendered for the tools the unit holds (``tools``, :func:`render_note`). A unit
    granted the coding pipeline (``pipeline``, its definition's ``grant.author_tools``) reads
    ``coding_pipeline.md`` after its role's file. Every file is rendered for the channel tools the unit
    holds (``channel``, ``units.spawn.channel_tools``; ``None``: all of them, :func:`render_channel`),
    with ``author_tools`` held when ``pipeline`` and ``retire`` held when ``retire`` (the unit's tool sets
    include ``retire``).
    """

    note = [runtime_filename(runtime)] if role in UNIT_ROLES and runtime not in (None, OWN_RUNTIME) else []
    # A runtime with no note (a test's scripted one) reads none; every registered SDK runtime has
    # one (``tests/test_unit_runtime_claude.py`` requires it).
    note = [name for name in note if (prompts_dir(root) / name).is_file()]
    names = (([CONVENTIONS_FILENAME] if role in UNIT_ROLES else []) + note + [PROMPT_FILENAMES[role]]
             + ([CODING_PIPELINE_FILENAME] if pipeline and role in UNIT_ROLES else []))
    parts = []
    for name in names:
        prompt_path = prompts_dir(root) / name
        try:
            extra = (["author_tools"] if pipeline else []) + (["retire"] if retire else [])
            content = render_channel(prompt_path.read_text(encoding="utf-8"), channel, extra=extra).strip()
        except ValueError as exc:
            raise ValueError(f"Runtime prompt {prompt_path}: {exc}") from None
        if name in note:
            content = render_note(content, tools)
        forbidden = [ref for ref in FORBIDDEN_RUNTIME_REFERENCES if ref in content]
        if forbidden:
            raise ValueError(f"Runtime prompt {prompt_path} references forbidden file(s): {', '.join(forbidden)}")
        parts.append(content)
    return "\n\n".join(parts)
