"""A unit definition: the data that makes one MTA unit (CLAUDE.md §9.4; §9.11 q1, ruled 2026-11-18).

One data-only YAML file per definition, ``config/units/<name>.yaml``, validated by this model. Every
choice is a NAME: the prompt file, the report type, the tool sets, the toolkits, the cap's
configuration key. A definition names no validation job: each report class's jobs are the
orchestration configuration's (``orchestration.yaml`` ``report_jobs``, row RC0), so no definition can
drop or change them. This module checks the shape only; what each name may be is the loader's
(``auto_research.units.definitions``), which resolves the names against the code's registries and the
configuration, so this module stays importable by every other one (it imports only pydantic).

A field exists only where two of today's four roles (reviewer, librarian, analyst worker, analyst
lead) hold different values, plus identity (CLAUDE.md §1). Every field is required except
``source`` (user ruling 2026-11-19: absent, the receipt source is the instance's name). ``reach``
(Phase 3 step 3) names the places a unit's processes may read and write and the store roles it holds;
step 5 (user rulings 2026-11-22) adds its network and environments to it, and the ``grant``: the
definitions the unit may spawn as child units (CLAUDE.md §9.7), with optional lower run-wide caps.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, field_serializer, field_validator, model_validator

#: A definition's name: a plain identifier, the same as its file's stem.
NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
#: A receipt source: the part of a handle before ``:`` (``schemas.artifacts.HANDLE_PATTERN``).
SOURCE_PATTERN = r"^[A-Za-z][A-Za-z0-9_\-]*$"
#: An environment's name as the catalogue lists it (``sandbox.env_build._NAME``, ``ar-`` prefix included).
ENVIRONMENT_PATTERN = r"^[a-z0-9][a-z0-9_\-]{0,50}$"


class UnitCaps(BaseModel):
    """The unit's caps that differ between roles, each named by its ``orchestration.yaml`` key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    react_loop: str = Field(
        description=(
            "The orchestration.yaml key holding this unit's tool budget: the model turns that call a "
            "tool costing budget, per turn."
        ),
    )


class ReachSpec(BaseModel):
    """Where a unit's processes may reach, by place NAME (``units.reach.PLACES``), resolved to folders per
    instance (``units.reach.resolve_reach``); and which store role it holds in which store. A unit also
    reads its own toolkits' checkouts and holds a private ``/tmp`` and home, without naming them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    read: tuple[str, ...] = Field(
        description="The places the unit reads (bound read-only): run, runs, papers, toolkits, software.",
    )
    write: tuple[str, ...] = Field(
        description="The places the unit writes (bound writable): own, its instance's folder, or none.",
    )
    stores: Annotated[
        tuple[tuple[str, Literal["reader", "producer"]], ...],
        # Written and shown as a mapping (store name -> role); held as pairs so the frozen definition
        # stays hashable.
        WithJsonSchema({"type": "object", "maxProperties": 1,
                        "additionalProperties": {"enum": ["reader", "producer"]}}),
    ] = Field(
        max_length=1,
        description=(
            "The store the unit holds keys to, by its stores: name, with the role it holds there "
            "(reader: pinned reads; producer: also writes); at most one store, or none."
        ),
    )

    network: bool = Field(
        strict=True,
        description=(
            "Whether the unit's processes reach the network: its REPL and shell are jailed without it "
            "when false. Its agent runtime keeps its model API."
        ),
    )
    environments: tuple[Annotated[str, Field(pattern=ENVIRONMENT_PATTERN)], ...] | Literal["all"] = Field(
        description=(
            "The software environments the unit may list, choose for its shell and run tools in, by "
            "name as list_env shows them, besides its own default one; all: every environment its "
            "toolkit's catalogue lists, as built during the run. An empty list: its default one only "
            "(a unit without execution holds none)."
        ),
    )

    @field_validator("environments")
    @classmethod
    def _all_stands_alone(cls, value: object) -> object:
        if isinstance(value, tuple) and "all" in value:
            raise ValueError("write environments: all (no list) for every environment, or a list of names")
        return value

    @field_validator("stores", mode="before")
    @classmethod
    def _pairs(cls, value: object) -> object:
        return tuple(value.items()) if isinstance(value, Mapping) else value

    @field_serializer("stores")
    def _as_mapping(self, value: tuple[tuple[str, str], ...]) -> dict[str, str]:
        return dict(value)


class Grant(BaseModel):
    """What a unit may spawn (CLAUDE.md §9.7): the definitions it may instantiate as child units, and
    run-wide caps lower than the run's for the spawns it and its descendants make. A unit spawns only
    a definition its grant names (no general-purpose child)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    children: tuple[Annotated[str, Field(pattern=NAME_PATTERN)], ...] = Field(
        min_length=1,
        description="The definitions (config/units/<name>.yaml stems) the unit may spawn, by name.",
    )
    max_agents: int | None = Field(
        default=None, ge=1, strict=True,
        description=(
            "A lower cap on the run's unit count for the spawns this unit and its descendants make "
            "(every instance of the run counted, starting units included); null: the run's."
        ),
    )
    max_depth: int | None = Field(
        default=None, ge=1, strict=True,
        description=(
            "A lower cap on the generation (starting units are 0) a spawn by this unit or its "
            "descendants may create; null: the run's."
        ),
    )


class UnitDefinition(BaseModel):
    """One unit definition (``config/units/<name>.yaml``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(
        pattern=NAME_PATTERN,
        description="The definition's name; the same as its file's stem.",
    )
    source: str | None = Field(
        default=None,
        pattern=SOURCE_PATTERN,
        description=(
            "The prefix of the receipt handles the unit mints (`<source>:<letter><n>`); "
            "absent, it is the instance's name (e.g. analyst_worker_0)."
        ),
    )
    model: str = Field(description="The models.yaml role whose members back this unit.")
    prompt: str = Field(
        description="The unit's prompt file in prompts/; the shared conventions.md is loaded before it.",
    )
    report: str = Field(
        description="The report the unit files through turn_end: its type and the fields it may write.",
    )
    tool_sets: tuple[str, ...] = Field(
        description="The harness tool sets the unit declares, by name (report and channel tools come with every unit).",
    )
    execution: bool = Field(
        strict=True,
        description="Whether the unit has an execution backend: a persistent REPL and a shell, jailed.",
    )
    toolkits: tuple[str, ...] = Field(
        description="The toolkits (orchestration.yaml `toolkits:` names) whose tools the unit runs.",
    )
    coding_pipeline: str | None = Field(
        pattern=NAME_PATTERN,
        description=(
            "The toolkit (orchestration.yaml `toolkits:` name) the unit may brief the coding pipeline "
            "to author a tool into, or null."
        ),
    )
    grant: Grant | None = Field(
        description="The definitions the unit may spawn as child units, with optional lower caps; null: it spawns none.",
    )
    caps: UnitCaps = Field(description="The unit's caps, each by its orchestration.yaml key.")
    reach: ReachSpec = Field(description="The places the unit reads and writes and the store role it holds.")

    @model_validator(mode="after")
    def _a_toolkit_runs_in_a_backend(self) -> "UnitDefinition":
        # CLAUDE.md §9.6: a unit that declares a toolkit needs an execution backend (its tools run there).
        if self.toolkits and not self.execution:
            raise ValueError("toolkits are declared, so execution must be true: a toolkit's tools run in the unit's backend")
        if self.reach.environments and not self.execution:
            raise ValueError("reach.environments are named, so execution must be true: an environment runs the "
                             "unit's REPL and shell; write [] for a unit without execution")
        return self


__all__ = ["ENVIRONMENT_PATTERN", "Grant", "NAME_PATTERN", "SOURCE_PATTERN", "ReachSpec", "UnitCaps", "UnitDefinition"]
