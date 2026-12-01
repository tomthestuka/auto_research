"""A run's team as data: a tree of seats (Phase 3 step 6a, row T1; plan ``tmp_step6a.md`` §2, §4).

A :class:`Topology` names the run's starting seats, each a :class:`SeatSpec`: its instance name, the
definition it instantiates (``config/units/<definition>.yaml``), the seat it reports to (``parent``;
``None`` for the root), whether it holds the human edge (the root only), the first brief the human
wrote for it, and its field edits. The starting seats are the human's spawns, made before launch
(user ruling 1, 2026-11-30): the human grants every one of them, so a seat's ``parent`` says whom it
reports to and nothing about its rights; no grant is compared with its parent's (main's ruling, row T1).

This module checks what the data alone decides (each refusal names the seat and the field): a seat's
name follows the rule a spawned child's does (:func:`instance_name`; the spawn registry calls the same
function) and is no name the run reserves (:data:`RESERVED_NAMES`); names are unique; exactly one seat
is the root; every parent is a seat; the parents form no cycle; only the root holds the human edge. What
needs the templates and the run's configuration (a definition that exists, each seat's edits as a
launch seat edit is checked, the caps at most the run's, each grant within the run's caps and scope) is
``units.seats.topology_definitions``. It imports only pydantic and ``schemas``, like every schema, so
the agent map (step 6b) reads it without the runtime.

The serialized form is the model's dump (``model_dump(mode="json")`` as YAML or JSON, read back by
``model_validate``); its JSON Schema is ``Topology.model_json_schema()``. No builder: a topology is
written as the model's constructor call (:func:`default_topology`).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from auto_research.schemas.unit import NAME_PATTERN

#: Names no unit instance takes (row 6a N): the channel's addresses, the receipt sources the run
#: reserves, and the run folder's own folders (an instance's folder is ``runs/<run>/<name>``: the coding
#: worktrees, the seat files).
RESERVED_NAMES = frozenset({"human", "coder", "overseer", "input", "self", "authoring", "seats", "inputs"})
#: An instance's name at most (characters).
NAME_MAX = 40
#: The rule an instance's name follows, as a refusal states it.
NAME_RULE = f"letters, digits and underscores, starting with a letter, at most {NAME_MAX} characters"
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def instance_name(raw: Any) -> str | None:
    """``raw`` made an instance's name (row 6a N): stripped and lowercased, each run of characters
    outside ``a-z`` and ``0-9`` one ``_``, ``_`` trimmed from both ends; ``None`` when the result breaks
    :data:`NAME_RULE` (no leading letter, empty, longer than :data:`NAME_MAX`). A spawn names its child
    with it (``units.spawn.spawn_name``); a seat's name is one it leaves unchanged."""
    name = re.sub(r"[^a-z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return name if _NAME.fullmatch(name) and len(name) <= NAME_MAX else None


class SeatSpec(BaseModel):
    """One starting seat of a run: a unit instance the human spawns before launch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(
        description=(f"The seat's instance name, unique in the run and its receipt source unless its definition "
                     f"names one: {NAME_RULE}."),
    )
    definition: str = Field(
        pattern=NAME_PATTERN,
        description="The definition the seat instantiates (config/units/<definition>.yaml), by name.",
    )
    parent: str | None = Field(
        default=None,
        description="The seat this seat reports to, by name; null for the root (exactly one seat).",
    )
    human: bool = Field(
        default=False, strict=True,
        description="Whether the seat holds the human edge: its reports go to the human, the human's reply starts its next turn. The root only.",
    )
    brief: str | None = Field(
        default=None,
        description="The seat's first brief, written by the human before launch, as a parent briefs a child it spawns; null for none.",
    )
    edits: dict[str, Any] = Field(
        default_factory=dict,
        description="Field edits over the definition (field -> value), checked as a launch seat edit is.",
    )

    @field_validator("name")
    @classmethod
    def _a_name(cls, name: str) -> str:
        if instance_name(name) != name:
            suggestion = instance_name(name)
            hint = f" ({name!r} reads {suggestion!r})" if suggestion else ""
            raise ValueError(f"name {name!r}: give the seat a name of {NAME_RULE}{hint}")
        if name in RESERVED_NAMES:
            raise ValueError(f"name {name!r}: the run reserves it; give the seat a name other than "
                             f"{', '.join(sorted(RESERVED_NAMES))}")
        return name

    @model_validator(mode="after")
    def _human_on_the_root(self) -> "SeatSpec":
        if self.brief is not None and not self.brief.strip():
            raise ValueError(f"seat {self.name}: brief: write the seat's first brief, or null for none")
        if self.human and self.parent is not None:
            raise ValueError(f"seat {self.name}: human: the human edge belongs to the root (the seat with no "
                             f"parent); set human false here, or make {self.name} the root")
        return self


class TopologyCaps(BaseModel):
    """The run's caps under this topology, each at most the run's configured value (``orchestration.yaml``);
    null: the run's."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_agents: int | None = Field(
        default=None, ge=1, strict=True,
        description="Unit instances the run creates, starting seats included; null: the run's.",
    )
    max_depth: int | None = Field(
        default=None, ge=0, strict=True,
        description="Generations of spawned units below the starting seats (depth 0); null: the run's.",
    )
    max_briefs: int | None = Field(
        default=None, ge=1, strict=True,
        description="Briefs a parent hands one child: its spawn's and each rebrief; null: the run's.",
    )


class Topology(BaseModel):
    """A run's starting team: seats in one tree under a root holding the human edge, and the run's caps."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = Field(default=1, description="The version of this file's shape.")
    name: str = Field(pattern=NAME_PATTERN, description="The topology's name.")
    seats: tuple[SeatSpec, ...] = Field(description="The starting seats; exactly one is the root (no parent).")
    caps: TopologyCaps = Field(default_factory=TopologyCaps, description="The run's caps under this topology.")

    @model_validator(mode="after")
    def _one_tree(self) -> "Topology":
        names = [seat.name for seat in self.seats]
        twice = sorted({name for name in names if names.count(name) > 1})
        if twice:
            raise ValueError(f"seats: {', '.join(twice)} named more than once; give each seat its own name")
        roots = [seat.name for seat in self.seats if seat.parent is None]
        if len(roots) != 1:
            found = ", ".join(roots) if roots else "none"
            raise ValueError(f"seats: give exactly one seat no parent (the root; found {found})")
        parents = {seat.name: seat.parent for seat in self.seats}
        for seat in self.seats:
            if seat.parent is not None and seat.parent not in parents:
                raise ValueError(f"seat {seat.name}: parent: {seat.parent} is not a seat of this topology; name "
                                 f"one of {', '.join(names)}")
        for seat in self.seats:
            path, at = [seat.name], seat.parent
            while at is not None:
                if at in path:
                    loop = " -> ".join(path[path.index(at):] + [at])
                    raise ValueError(f"seat {seat.name}: parent: the seats {loop} report to each other; give "
                                     f"each a parent on the way to the root {roots[0]}")
                path.append(at)
                at = parents[at]
        return self


#: The default topology's coordinating analyst (step 6a row S): the brief the human writes for it before
#: the launch (it opens its first brief from the reviewer, main's ruling Q1), and its capabilities as seat
#: edits over the analyst template, which holds a working analyst's values (user ruling 2026-11-30). No
#: model: the configured topology (``config/topology.yaml``) names each seat's member (main's ruling S2-8).
COORDINATOR_BRIEF = (
    "You coordinate the analysis. Cut the work your parent briefs you on into tasks, spawn analysts to run "
    "them on the data, weigh their reports, re-brief them where the evidence is thin, and file the analysis "
    "that answers the brief."
)
COORDINATOR_EDITS: dict[str, Any] = {
    "summary": "Coordinates the analysts: cuts the work into tasks, weighs their reports, and briefs new tools.",
    "tool_sets": ["read_file", "list_dir", "web", "catalog"],
    "execution": False,
    "toolkits": [],
    "grant": {"spawn": ["analyst"], "author_tools": ["research_toolkit"]},
    "reach": {"read": ["run", "papers", "toolkits"], "write": [], "stores": {"db": "reader"},
              "network": True, "environments": []},
}


def default_topology() -> Topology:
    """The default starting team (step 6a row S): the reviewer (the root, the human edge), the librarian
    under it, and the coordinating analyst ``analyst_lead`` under it (:data:`COORDINATOR_BRIEF`,
    :data:`COORDINATOR_EDITS`), which spawns the working analysts. Config-free (no seat names a model:
    the launch gives each its definition's role's first member, ``graph.runtime.launch_topology``); the
    configured team is ``config/topology.yaml``, this shape with each seat's member named."""
    return Topology(name="default", seats=(
        SeatSpec(name="reviewer", definition="reviewer", human=True),
        SeatSpec(name="librarian_io", definition="librarian_io", parent="reviewer"),
        SeatSpec(name="analyst_lead", definition="analyst", parent="reviewer", brief=COORDINATOR_BRIEF,
                 edits=COORDINATOR_EDITS),
    ))


def reviewer_only() -> Topology:
    """One seat: the reviewer, the root holding the human edge."""
    return Topology(name="reviewer_only", seats=(SeatSpec(name="reviewer", definition="reviewer", human=True),))


__all__ = [
    "COORDINATOR_BRIEF",
    "COORDINATOR_EDITS",
    "NAME_MAX",
    "NAME_RULE",
    "RESERVED_NAMES",
    "SeatSpec",
    "Topology",
    "TopologyCaps",
    "default_topology",
    "instance_name",
    "reviewer_only",
]
