"""Phase-2 tool-authoring brief (``ToolSpec``) and its sub-models.

A ``ToolSpec`` is a **brief, not a frozen contract** (CLAUDE.md §9.3): the analyst lead
files it (``author_chain``) from a worker's ``tool_request`` brief when the toolkit lacks a
capability the analysis needs. It is deliberately small (~2–4K tokens) — it carries the science
context, the expected behaviour, a *real* validation dataset, a proposed disposition,
and *advisory* verification checks. The author (a Sonnet coding sub-agent the analyst
lead spawns) and the lead then refine it with full ``lib/`` sight; the **committed
tests, not this brief, are authoritative** (§9.4). Tolerances and the final check set
are lead-finalised, so they are optional here.
"""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import AfterValidator, Field, StringConstraints, model_serializer, model_validator

from auto_research.schemas.base import MessageModel


NonEmptyStr = Annotated[str, Field(min_length=1)]


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("it is blank")
    return value


#: A store record's part: kept exactly as written (a key may hold spaces), refused when blank.
RecordPart = Annotated[str, Field(min_length=1), AfterValidator(_not_blank)]
#: A name or text in a typed block's item: surrounding whitespace removed, refused when blank.
Word = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
#: A finite number (JSON has no NaN or Infinity).
Finite = Annotated[float, Field(allow_inf_nan=False)]


class TypedItem(MessageModel):
    """One line of a typed block (row RC1). A field the line does not write stays unset and is left
    out of every dump (the brief document, the coder's seed, the co-lead's view, a saved version);
    a field written ``null`` is kept as written (an argument's ``"default": null`` is a default of
    None, not "no default"). A blank text value of an optional field reads as not written."""

    @model_validator(mode="before")
    @classmethod
    def _blank_is_unwritten(cls, data: Any) -> Any:
        if isinstance(data, dict):
            required = {n for n, f in cls.model_fields.items() if f.is_required()}
            return {k: v for k, v in data.items()
                    if k in required or not (isinstance(v, str) and not v.strip())}
        return data

    @model_serializer(mode="wrap")
    def _written_fields(self, handler: Any) -> dict[str, Any]:
        dumped = handler(self)
        return {k: v for k, v in dumped.items() if v is not None or k in self.model_fields_set}

# Whether the author should extend an existing ``<domain>_utils`` package or scaffold a
# brand-new one. The proposer/lead decides this (not the weaker Sonnet coder, §6/§9.3).
Disposition = Literal["extend_existing", "new_package"]

# Why the brief is raised (CLAUDE.md §9.3 / L5):
# - ``new_capability`` — the toolkit lacks something the analysis needs.
# - ``fix_existing``   — an already-merged tool gave wrong/surprising output in use; the
#   analyst *reports* it (the lead later triages "wrongly-called" vs "genuinely buggy").
RequestKind = Literal["new_capability", "fix_existing"]


class ValidationDataset(MessageModel):
    """A record in a data store the tool's checks run against: one object version, named as a
    ``record`` argument names it (``{store, bucket, key, version_id}``; step 0b). The toolkit's catalog
    tool (data_catalog) lists a product's objects in this form. A record in one of the store's synthetic buckets marks
    every result computed on it synthetic (the store's ``synthetic_buckets``)."""

    store: RecordPart = Field(
        description="The store holding the object (a name the toolkit's catalog tool, data_catalog, lists).")
    bucket: RecordPart = Field(
        description="The object's bucket, as the toolkit's catalog tool (data_catalog) lists it.")
    key: RecordPart = Field(description="The object's key, as the toolkit's catalog tool (data_catalog) lists it.")
    version_id: RecordPart = Field(
        description="The object version the checks read, as the toolkit's catalog tool (data_catalog) lists it.")


class ProposedCheck(TypedItem):
    """One *advisory* verification check from §9.4's open menu.

    ``kind`` is a free-text hint (e.g. "known-input", "metamorphic", "differential",
    or a novel family), **not** a closed enum — novel tools may need check families
    nobody listed. The author/lead may revise or drop a check the worker proposed.

    Every field is a closed scalar (no open map) so the enclosing ``ToolSpec`` — which
    rides inside the lead's ``AuthoringDecision`` response schema — stays valid under any
    provider's strict structured output (OpenAI rejects every open map, §7).
    """

    kind: Word = Field(
        description=(
            'Free-text family hint, e.g. "known-input", "metamorphic", "differential", '
            '"injection-recovery" — or a family nobody has listed, when the tool needs one.'
        )
    )
    description: Word = Field(
        description="What the check asserts, concretely enough for the coder to write it."
    )
    tolerance: Finite | None = Field(
        default=None, description="Optional numeric tolerance for this check."
    )


#: The kinds a toolkit manifest argument declares (the toolkit contract, CLAUDE.md §7 "Argument
#: kinds"); the same tuple as ``provenance.inputs.ARG_KINDS``, pinned equal by a test (schemas
#: imports nothing from provenance).
ArgumentKind = Literal["data", "parameter", "path", "setting", "output", "record"]
#: A default value a brief can state for an argument: a JSON scalar, or a list of them (a list item
#: may be null, as the strict form of ``author_chain`` offers it).
JsonScalar = str | int | Finite | bool


#: The fewest entries a tool brief's ``arguments`` and ``returns`` each hold. Both are written on every
#: tool brief (user ruling 1: required, no default), and none is an explicit empty list (user ruling
#: 2026-11-24, F9a: a tool taking no argument).
MIN_SIGNATURE = 0


class ToolArgument(TypedItem):
    """One argument of the tool a brief asks for: its name and the kind its manifest entry declares,
    with its type, default and meaning when the brief states them (row RC1)."""

    name: Word = Field(description="The argument's name, as the tool's signature spells it.")
    kind: ArgumentKind = Field(
        description=(
            "The kind the tool's manifest declares for it: data (a result passed by reference), "
            "parameter (a value chosen with its reason), path, setting, output (the call's folder) "
            "or record (a store object)."
        )
    )
    type: str | None = Field(default=None, description="Its type, e.g. float, list[float], str.")
    default: JsonScalar | list[JsonScalar | None] | None = Field(
        default=None,
        description=(
            "Its default value as JSON, when it has one; leave it out when it has none ("
            '"default": null is a default of None).'
        ),
    )
    description: str | None = Field(default=None, description="What the argument means.")


#: What a returned value is, as the tool's manifest ``returns`` declares it (value boxes): computed
#: from the data, a copy of an argument (or computed from arguments alone), or fixed by the code.
BriefReturnRole = Literal["measured", "echo", "constant"]


class ToolReturn(TypedItem):
    """One key of the value the tool returns (row RC1), with its role when the brief states it
    (value boxes row 8; the coder declares it in the manifest's ``returns``)."""

    key: Word = Field(description="The key in the tool's returned value.")
    type: str | None = Field(default=None, description="Its type, e.g. float, list[float], str.")
    description: str | None = Field(default=None, description="What the value is, with its unit.")
    role: BriefReturnRole | None = Field(
        default=None,
        description=(
            "What the value is: measured (computed from the data), echo (a copy of an argument, or "
            "computed from the arguments alone) or constant (fixed by the tool's code)."
        ),
    )


class Dependency(TypedItem):
    """What a chain link builds on (row RC1): an earlier link of the same ``author_chain`` by its
    brief id, or a tool already committed, by name. Exactly one of the two."""

    link: Word | None = Field(default=None, description="An earlier link of this chain, by brief id (spec1, spec2, ...).")
    tool: Word | None = Field(default=None, description="A tool already committed, by name.")

    @model_validator(mode="after")
    def _one_target(self) -> "Dependency":
        if (self.link is None) == (self.tool is None):
            raise ValueError(
                'name exactly one target: {"link": "spec1"} for an earlier link of this chain, or '
                '{"tool": "<name>"} for a tool already committed'
            )
        return self


class AnalystToolRequest(MessageModel):
    """A worker → lead message raising a toolkit gap or defect (CLAUDE.md §9.3).

    This is an analyst **worker**'s ``tool_request`` brief, a report of its turn on its edge to
    the lead (CLAUDE.md §9.8) — only
    what the worker is qualified to state: the science context, the behaviour it expects, a
    *suggested* tool name, and the record that exposed the gap. The architectural calls —
    ``disposition`` (extend vs. new package), the target ``<domain>_utils`` package, and the
    verification ``proposed_checks`` — are **not** here: §9.3 makes them the lead's call, and
    the worker is not the domain expert. The analyst **lead** reads these requests in
    ``decide_authoring`` and finalises a single :class:`ToolSpec` (adding disposition,
    target_domain, and checks) for the coder.

    Keeping the worker's brief free of those fields also keeps its schema free of any open map
    (§7).
    """

    request_kind: RequestKind = Field(
        default="new_capability",
        description=(
            "'new_capability' when the toolkit cannot do this at all; 'fix_existing' when a tool "
            "you called misbehaved. The lead decides the cause; you report which of the two you "
            "are raising."
        ),
    )

    science_context: NonEmptyStr = Field(
        description="What is being measured; why the toolkit can't do it."
    )
    expected_behavior: NonEmptyStr = Field(
        description="Prose signature + I/O the tool should provide."
    )
    proposed_tool_name: NonEmptyStr = Field(
        description="A suggested tool/function name (the lead may rename)."
    )

    observed_issue: str | None = Field(
        default=None,
        description="For 'fix_existing': the wrong/surprising behaviour observed.",
    )

    validation_data: list[ValidationDataset] = Field(
        default_factory=list,
        description=(
            "Records in a store the tool's checks run against — the input that exposed the gap "
            "becomes the regression input. May be empty: the lead completes it from the catalog."
        ),
    )
    arguments: list[ToolArgument] = Field(
        min_length=MIN_SIGNATURE,
        description="The signature you expect, one entry per argument ([] when it takes none); the lead carries it over.",
    )
    returns: list[ToolReturn] = Field(
        min_length=MIN_SIGNATURE,
        description="The keys you expect the tool to return ([] when it returns none); the lead carries them over.",
    )

    notes: str | None = Field(
        default=None,
        description="Optional: suggested check ideas the lead may adopt or drop.",
    )


class ToolSpec(MessageModel):
    """One link of the authoring chain — **the opening prompt of a coding session**.

    Not a classification of how novel a gap is. This object is handed straight to
    ``drive_authoring``, which seeds a coder session with it: what is written here is what an
    engineer reads before touching the toolkit. Write it as instructions to that engineer.

    Every field below carries a ``description``, and that is load-bearing rather than tidy: a
    ``#`` comment never reaches the JSON Schema the model is given, so a field explained only in
    a comment is a field the model must fill blind. A run died on exactly that (2026-09-01).
    """

    id: NonEmptyStr = Field(
        default_factory=lambda: f"toolspec-{uuid4().hex[:12]}",
        description="Set automatically; leave it alone.",
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Set automatically; leave it alone.",
    )

    request_kind: RequestKind = Field(
        default="new_capability",
        description=(
            "'new_capability' when the toolkit cannot do this at all; 'fix_existing' when a tool "
            "that already exists misbehaves. Choose deliberately — this is not a default to "
            "accept: a capability that exists in lib/ but is not exposed as a tool is still "
            "'new_capability' with disposition 'extend_existing'."
        ),
    )

    science_context: NonEmptyStr = Field(
        description="What is being measured; why the toolkit can't do it."
    )
    expected_behavior: NonEmptyStr = Field(
        description=(
            "The brief itself, and the coder builds only what this says. Algorithm-level: the "
            "signature, the exact procedure, the edge cases, the tests to add. Write it as a "
            "general capability serving the whole class of question, not this run's instance."
        )
    )
    proposed_tool_name: NonEmptyStr = Field(
        description="The tool/function name to author (or fix)."
    )

    observed_issue: str | None = Field(
        default=None,
        description=(
            "For 'fix_existing': the wrong or surprising behaviour observed — the symptom only. "
            "The record that exposed it goes in validation_data, where it becomes the regression "
            "input."
        ),
    )

    target_domain: NonEmptyStr = Field(
        description=(
            "Which toolkit package the work lands in — an existing one when extending, or the "
            "name you propose for a new one, named like the existing packages. Yours to decide: "
            "read the relevant lib/ first."
        )
    )
    disposition: Disposition = Field(
        description=(
            "'extend_existing' when the capability already exists in lib/ and only needs "
            "surfacing as a skills/ tool, or when an existing package gains a function — prefer "
            "this. 'new_package' only when the capability is genuinely absent and no existing "
            "package is the right home. Your architectural call; the coder executes it."
        )
    )

    validation_data: list[ValidationDataset] = Field(
        min_length=1,
        description=(
            "At least one REAL input the tool's checks run against, as a record in a store (from "
            "the toolkit's catalog tool, data_catalog) — this is what makes the tool verifiable rather "
            "than merely tested. "
            "Real data reaches a test through a data set the CI pipeline provides (a test marked "
            "data(\"<name>\"))."
        ),
    )

    proposed_checks: list[ProposedCheck] = Field(
        default_factory=list,
        description=(
            "The must-have tests, which you own, so the grader has an author besides the "
            "implementer. At minimum a capability test that fails if the tool produced only "
            "well-shaped metadata without doing its job, and an independent differential against "
            "already-trusted code rather than the tool's own new helper."
        ),
    )

    arguments: list[ToolArgument] = Field(
        min_length=MIN_SIGNATURE,
        description=(
            "The tool's signature: one entry per argument ([] when it takes none), with the kind its "
            "manifest declares (data, parameter, path, setting, output, record)."
        ),
    )
    returns: list[ToolReturn] = Field(
        min_length=MIN_SIGNATURE,
        description="The keys the tool returns, one entry per key ([] when it returns none).",
    )
    depends_on: list[Dependency] = Field(
        default_factory=list,
        description=(
            "What this link builds on: an earlier link of this chain by brief id ({\"link\": "
            "\"spec1\"}; this link opens once that link has ended), or a tool already committed by "
            "name ({\"tool\": \"<name>\"}). A link naming no earlier link opens at once."
        ),
    )

    replication_tolerance: float | None = Field(
        default=None,
        description=(
            "Optional. Tolerance within which a human re-running the lib/ half must reproduce "
            "the tool's result at merge. Omit when no numeric tolerance applies."
        ),
    )

    notes: str | None = Field(
        default=None, description="Anything else the coder should know. Optional."
    )


class AuthoringDecision(MessageModel):
    """The authoring decision, **constructed by the harness from a filed form** (§9.3).

    No model fills this object any more. The lead files either ``author_chain`` (an ordered chain
    of :class:`ToolSpec`, at least one, enforced by the tool's own schema) or ``hold_authoring``
    (a reason), and the handler builds this from whichever arrived. Its consumer is the holder's
    chain (``units.pipeline``).

    That indirection is the fix for a real failure. While this WAS a structured-output schema the
    model filled, ``tool_specs`` was optional in the JSON Schema it received, the rule making it
    mandatory lived in the validator below where the model could not see it, and no field carried
    a description at all. A lead that concluded "the capability exists in lib/ but is unexposed"
    had no way to say so: ``should_author=false`` was described only as the verdict for a
    mis-called request. It answered ``true`` with no specs — schema-valid — and the validator
    killed the run (2026-09-01, $19.43). The validator is kept below as an assertion on the
    harness's own construction; from a filed form the state it rejects is unreachable.

    Formerly returned by ``AnalystLeadAgent.decide_authoring`` after the lead browsed the full
    ``lib/`` source (read-only) and reads the analysis prescription for the gap(s) a worker
    raised. The lead — not the weaker Sonnet coder — owns the architectural call, so each
    ``ToolSpec`` it returns carries the finalised ``disposition``/``target_domain`` (extend an
    existing package vs scaffold a new one) and any tightened checks. Code (``units.pipeline``),
    not the LLM, then opens each link's coding session (CLAUDE.md §9.9: code issues git, never
    the model).

    ``tool_specs`` is the **ordered dependency chain** (acquire → reduce → analyse → plot): the
    lead plans the whole chain the analysis needs up front, and the strategy authors the tools
    **sequentially, one session at a time** — each coder sees the prior tool's committed code in
    the worktree — then reruns the workers **once**, after the whole chain (A8). A worker
    surfaces only the first gap it hits; the lead expands to the full chain from the prescription.
    """

    should_author: bool = Field(
        description=(
            "Harness-set: True when the lead filed author_chain, False when it filed "
            "hold_authoring."
        )
    )
    tool_specs: list[ToolSpec] = Field(
        default_factory=list,
        description="The ordered chain the lead filed; empty when it held.",
    )
    rationale: str = Field(
        default="", description="The lead's stated reasoning, carried through from the form."
    )

    @model_validator(mode="after")
    def _require_specs_when_authoring(self) -> "AuthoringDecision":
        """Authoring implies at least one brief — a ``should_author`` decision with an empty
        chain is a contradiction the consumer cannot act on (partially closes [I3])."""
        if self.should_author and not self.tool_specs:
            raise ValueError("should_author is True but tool_specs is empty")
        return self
