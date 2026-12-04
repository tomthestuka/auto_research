"""Row K1 (Phase 3 step 6): kind B's target travels with its authoring session, never through a
process-wide binding.

Two toolkits are declared side by side. Each authoring session is built by production's
``merge_flow.build_authoring_session(target=…)`` on its own toolkit and carries that target to its CI
pipeline (``gate.run_gate``, the coder's ``run_ci``), its co-lead's diff and its commit: both gate
and commit into their own toolkit in one process. The CI pipeline's entry point takes its target the
same way, and run by hand with several toolkits declared it names the choice instead of picking one.
Faked: only the co-lead's model (its verdict) and the coder process (its edit is written into the
tree, as the author would).
"""

from __future__ import annotations

from auto_research.units.pipeline import TurnChainOutcome

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from auto_research import toolkit_contract
from auto_research.schemas import ToolReviewVerdict, ToolSpec
from tests.fixtures import toolkit as fixture
from tests.test_toolkits_per_unit import _contract, _entry, build_mini, configure  # noqa: F401 (fixture)

ALPHA, ALPHA_PKG, ALPHA_ENV = fixture.TOOLKIT_NAME, "alpha_utils", "alpha"  # the lead template's grant
BETA, BETA_PKG, BETA_ENV = "beta_toolkit", "beta_utils", "beta"
TOOL = "count_lines"


@pytest.fixture
def kits(tmp_path, configure):  # noqa: F811 — the fixture imported above
    """``{toolkit name: (root, package)}``: two toolkits declared side by side, each one package with
    ``count_words`` committed on the authoring branch (and the ``count_lines`` function unpublished);
    each default environment's activation marks its own name (``KIT_MARK``)."""
    alpha = build_mini(tmp_path / "alpha", toolkit=ALPHA, package=ALPHA_PKG, env=ALPHA_ENV)
    beta = build_mini(tmp_path / "beta", toolkit=BETA, package=BETA_PKG, env=BETA_ENV)
    for root, env in ((alpha, ALPHA_ENV), (beta, BETA_ENV)):
        (root / "envs" / env / "activate.sh").write_text(f"export DEMO_STACK_READY=1 KIT_MARK={env}\n",
                                                         encoding="utf-8")
        fixture.git(root, "commit", "-qam", "mark the environment")
    configure(_contract(ALPHA, alpha, ALPHA_PKG, ALPHA_ENV), _contract(BETA, beta, BETA_PKG, BETA_ENV))
    return {ALPHA: (alpha, ALPHA_PKG), BETA: (beta, BETA_PKG)}


def _spec(package: str) -> ToolSpec:
    return ToolSpec(
        science_context="Line counts of a text file.", expected_behavior="count_lines(path) -> lines: N",
        proposed_tool_name=TOOL, target_domain=package, disposition="extend_existing",
        arguments=[{"name": "path", "kind": "path"}], returns=[{"key": "stdout"}],
        validation_data=[{"store": "db", "bucket": "data", "key": "k/s/a.txt", "version_id": "v1"}],
    )


def _author(root: Path, toolkit: str, package: str) -> None:
    """The coder's edit: ``count_lines`` published in ``package``'s manifest under ``toolkit``'s name,
    with its test."""
    (root / package / "skills" / "__init__.py").write_text(
        "TOOL_MANIFEST: dict = {\n" + _entry(toolkit, package, "count_words")
        + _entry(toolkit, package, TOOL, TOOL) + "}\n", encoding="utf-8")
    tests = root / package / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "__init__.py").write_text("", encoding="utf-8")
    (tests / "test_count_lines.py").write_text(
        f"from {package}.lib.words import count_lines\n\n\n"
        "def test_counts_the_lines_of_a_file(tmp_path):\n"
        '    path = tmp_path / "three.txt"\n'
        '    path.write_text("a\\nb\\nc\\n", encoding="utf-8")\n'
        '    assert count_lines(str(path)) == {"stdout": "lines: 3"}\n', encoding="utf-8")


async def _pass_runner(worktree, test_paths, **_kwargs):
    from auto_research.schemas.merge import CheckResult

    return {"results": [CheckResult(name="layer_b.pytest", layer="B", passed=True)], "deterministic": True}


def test_the_ci_pipeline_judges_the_toolkit_it_is_given_and_run_by_hand_asks_for_one(kits):
    """``run_gate(target=…)``: the same change passes judged against its own toolkit and is refused
    against the other (its manifest keys name the toolkit); with several toolkits declared and no
    target, the gate asks for one instead of choosing."""
    from auto_research.sandbox.gate import run_gate

    alpha, _ = kits[ALPHA]
    _author(alpha, ALPHA, ALPHA_PKG)
    own = asyncio.run(run_gate(alpha, _spec(ALPHA_PKG), target=toolkit_contract.toolkit_named(ALPHA),
                               test_runner=_pass_runner))
    assert own.passed, own.reason
    assert {f"{ALPHA_PKG}/skills/__init__.py", f"{ALPHA_PKG}/tests/test_count_lines.py"} <= set(own.manifest)
    other = asyncio.run(run_gate(alpha, _spec(ALPHA_PKG), target=toolkit_contract.toolkit_named(BETA),
                                 test_runner=_pass_runner))
    keys = next(c for c in other.layer_a if c.name == "structural.manifest_keys")
    assert not other.passed and not keys.passed
    assert f"a key there reads {BETA}.{ALPHA_PKG}.<tool>" in keys.detail
    with pytest.raises(ValueError, match="declares several toolkits; name the coding pipeline's target"):
        asyncio.run(run_gate(alpha, _spec(ALPHA_PKG), test_runner=_pass_runner))


class _Colead:
    """The co-lead's model, outside the code under test: approves, keeping the diff it was shown."""

    config = SimpleNamespace(provider="openai", model="stand-in")

    def __init__(self) -> None:
        self.diffs: list[str] = []
        self.verdicts: list[bool] = []

    async def call(self, messages, **_kwargs):
        """One review: the diff its task shows kept, its verdict written and filed in one batch (row C1:
        the co-lead is a unit, ``units.colead``; this is its model)."""
        import json

        from auto_research.models import ModelResponse
        from auto_research.models.types import ToolCall
        from tests.invariants.drivers import verdict_document

        task = json.loads(next(m.content for m in messages if m.role == "user"))
        self.diffs.append(task["diff"])
        approved = self.verdicts.pop(0) if self.verdicts else True
        name = task["tool_spec"]["proposed_tool_name"]
        document = verdict_document(approved, issues=[] if approved else ["the merged manifest needs a look"],
                                    rationale="the test checks the count",
                                    commit_summary=f"Add {name}" if approved else "")
        return ModelResponse(stop="tool_use", tool_calls=[
            ToolCall(id=f"w{len(self.diffs)}", name="write_report", arguments={"content": document}),
            ToolCall(id=f"e{len(self.diffs)}", name="turn_end", arguments={"summary": "filed"})])


def _colead_unit(model):
    """The co-lead unit (``units.colead``) on the model ``model``."""
    from auto_research.units.colead import AnalystColeadAgent

    return AnalystColeadAgent(model=model)


class _Coder:
    """The author process's client (``sdk_client_factory``), outside the code under test: it records
    the options its session built (the author's environment) and is never driven here."""

    def __init__(self, options) -> None:
        self.options = options

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def interrupt(self) -> None:
        return None


@pytest.mark.slow
def test_two_sessions_on_two_toolkits_each_gate_and_commit_into_their_own(kits, tmp_path, monkeypatch):
    """The exit criterion of row K1: one session per toolkit, built in one process by
    ``build_authoring_session(target=…)``, runs the real CI pipeline (jailed tests in the package's
    environment; the coder's ``run_ci`` too), the real review hook (its diff from the session's
    toolkit) and the real ``approve_edit``: each lands one commit on its own toolkit's authoring
    branch, the other toolkit untouched."""
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.sandbox.jail import jail_available
    from auto_research.sandbox.merge_flow import build_authoring_session
    from tests.test_merge_flow import _coder_member

    ok, why = jail_available()
    if not ok:
        pytest.skip(f"row K1's checkpoint NOT run: the CI pipeline needs the bwrap jail ({why})")
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    heads = {name: fixture.git(root, "rev-parse", "HEAD").strip() for name, (root, _) in kits.items()}
    coleads: dict[str, _Colead] = {}
    coders: dict[str, _Coder] = {}

    async def author(name: str) -> tuple:
        root, package = kits[name]
        coleads[name] = _Colead()
        session = build_authoring_session(
            _spec(package), target=toolkit_contract.toolkit_named(name), lead=object(),
            toolkit_root=root, worktree_base=tmp_path / "authoring" / name, direct_branch=fixture.BRANCH,
            coder=_coder_member("stand-in"), colead=_colead_unit(coleads[name]),
            sdk_client_factory=lambda options: coders.setdefault(name, _Coder(options)),
        )
        _author(session.worktree, name, package)  # the coder's edit, in its session's own worktree
        ci = await session.run_ci()
        gate = await session.run_gate_step()
        review = await session.run_review_step(gate)
        sha = await session.commit(f"Add {TOOL}") if gate.passed and review.approved else None
        await session.aclose()
        return session, ci, gate, sha

    async def both():
        return await asyncio.gather(author(ALPHA), author(BETA))

    for (session, ci, gate, sha), name, env_id in zip(asyncio.run(both()), (ALPHA, BETA), (ALPHA_ENV, BETA_ENV)):
        root, package = kits[name]
        assert session.target.name == name
        assert gate.passed, (name, gate.reason)
        # The coder's run_ci ran the change's tests and the toolkit's earlier ones on this toolkit.
        assert ci.startswith("Your change's tests pass") and "Jobs: tests pass; regression pass" in ci, ci
        # The co-lead read this toolkit's change.
        (diff,) = coleads[name].diffs
        assert f"{package}/tests/test_count_lines.py" in diff and f"{name}.{package}.{TOOL}" in diff
        # The author's shell was built in this toolkit's default environment, the tree it edits (its
        # session's worktree, never the root checkout) first on the path.
        env = coders[name].options.env
        assert env is not None and env["PYTHONPATH"].split(":")[0] == str(session.worktree), env
        assert session.worktree != root and not session.worktree.exists()  # its own, gone at close
        assert env.get("KIT_MARK") == env_id, env
        # One commit on its own authoring branch, holding only its own package's files; the
        # environment its package names built after it.
        assert sha and fixture.git(root, "rev-parse", "HEAD").strip() == sha
        assert f"ar-{env_id}" in session.env_note and "not built" not in session.env_note, session.env_note
        assert fixture.git(root, "rev-parse", "HEAD~1").strip() == heads[name]
        assert sorted(fixture.git(root, "show", "--name-only", "--format=", sha).split()) == [
            f"{package}/skills/__init__.py", f"{package}/tests/__init__.py", f"{package}/tests/test_count_lines.py"]
        assert f"{name}.{package}.{TOOL}" in toolkit_contract.committed_tools(toolkit_contract.toolkit_named(name))


def test_a_leads_link_is_built_on_its_grants_toolkit(kits, tmp_path, monkeypatch):
    """The run path's one target, the lead seat's grant, reaches its session through the session's
    construction (``_ChainDriver._build_session``): a lead granted the second declared toolkit
    authors into it, its seed naming that toolkit."""
    from auto_research.agents.roles import AnalystAgent, _ChainDriver
    from auto_research.sandbox import merge_flow
    from tests.doubles import NoCallModel
    from tests.test_merge_flow import _coder_member

    monkeypatch.setattr(merge_flow, "_default_sdk_client_factory", _Coder)
    root, package = kits[BETA]
    lead = AnalystAgent(model=NoCallModel())
    lead.definition = lead.definition.model_copy(update={"grant": lead.definition.grant.model_copy(
        update={"author_tools": (BETA,)})})
    driver = _ChainDriver(
        lead=lead, provider=None, outcome=TurnChainOutcome(), messages=[], toolkit_root=root,
        worktree_base=tmp_path / "authoring", direct_branch=fixture.BRANCH, colead=_colead_unit(_Colead()),
        human_handler=None, coder=_coder_member("stand-in"), allow_correlated_review=False,
    )
    session = asyncio.run(driver._build_session(_spec(package)))
    assert session.target == toolkit_contract.toolkit_named(BETA)
    assert f"the {BETA} checkout you edit" in session.initial_message


def test_a_holders_turn_checks_its_briefs_against_its_grants_toolkit(tmp_path, monkeypatch):
    """A holder's turn hands its checks the toolkit its grant names (``UnitTurn.pipeline_target``),
    which a tool brief's ``depends_on`` tools are checked against."""
    from auto_research.agents import roles
    from tests.test_chain_advance import FINISH, _cycle

    seen: list = []

    class Recorded(roles.UnitTurn):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            seen.append(self.pipeline_target)

    monkeypatch.setattr(roles, "UnitTurn", Recorded)
    outcome, model, built, queries, reviews, repo, store = _cycle(tmp_path, monkeypatch, FINISH, [])
    assert outcome is not None and outcome.report is not None
    from tests.seats import coordinator_definition

    grant = coordinator_definition().author_toolkit
    # The target is the holder's pipeline's (``Pipeline.target``: here the run's repo, as the cycle helper
    # points it), named by its grant.
    assert seen and (seen[-1].name, seen[-1].root) == (grant, repo)


def test_a_submission_checks_the_links_depends_on_tools_against_its_sessions_toolkit(kits, tmp_path):
    """The brief check before a submission (a commit locks the brief, so ``turn_end`` never sees it
    again) reads the session's target: a link depending on a tool its toolkit has not committed is
    not submitted and nothing is spent; one depending on a committed tool passes that check."""
    from auto_research.agents.react import BriefReport, execute_submit
    from auto_research.sandbox.merge_flow import build_authoring_session
    from auto_research.units.pipeline import Chain
    from tests.test_merge_flow import _coder_member

    root, package = kits[BETA]
    cycle = Chain(lead=None)  # the holder's chain, as its turn holds it (row K4)
    cycle.brief_viewable = lambda _handle: True
    session = build_authoring_session(
        _spec(package), target=toolkit_contract.toolkit_named(BETA), lead=object(), toolkit_root=root,
        worktree_base=tmp_path / "authoring", direct_branch=fixture.BRANCH, coder=_coder_member("stand-in"),
        colead=_colead_unit(_Colead()), sdk_client_factory=_Coder,
    )
    for tool in ("not_yet_written", "count_words"):
        brief = BriefReport(id="spec1", value=ToolSpec.model_validate(
            {**_spec(package).model_dump(), "depends_on": [{"tool": tool}]}))
        cycle.briefs["spec1"] = session.brief = brief
        out = asyncio.run(execute_submit(session, cycle))
        if tool == "not_yet_written":
            assert out.is_error and "Not submitted: brief spec1 needs a fix first" in out.text, out.text
            assert f'"not_yet_written"}} is not a tool committed to {BETA}' in out.text
            assert session.submits_used == 0
        else:
            assert "Not submitted" not in out.text and session.submits_used == 1, out.text
