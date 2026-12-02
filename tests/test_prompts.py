from pathlib import Path

import pytest

from auto_research.agents import FORBIDDEN_RUNTIME_REFERENCES, PROMPT_FILENAMES, load_prompt


#: The prompts as their units read them (step 6a row S): every prompt file, the ``analyst`` file as a working
#: analyst reads it (its template: execution, no pipeline), and ``coordinator``, the ``analyst`` file as the
#: default topology's coordinating seat reads it (its seat edits: the pipeline, no execution).
READERS = (*PROMPT_FILENAMES, "coordinator")


def _as_loaded(role: str) -> str:
    """A role's prompt as its unit reads it: a unit reads the spans its definition holds (execution) and,
    granted the coding pipeline, ``coding_pipeline.md`` after its own file (row K4); ``coordinator`` is the
    default topology's coordinating analyst; every other prompt as it loads."""
    from auto_research.agents.prompts import UNIT_ROLES
    from auto_research.units.definitions import definition_of
    from tests.seats import coordinator_definition

    if role not in UNIT_ROLES and role != "coordinator":
        return load_prompt(role)  # type: ignore[arg-type]
    definition = coordinator_definition() if role == "coordinator" else definition_of(role)
    return load_prompt(definition.prompt.removesuffix(".md"), pipeline=definition.author_toolkit is not None,
                       execution=definition.execution)  # type: ignore[arg-type]


def test_a_granted_unit_reads_the_coding_pipeline_guidance_after_its_own_file(tmp_path: Path) -> None:
    """Row K4: ``coding_pipeline.md`` follows the role's file for a unit granted the pipeline, and
    only for a unit role; the lead's own file no longer carries it, the lead's whole prompt does."""
    from auto_research.agents.prompts import UNIT_ROLES

    (tmp_path / "conventions.md").write_text("Team conventions.", encoding="utf-8")
    (tmp_path / "coding_pipeline.md").write_text("Pipeline guidance.", encoding="utf-8")
    for role in PROMPT_FILENAMES:
        (tmp_path / PROMPT_FILENAMES[role]).write_text(f"The {role} job.", encoding="utf-8")
    for role in PROMPT_FILENAMES:
        expected = (f"Team conventions.\n\nThe {role} job.\n\nPipeline guidance." if role in UNIT_ROLES
                    else f"The {role} job.")
        assert load_prompt(role, root=tmp_path, pipeline=True) == expected  # type: ignore[arg-type]
    assert "**`author_chain` is a brief, not a decision.**" not in load_prompt("analyst")
    assert "## Planning the chain" not in load_prompt("analyst")
    lead = _as_loaded("coordinator")
    assert lead.endswith(load_prompt("analyst", pipeline=True)[len(load_prompt("analyst")):])
    assert "**`author_chain` is a brief, not a decision.**" in lead and "## Driving the coder" in lead


def test_the_coordinator_reads_the_pipeline_guidance_and_a_working_analyst_its_execution_spans() -> None:
    """The unit's own prompt (``Unit._default_prompt``) follows its definition: the grant's pipeline, the
    execution spans of ``analyst.md`` (step 6a row S)."""
    from tests.seats import no_call_lead
    from tests.doubles import NoCallModel

    from auto_research.agents.roles import AnalystAgent

    assert no_call_lead().prompt == load_prompt("analyst", pipeline=True) == _as_loaded("coordinator")
    assert AnalystAgent(model=NoCallModel()).prompt == load_prompt("analyst", execution=True) == _as_loaded("analyst")
    assert load_prompt("analyst", execution=True) != load_prompt("analyst")


@pytest.mark.parametrize("role", READERS)
def test_runtime_prompt_loads(role: str) -> None:
    content = _as_loaded(role)  # type: ignore[arg-type]

    assert content
    # Every runtime prompt must state, up front, what the role is responsible for. Two accepted
    # forms since F8 (2026-09-09) sectioned the longest prompts: the legacy bare
    # `Responsibilities:` label, or a Markdown heading serving the same purpose. Asserting the
    # bare literal alone made a *structural improvement* fail — `analyst_worker.md` and
    # `analyst_lead.md` were 10k and 20k characters with zero headings and single lines of 1,319
    # and 2,144 characters, which is how a rule ended up buried mid-paragraph and unread.
    assert "Responsibilities:" in content or "\n## " in content, (
        f"{role}: state the role's responsibilities as a labelled block or a `## ` section"
    )


@pytest.mark.parametrize("role", PROMPT_FILENAMES)
def test_a_long_runtime_prompt_is_sectioned_and_line_bounded(role: str) -> None:
    """A prompt long enough to need navigation must have it (F8).

    Not cosmetic. `analyst_lead.md` carried "One link is one capability, one commit" as the third
    sentence of its single longest line — 2,144 characters, sharing that paragraph with the
    chain-planning procedure and the disposition decision — and two live runs violated the rule.
    Modern attention does not rescue a wall of text; sectioning is what makes a rule findable.
    """
    content = _as_loaded(role)  # type: ignore[arg-type]

    # The LINE BOUND is the load-bearing half, and it is the one the evidence supports: the
    # measured failure was a rule buried mid-paragraph in a 2,144-character line, not a prompt
    # that was merely large. A model reads the whole thing linearly; what defeats it is a wall of
    # text, so this applies to every prompt regardless of size.
    longest = max((len(line) for line in content.splitlines()), default=0)
    assert longest <= 600, f"{role}: longest line is {longest} chars — break it up"

    # Sections are for navigation, so they are required only where there is enough to navigate.
    # The threshold is deliberately high: `analyst_colead.md` is 7.7k of well-wrapped short lines
    # and reads fine unsectioned, and inventing a lower bound to catch it would be a style rule
    # with no incident behind it.
    if len(content) >= 12000:
        assert content.count("\n## ") >= 4, f"{role}: {len(content)} chars needs sections"


@pytest.mark.parametrize("role", PROMPT_FILENAMES)
def test_runtime_prompt_has_no_governance_references(role: str) -> None:
    content = _as_loaded(role)  # type: ignore[arg-type]

    for forbidden in FORBIDDEN_RUNTIME_REFERENCES:
        assert forbidden not in content


def test_loader_rejects_governance_references(tmp_path: Path) -> None:
    (tmp_path / "conventions.md").write_text("Team conventions.", encoding="utf-8")
    (tmp_path / "reviewer.md").write_text("Do not load DOCS.md", encoding="utf-8")

    with pytest.raises(ValueError, match="forbidden file"):
        load_prompt("reviewer", root=tmp_path)
    (tmp_path / "reviewer.md").write_text("The reviewer's job.", encoding="utf-8")
    (tmp_path / "conventions.md").write_text("See AGENTS.md", encoding="utf-8")
    with pytest.raises(ValueError, match="conventions.md references forbidden"):
        load_prompt("reviewer", root=tmp_path)


def test_a_unit_prompt_is_the_conventions_then_its_role_and_a_non_unit_prompt_is_its_own(
    tmp_path: Path,
) -> None:
    from auto_research.agents.prompts import UNIT_ROLES

    (tmp_path / "conventions.md").write_text("Team conventions.", encoding="utf-8")
    for role in PROMPT_FILENAMES:
        (tmp_path / PROMPT_FILENAMES[role]).write_text(f"The {role} job.", encoding="utf-8")
    assert UNIT_ROLES == {"reviewer", "librarian_io", "analyst"}
    for role in PROMPT_FILENAMES:
        expected = (f"Team conventions.\n\nThe {role} job." if role in UNIT_ROLES else f"The {role} job.")
        assert load_prompt(role, root=tmp_path) == expected  # type: ignore[arg-type]


# --------------------------------------------------------- HITL tools are offered conditionally

# The address that exists only when a human is attending: `human` is among `message`'s addresses
# solely when the run has a human handler (E12, `hitl.router.SeatRouter.directory`). A prompt that
# names it unconditionally instructs an unattended role to text nobody — which is what both
# published benchmark batches ran with, when the address was a tool (`ask_human`).
_CONDITIONAL_TOOLS = ('`to: "human"`', "`message` to `human`", "`human` is among")

# The phrasings that make the instruction conditional. Positive-action form throughout (CLAUDE.md
# §3), so this is "when it is offered, do X; otherwise do Y" rather than a prohibition.
_CONDITIONAL_MARKERS = ("is among", "is not among", "unattended", "when it is absent",
                        "is reachable", "no human reachable")


@pytest.mark.parametrize("role", READERS)
def test_a_prompt_naming_a_human_only_tool_says_it_may_be_absent(role: str) -> None:
    content = _as_loaded(role)  # type: ignore[arg-type]
    if not any(tool in content for tool in _CONDITIONAL_TOOLS):
        pytest.skip(f"{role} names no human-only tool")
    assert any(marker in content for marker in _CONDITIONAL_MARKERS), (
        f"{role}.md names {[t for t in _CONDITIONAL_TOOLS if t in content]} but never says the "
        "tool may be absent, so an unattended run is told to use a tool it was not given"
    )


def test_every_role_that_can_ask_a_human_is_covered_by_the_check() -> None:
    """Guards the guard: if a new prompt starts naming a human-only tool, the check above must
    actually reach it rather than silently skipping."""
    named = {
        role for role in READERS
        if any(tool in _as_loaded(role) for tool in _CONDITIONAL_TOOLS)  # type: ignore[arg-type]
    }
    assert named == {"analyst", "coordinator", "reviewer", "coder"}, (
        f"the set of prompts naming a human-only tool changed: {sorted(named)}"
    )


def test_model_facing_text_names_no_vendor_or_model_family():
    """No prompt or tool description tells one seat what model fills another.

    Two static strings did: `drive_coder` said the coder is "a Sonnet Claude-Code session" (false
    for a campaign whose coder is another vendor) and the review tools said "the independent GPT
    co-lead". Constant across arms, so not arm-distinguishing — but a lead is told to write
    plan-mode-grade briefs *because* the coder is weak, and one believing it drives a stronger
    model may under-specify. Scoped to what a model reads (tool definitions, runtime prompts),
    not module source, whose build-time docstrings discuss vendor behaviour legitimately.
    """
    import json
    from pathlib import Path

    from auto_research.agents import react

    banned = ("sonnet", "opus", "haiku", "gpt-", "gpt co-lead", "deepseek", "qwen", "glm",
              "claude-code", "claude code session")
    surfaces: dict[str, str] = {}
    for name in dir(react):
        if not name.endswith("_tool_def"):
            continue
        try:
            surfaces[name] = json.dumps(getattr(react, name)())
        except TypeError:
            continue  # a builder that needs arguments is exercised by its own test
    assert surfaces, "no tool definitions were collected — the scan would be vacuous"
    for path in Path("prompts").glob("*.md"):
        if path.name != "DOCS.md":  # build-time documentation; §4 keeps it out of runtime context
            surfaces[path.name] = path.read_text(encoding="utf-8")
    for where, text in surfaces.items():
        low = text.lower()
        for token in banned:
            assert token not in low, f"{where} names a model family: {token!r}"


#: The output rules before the three classes (B2, 2026-11-04): a file the tool printed or named was
#: receipted, and figures were re-homed into a shared folder. No prompt teaches them any more.
_REMOVED_OUTPUT_RULES = ("absolute** path in `stdout`", "absolute path in stdout", "absolute path in `stdout`",
                         "figures directory", "figures dir", "re-home", "auto-generate a timestamped path",
                         # synthetic data: a marked ObsID the tests build in their fixture obs-db (ruling)
                         "stored under the mission path", "by its marked ObsID", "referenced by a marked `synth",
                         "folder whose name marks it", "synth_flat_spectrum",
                         "generated beforehand in worker scratch")


@pytest.mark.parametrize("role", PROMPT_FILENAMES)
def test_no_prompt_teaches_the_removed_output_rules(role: str) -> None:
    content = " ".join(_as_loaded(role).lower().split())  # type: ignore[arg-type]  # a rule may wrap
    for rule in _REMOVED_OUTPUT_RULES:
        assert rule.lower() not in content, f"{role}: still teaches {rule!r}"


def test_the_coder_is_taught_the_three_output_classes() -> None:
    """What the runtime mints and the gate checks (B1-B3; the store, step 0b S3/S7/S8) is what the
    coder reads (B4, S10): the argument kinds and manifest keys the input validator enforces, the
    store-product class, and the CI pipeline's store variables."""
    from auto_research.provenance.capture import _MAX_PRODUCTS, PRODUCT_KEYS
    from auto_research.provenance.inputs import (ALGORITHM_VERSION_KEY, ARG_KINDS, OUTPUT_SHAPE_KEY,
                                                 OUTPUT_SHAPES, READS_KEY, RECORD_KEYS, WRITES_KEY)
    from auto_research.store import ci
    from auto_research.store.reconcile import RECIPE_FILE

    coder = " ".join(_as_loaded("coder").split())  # a phrase may wrap across lines
    for taught in (*(f'`"{kind}"`' for kind in ARG_KINDS), f'`"{OUTPUT_SHAPE_KEY}"`',
                   *(f'`"{shape}"`' for shape in OUTPUT_SHAPES),
                   '`"default"`', '"products": [{', *(f'"{key}": "<' for key in PRODUCT_KEYS),
                   f"at most {_MAX_PRODUCTS} products", "depends on a `parameter`-kind argument",
                   "outside the standard settings the data's providers recommend", "recommended settings only",
                   "{" + ", ".join(f'"{key}"' for key in RECORD_KEYS) + "}",
                   f'`"{WRITES_KEY}"`', f'`"{READS_KEY}"`', f'`"{ALGORITHM_VERSION_KEY}"`',
                   "**A store product**", "store helper", "`produce`", f"`{RECIPE_FILE}`",
                   "Only a manifest tool writes the store", "A toolkit tool calls library code only",
                   "`store` fixture", "`seed` fixture", f"`{ci.ENV_STORE}`", f"`{ci.ENV_SEED}`",
                   f"`{ci.ENV_VALIDATION}`", "seeded as a product", "flags every result computed on it synthetic",
                   "in exactly one class", "tempfile.mkdtemp()", "(`unclassified`)",
                   'tmp_path / "out"', "**Scratch**",
                   f'"kind": "output", "{OUTPUT_SHAPE_KEY}":'):
        assert taught in coder, f"coder.md no longer teaches {taught!r}"


@pytest.mark.parametrize("role", ["analyst", "coordinator", "analyst_colead"])
def test_the_roles_around_the_coder_read_the_same_classes(role: str) -> None:
    content = " ".join(_as_loaded(role).split())  # type: ignore[arg-type]
    if role != "analyst":  # the Q1 rule, as the lead briefs and the co-lead reviews it
        assert "depends on a `parameter`-kind argument" in content and "recommended settings only" in content, role
        # A store product (step 0b) and synthetic data as a product the tests store in the CI
        # pipeline's throwaway store, flagged synthetic (S7: seeded synthetic products are stamped).
        assert "**store product**" in content and "synthetic product" in content, role
        assert "`writes`" in content, role
        # synthetic input for a tool without store arguments is a file the tests write (coder.md agrees)
        assert ("another tool's tests write it" in content), role
    else:  # a store product comes back as a record, passed to the next tool's record argument
        assert "comes back as its record" in content and "record argument" in content, role
    assert "own folder" in content or role == "analyst_colead", f"{role}: says nothing of the call's own folder"
    assert "output argument" in content or "`output` argument" in content, role


def test_the_colead_rejects_an_artifact_stored_as_a_store_product() -> None:
    """The store holds generic data; the catalog's current product is every later analysis's
    default, so a run's choice stored there is a reject (step 0b, the Q1 rule carried over)."""
    colead = " ".join(_as_loaded("analyst_colead").split())
    assert "stores a science artifact as a store product" in colead and "reject it" in colead
    assert "calls no other manifest tool" in colead and "`algorithm_version`" in colead


def test_every_unit_reads_the_data_store_conventions() -> None:
    """``conventions.md`` (loaded before every unit role) states how the store is used (step 0b S10):
    records with their keys, pinned reads, recipe-named create-once products, refusals, a peer's claim,
    the runtime-kept current product, and scratch in the call's folder."""
    from auto_research.agents.prompts import UNIT_ROLES
    from auto_research.provenance.inputs import RECORD_KEYS

    record = "`{" + ", ".join(f'"{key}"' for key in RECORD_KEYS) + "}`"
    for role in UNIT_ROLES:
        content = " ".join(_as_loaded(role).split())  # type: ignore[arg-type]
        assert "## Working with the data store" in _as_loaded(role), role  # type: ignore[arg-type]
        for taught in (record, "Every read is pinned to one version", "name built from its recipe",
                       "A repeated recipe returns the stored product", "new product beside the old one",
                       "When the store refuses a write, read the refusal", "a peer is making the same product",
                       "**current**", "The runtime moves it at the start of a run", "stays exactly the version you cited",
                       "names the whole product", "carries the flag on its receipt",
                       "scratch files in a temporary folder of its own"):
            assert taught in content, f"{role}: the store conventions no longer teach {taught!r}"


def test_the_prompts_name_catalog_query_only_where_production_declares_it(tmp_path) -> None:
    """The lead's catalog read is the runtime tool ``catalog_query`` (step 0b S9): its prompt names
    the tool production declares to it (``units.wiring.readonly_tools_for``), and the reviewer's
    prompt, whose loop has no catalog, names none."""
    from auto_research.agents.react import CATALOG_QUERY_TOOL
    from auto_research.units.definitions import definition_of
    from auto_research.units.wiring import readonly_tools_for

    from tests.seats import coordinator_definition

    def declared(role: str) -> set[str]:
        definition = coordinator_definition() if role == "coordinator" else definition_of(role)
        provider = readonly_tools_for(definition, roots=[tmp_path], catalog={"db": object()})
        return {tool["name"] for tool in provider.tool_definitions()}

    assert CATALOG_QUERY_TOOL in declared("coordinator")
    assert f"`{CATALOG_QUERY_TOOL}`" in _as_loaded("coordinator")
    assert CATALOG_QUERY_TOOL not in declared("reviewer")
    assert CATALOG_QUERY_TOOL not in _as_loaded("reviewer")


#: The obs-db store that step 0b retired (S3, S5, S8, S9): its catalog file and writer, the
#: auto-filled location arguments and the synthetic folder names, plus the toolkit's catalog tool's
#: name (a toolkit name, which a prompt leaves to the toolkit's README).
_RETIRED_STORE = (r"data_catalog", r"obs[-_ ]?db", r"catalog\.json", r"synth\d", r"synth<", r"<mission>_path",
                  r"observation database", r"auto-?fill", r"LOCKED, NOT USABLE")


@pytest.mark.parametrize("role", PROMPT_FILENAMES)
def test_no_prompt_teaches_the_retired_store(role: str) -> None:
    import re

    content = " ".join(_as_loaded(role).split())  # type: ignore[arg-type]
    for pattern in _RETIRED_STORE:
        assert not re.search(pattern, content, re.IGNORECASE), f"{role}: still teaches {pattern!r}"


# ------------------------------------------------- the toolkit's domain reaches roles from its READMEs

#: Data sources, missions and domain software the prompts used to enumerate (W6, Phase 3 step 0a):
#: domain text comes from the toolkit's own `README.md` files, which every role reads like any file.
_DOMAIN_NAMES = ("HEASARC", "MAST", "Chandra", "IXPE", "NICER", "NuSTAR", "Swift", "XMM", "HXMT",
                 "TESS", "XSPEC", "HEASoft", "PyXspec", "FITS", "CALDB", "ObsID", "ObsIDs", "mission",
                 "missions")
#: Tool and support-package names the prompts used as examples (the template's plotters, the
#: acquisition module, the store helper and the retired catalog writer, step 0b).
_TOOL_NAMES = ("plot_fit", "plot_iqu", "heasarc_help", "storelib", "obsdb_catalog", "data_catalog")


@pytest.mark.parametrize("role", PROMPT_FILENAMES)
def test_a_prompt_names_no_toolkit_package_and_no_data_source(role: str) -> None:
    """A prompt is the role's job; the toolkit's name, its packages and its domain are the toolkit's
    to state (the coder's context names the checkout and the template package; the store helper is
    "the toolkit's store helper", which the toolkit's root README names)."""
    import re

    from auto_research.toolkit_contract import toolkit

    contract = toolkit()
    names = {contract.name, contract.template_package, *_TOOL_NAMES}
    if contract.root.is_dir():
        names.update(contract.packages())
    else:  # a host without the configured toolkit: the fixture toolkit's names stand in
        from tests.fixtures import toolkit as fixture

        names.update({fixture.TOOLKIT_NAME, fixture.PKG_NAME, fixture.OTHER_PKG})
    content = _as_loaded(role)  # type: ignore[arg-type]
    for name in sorted(names):
        assert not re.search(rf"\b{re.escape(name)}\b", content), f"{role} names the toolkit's {name!r}"
    for word in _DOMAIN_NAMES:
        assert not re.search(rf"\b{re.escape(word)}\b", content), f"{role} names the data source {word!r}"
    assert "polariz" not in content.lower(), f"{role} carries the live scenario's polarization example"


@pytest.mark.parametrize("role", ["reviewer", "analyst", "coordinator", "coder"])
def test_the_roles_that_plan_or_build_data_work_are_pointed_to_the_toolkit_readmes(role: str) -> None:
    content = " ".join(_as_loaded(role).split())  # type: ignore[arg-type]
    assert "toolkit's `README.md` files" in content, role


#: The one prohibition model-facing text keeps (CLAUDE.md §3): the no-fabrication ban and its banned
#: vocabulary, each line as it stands. Any other "do not / never / avoid / must not" is a positive
#: action to write instead.
_NO_FABRICATION_BAN = ("never fabricate", "never write data-fabricating code",
                       "do not leave placeholder/marketing language", "never invent a result",
                       "never invent an entry for data", "never approve fabrication")
_PROHIBITION = r"\b(do not|don't|never|avoid|must not)\b"
#: The gate's retired names, in every text a model reads: it is the CI pipeline with named jobs.
_RETIRED = ("Layer A", "Layer B", "Layer-A", "Layer-B", "deterministic gate", "the gate", "mechanical gate")


def model_text_problems(text: str) -> list[str]:
    """What a model-facing text says that W6 retired: a prohibition outside the no-fabrication ban,
    a retired name of the CI pipeline, or a reference into build-time governance (``§``)."""
    import re

    flat = " ".join(text.split())
    problems = [f"prohibition: {flat[m.start():][:100]!r}" for m in re.finditer(_PROHIBITION, flat, re.IGNORECASE)
                if not flat[m.start():].lower().startswith(_NO_FABRICATION_BAN)]
    problems += [f"retired term {term!r}" for term in _RETIRED if term.lower() in flat.lower()]
    problems += ["a § reference"] if "§" in flat else []
    return problems


@pytest.mark.parametrize("role", READERS)
def test_a_prompt_states_positive_actions_and_names_the_ci_pipeline(role: str) -> None:
    assert model_text_problems(_as_loaded(role)) == [], role  # type: ignore[arg-type]


def test_the_tool_definitions_the_roles_get_state_positive_actions_and_the_ci_pipeline(tmp_path) -> None:
    """The model-facing strings in code, collected through the module API: every no-argument tool
    definition builder, and the read-only tool loops the reviewer and the lead (with authoring on) are
    given, and the lead's authoring instruction."""
    import json

    from auto_research.agents import react
    from auto_research.agents.react import ReadOnlyToolProvider
    from tests.seats import holder_source

    surfaces: dict[str, str] = {}
    for name in dir(react):
        if name.endswith("_tool_def"):
            try:
                surfaces[name] = json.dumps(getattr(react, name)(), ensure_ascii=False)
            except TypeError:
                continue
    for label, provider in (("reviewer", ReadOnlyToolProvider(roots=[tmp_path])),
                            ("lead", holder_source([tmp_path])[0])):
        surfaces[label] = json.dumps(provider.tool_definitions(), ensure_ascii=False)
    # Every brief's layout and purpose, as the report tools' target argument carries them (§9.8).
    surfaces["briefs"] = json.dumps(react.edit_report_tool_def(briefs=tuple(react.BRIEF_TYPES), specs=True),
                                    ensure_ascii=False)
    assert len(surfaces) > 10
    problems = {where: found for where, text in surfaces.items() if (found := model_text_problems(text))}
    assert problems == {}, problems


def test_the_coder_is_taught_the_ci_pipeline_and_the_test_classes() -> None:
    """What the CI pipeline runs (``sandbox.gate.JOBS``) and the toolkit's test classes (the data
    class's variable from the contract) are what the coder reads (W6; D18/D26)."""
    from auto_research.sandbox.gate import JOBS
    from auto_research.toolkit_contract import data_variable

    coder = " ".join(_as_loaded("coder").split())
    for job in JOBS:
        assert f"`{job}`" in coder, f"coder.md does not name the CI job {job!r}"
    for taught in ("CI pipeline", "`slow`", "`live`", '`data("<name>")`', data_variable("<name>"),
                   "fails the `tests` job", "lists your change's live tests for the co-lead",
                   "template package your context names"):
        assert taught in coder, f"coder.md no longer teaches {taught!r}"
    for retired in ("Layer-B", "Layer B", "layer_b", "the gate"):
        assert retired not in coder, f"coder.md still says {retired!r}"


def test_the_coder_is_taught_to_declare_the_roles_of_what_a_tool_returns() -> None:
    """Value boxes row 8: every role ``provenance.inputs`` accepts, both text outputs and a listing's
    declaration are what the coder reads, beside the check the minting job runs on them."""
    from auto_research.provenance.inputs import ECHO, TEXT_OUTPUTS, TEXT_ROLES, VALUE_ROLES
    from auto_research.schemas.artifacts import NAVIGATION

    coder = " ".join(_as_loaded("coder").split())
    for taught in ('`"returns"`', *(f'`"{r}"`' for r in (*VALUE_ROLES, *TEXT_ROLES, *TEXT_OUTPUTS)),
                   f'`{{"role": "{ECHO}", "of": "<argument>"}}`', f'`"returns": "{NAVIGATION}"`',
                   "declared an echo of it", "on at least two inputs that differ"):
        assert taught in coder, f"coder.md does not teach {taught!r}"


def test_the_colead_reads_the_ci_jobs_and_the_live_tests_its_payload_lists(tmp_path) -> None:
    """The co-lead's prompt names every job and the payload key the review hands it the change's
    live tests under, driven through production's review hook (``sandbox.review.make_review_hook``
    over ``AnalystColeadAgent.review_tool``, its verdict filed through ``turn_end``)."""
    import asyncio
    import json

    from auto_research.agents.roles import AnalystColeadAgent
    from auto_research.sandbox.review import make_review_hook
    from auto_research.schemas import GATE_JOBS, CheckResult, GateJob, GateReport
    from tests.test_colead_verdict_filed import filing
    from tests.test_review import _make_repo, _spec

    class _Model:
        messages = None

        async def call(self, messages, **_):
            _Model.messages = messages
            return filing({"approved": True, "rationale": "ok", "commit_summary": "Add x"})

    live = CheckResult(name="layer_b.live", layer="B", passed=True, detail="tests/test_x.py::test_fetch")
    gate = GateReport(passed=True, jobs=[GateJob(name=job, status="pass") for job in GATE_JOBS],
                      layer_b=[live])
    hook = make_review_hook(AnalystColeadAgent(model=_Model()), author_provider="anthropic",
                            web_source=object())
    asyncio.run(hook(_make_repo(tmp_path), _spec(), gate))
    system, payload = _Model.messages[0].content, json.loads(_Model.messages[1].content)
    listed = [key for key, value in payload["gate_report"].items() if value == live.detail]
    assert listed and all(f"`{key}`" in system for key in listed)
    for job in GATE_JOBS:
        assert f"`{job}`" in system, f"analyst_colead.md does not name the CI job {job!r}"


def _box_shape(box: str) -> tuple[str, str, bool]:
    """A drawn box's form: its kind, whether it holds a value or a quote, and whether a place
    follows the handle (``⟦paper "…" lib:p4 Table 2⟧``)."""
    import re

    inner = box[1:-1]
    kind, _, rest = inner.partition(" ")
    if rest.startswith('"'):
        after = rest[rest.index('"', 1) + 1:].split()
        return kind, "quote", len(after) > 1
    value, ref = rest.rsplit(" ", 1)
    assert re.fullmatch(r"[\w:.-]+#/\S*", ref), box
    return kind, "value", False


def test_the_conventions_teach_the_boxes_the_runtime_draws(tmp_path) -> None:
    """Value boxes row 9: every box ``conventions.md`` shows a reader is one the agent view's printer
    (``provenance.bindings.render_values``) draws, in the same form, for receipts minted through
    ``guard_toolkit_call`` (the store's records stand-in outside it), the request's words and a value
    computed only from choices a choice, a whole cite and a value read from a file with no store end
    left in braces; every box kind is taught; the retired
    ``value [handle#/pointer]`` form is gone."""
    import re

    from auto_research.agents.prompts import prompts_dir
    from auto_research.provenance import sha256_file
    from auto_research.provenance.bindings import render_values
    from auto_research.provenance.boxes import Box
    from tests.fixtures.reach import close_openers
    from tests.test_value_boxes import FIT_ROLES, RECORD, _fit, _Unit

    try:
        unit = _Unit(tmp_path)
        unit.backend.returns["fit"], unit.backend.answers["fit"] = FIT_ROLES, _fit
        defaulted = unit.call("fit", {"src": RECORD}).handle
        typed = unit.call("fit", {"src": RECORD, "threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
        unit.backend.returns["say"] = {"$stdout": "measured", "/value": "measured"}
        unit.backend.answers["say"] = lambda sent: {"stdout": "chi2 = 3.21 over 9 bins", "value": 0.5}
        printed = unit.call("say", {"src": RECORD}).handle
        pdf = tmp_path / "p.pdf"
        pdf.write_bytes(b"%PDF-1.7\nPD = 4.0 plain ascii body")
        paper = unit.store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="T",
                                source_path=pdf, source_sha256=sha256_file(pdf)).handle
        request = unit.store.mint_input("Measure the slope in the 2-8 keV band.", kind="human",
                                        produced_by="research_request").handle
        # A call on a file the store did not hand out reaches no store object and took more than
        # choices; a call given only choices computed its value from them (ruling 6: a choice).
        loose = unit.cwd / "loose.csv"
        loose.write_text("a,b\n1,2\n", encoding="utf-8")
        storeless = unit.call("say", {"csv_path": str(loose)}).handle
        chosen = unit.call("say", {"threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
        text = (f'{{{{{typed}#/fit/kT}}}} {{{{{printed} "chi2 = 3.21"}}}} {{{{{typed}#/$args/threshold}}}} '
                f'{{{{{defaulted}#/$args/threshold}}}} {{{{{paper} "4.0" Table 2}}}} {{{{{request} "2-8 keV"}}}}')
        drawn = re.findall(r"⟦[^⟧]*⟧", render_values(text, unit.store))
        # As the conventions say: a whole-receipt cite, and a value whose chain reaches no store
        # object, read in braces.
        unboxed = f"{{{{{typed}}}}} {{{{{storeless}#/value}}}}"
        assert render_values(unboxed, unit.store) == unboxed
        assert render_values(f"{{{{{chosen}#/value}}}}", unit.store) == f"⟦choice 0.500 {chosen}#/value⟧"
    finally:
        close_openers()
    assert [b.split(" ", 1)[0][1:] for b in drawn] == [
        "evidence", "evidence", "choice", "fixed", "paper", "choice"], drawn

    conventions = (prompts_dir() / "conventions.md").read_text(encoding="utf-8")
    taught = re.findall(r"⟦[^⟧ ]+ [^⟧]*⟧", conventions)
    assert {b.split(" ", 1)[0][1:] for b in taught} == {box.value for box in Box}
    assert {_box_shape(b) for b in taught} <= {_box_shape(b) for b in drawn}, (taught, drawn)
    assert not re.search(r"\d \[[\w:.-]+#/", conventions), "the retired 'value [handle#/pointer]' form"


# ── the channel tools a prompt describes (main's ruling C3, 2026-11-30) ─────────────────────────


def test_a_channel_span_is_kept_when_its_condition_holds_and_dropped_otherwise() -> None:
    from auto_research.agents.prompts import render_channel

    text = "a<?spawn  S?><?!spawn  N?><?spawn|!spawn  E?><?spawn&!spawn  X?>."
    assert render_channel(text) == render_channel(text, {"spawn"}) == "a S E."
    assert render_channel(text, ()) == render_channel(text, {"ask"}) == "a N E."
    assert render_channel("multi<?spawn \nline\n?>end", ()) == "multiend"
    with pytest.raises(ValueError, match="no span term"):
        render_channel("<?ask x?>")  # every unit holds ask (user ruling 2026-11-30)
    with pytest.raises(ValueError, match="no span term"):
        render_channel("<?!!spawn x?>")
    with pytest.raises(ValueError, match="does not close"):
        render_channel("<?spawn x")


@pytest.mark.parametrize("role", sorted(PROMPT_FILENAMES))
def test_a_prompt_names_spawn_only_for_a_unit_holding_it(role: str) -> None:
    """Every holding renders, and `spawn` is named in a unit's prompt exactly when the unit holds it
    (each mention lies inside a span; the conventions every unit reads name it); the conventions' rebrief
    guidance exactly when it holds `rebrief` (by its grant, or with children of its own: row 6a X, a
    unit whose spawn list is empty); `ask` stays in all."""
    from auto_research.agents.prompts import UNIT_ROLES

    for held in ({"spawn", "rebrief"}, {"rebrief"}, set()):
        for pipeline in (False, True):  # a unit granted the coding pipeline reads its guidance too
            text = load_prompt(role, channel=held, pipeline=pipeline)  # type: ignore[arg-type]
            if role in UNIT_ROLES:
                assert ("`spawn`" in text) == ("spawn" in held), (role, held, pipeline)
                assert ("**Your child units: `rebrief`.**" in text) == ("rebrief" in held), (role, held, pipeline)
                assert "**A quick job: `ask`.**" in text, (role, held, pipeline)
    assert load_prompt(role, channel={"spawn", "rebrief"}) == load_prompt(role)  # type: ignore[arg-type]


def test_a_unit_whose_grant_spawns_nothing_reads_no_spawn_guidance_and_a_regrant_restores_it() -> None:
    """``Unit._default_prompt`` follows ``units.spawn.channel_tools``; ``units.wiring.run_on_seat`` (a
    seat file, a regrant) rebuilds the prompt when the grant gives or withdraws ``spawn``."""
    from tests.doubles import NoCallModel

    from auto_research.agents.roles import AnalystAgent
    from auto_research.units.seats import Seat
    from auto_research.units.spawn import channel_tools
    from auto_research.units.wiring import run_on_seat

    worker = AnalystAgent(model=NoCallModel())
    assert channel_tools(worker.definition) == {"spawn", "rebrief"}
    assert "**A formal task: `spawn`.**" in worker.prompt and worker.prompt == load_prompt("analyst", execution=True)
    bare = worker.definition.model_copy(update={"grant": worker.definition.grant.model_copy(update={"spawn": ()})})
    run_on_seat(worker, Seat("analyst_worker_0/c1", Path("child.yaml"), bare, "0"))
    assert channel_tools(bare) == set()
    assert worker.prompt == load_prompt("analyst", channel=(), execution=True)
    assert "`spawn`" not in worker.prompt and "spawn a child" not in worker.prompt
    assert "**A quick job: `ask`.**" in worker.prompt and "Give a job a separable" in worker.prompt
    regranted = bare.model_copy(update={"grant": bare.grant.model_copy(update={"spawn": ("analyst",)})})
    run_on_seat(worker, Seat("analyst_worker_0/c1", Path("child.v2.yaml"), regranted, "0"))
    assert worker.prompt == load_prompt("analyst", execution=True)


def test_what_a_unit_without_spawn_reads_names_no_child_unit_and_no_spawn_option() -> None:
    """Main's rulings F1, F3: the out-of-turns notice (``units.spawn.out_of_turns``), the ``list_peers``
    and ``wait_for_reply`` descriptions and the wait's "nothing outstanding" text name child units and
    the spawn option only for a unit holding ``spawn``; held, they read as before."""
    import asyncio
    from types import SimpleNamespace

    from auto_research.agents.react import execute_wait_for_reply, list_peers_tool_def, wait_for_reply_tool_def
    from auto_research.units.definitions import definition_of
    from auto_research.units.spawn import OUT_OF_TURNS, out_of_turns

    spawner = definition_of("analyst")
    bare = spawner.model_copy(update={"grant": spawner.grant.model_copy(update={"spawn": ()})})
    assert out_of_turns("u", SimpleNamespace(definition=spawner)) == OUT_OF_TURNS.format(unit="u")
    assert out_of_turns("u", SimpleNamespace(definition=bare)) == (
        "u cannot answer this question within current round, out of turns. you may ask another peer, or "
        "wait for next round.")
    for spawn in (True, False):
        described = list_peers_tool_def(spawn=spawn)["description"] + wait_for_reply_tool_def(spawn=spawn)["description"]
        assert ("child unit" in described) == spawn and "job" in described
    assert list_peers_tool_def() == list_peers_tool_def(spawn=True)
    assert wait_for_reply_tool_def() == wait_for_reply_tool_def(spawn=True)

    class Control:
        def steer_event(self, key: str) -> asyncio.Event:
            return asyncio.Event()

        def has_inbox(self, key: str) -> bool:
            return False

    for spawn in (True, False):
        waited = asyncio.run(execute_wait_for_reply(Control(), "u", {"timeout_s": 1}, outstanding=lambda: [],
                                                    spawn=spawn))
        assert ("child unit you started" in waited.text) == spawn and "Nothing is outstanding" in waited.text
