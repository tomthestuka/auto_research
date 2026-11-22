"""A unit definition: the data that makes one MTA unit (CLAUDE.md §9.4; §9.11 q1, ruled 2026-11-18).

One data-only YAML file per definition, ``config/units/<name>.yaml``, validated by this model. Every
choice is a NAME: the prompt file, the report type, the validators, the tool sets, the toolkits, the
cap's configuration key. This module checks the shape only; what each name may be is the loader's
(``auto_research.units.definitions``), which resolves the names against the code's registries and the
configuration, so this module stays importable by every other one (it imports only pydantic).

A field exists only where two of today's four roles (reviewer, librarian, analyst worker, analyst
lead) hold different values, plus identity (CLAUDE.md §1). Every field is required except
``source`` (user ruling 2026-11-19: absent, the receipt source is the instance's name). Reach, spawn grants for child units and
environments per unit belong to Phase 3 steps 3 and 5; a definition naming one is refused
(``extra="forbid"``).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: A definition's name: a plain identifier, the same as its file's stem.
NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
#: A receipt source: the part of a handle before ``:`` (``schemas.artifacts.HANDLE_PATTERN``).
SOURCE_PATTERN = r"^[A-Za-z][A-Za-z0-9_\-]*$"


class UnitCaps(BaseModel):
    """The unit's caps that differ between roles, each named by its ``orchestration.yaml`` key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    react_loop: str = Field(
        description=(
            "The orchestration.yaml key holding this unit's tool budget: the model turns that call a "
            "tool costing budget, per turn."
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
    validators: tuple[str, ...] = Field(
        min_length=1,
        description="The validator functions turn_end runs on the unit's reports, in order, by name.",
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
    coding_pipeline: bool = Field(
        strict=True,
        description="Whether the unit may brief the coding pipeline to author a tool.",
    )
    caps: UnitCaps = Field(description="The unit's caps, each by its orchestration.yaml key.")

    @model_validator(mode="after")
    def _a_toolkit_runs_in_a_backend(self) -> "UnitDefinition":
        # CLAUDE.md §9.6: a unit that declares a toolkit needs an execution backend (its tools run there).
        if self.toolkits and not self.execution:
            raise ValueError("toolkits are declared, so execution must be true: a toolkit's tools run in the unit's backend")
        return self


__all__ = ["NAME_PATTERN", "SOURCE_PATTERN", "UnitCaps", "UnitDefinition"]
