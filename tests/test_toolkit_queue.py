"""One credit pool per toolkit, and kind B groups opened in parallel (Phase 3 step 6, row K5).

Driven through production: the run's instance table (``units.run.Run``) holds one
``units.pipeline.ToolkitQueue`` per targeted toolkit, which ``units.wiring.wire_unit`` hands every
holder's coding pipeline; a holder's chain (``units.pipeline.Chain``) spends a credit as each link
opens, on the ledger (``pipeline.link.open``), gives it back when the link's coding program never
started (``pipeline.link.refund``, ``start_failed``), and opens every link whose dependencies have
ended at once, one group each, recorded in the run's table. Quick: the pool, its replay and two
holders on one pool, with the coding session stubbed at ``Chain._build_session``. Slow: a lead's
chain of two independent links on the oracle's run (``tests.invariants.drivers``): two groups
concurrently, the real CI pipeline, the scripted co-lead, both landing through the merge queue.
"""

from __future__ import annotations

from tests.seats import coordinator_definition

import asyncio
from pathlib import Path
from typing import Any

import pytest

from auto_research.agents.react import execute_author_chain
from auto_research.units.pipeline import LINK_OPEN, LINK_REFUND, START_FAILED, ToolkitQueue
from tests.chain_stub import StubSession
from tests.test_lead_forms import GOOD_LINK

TOOLKIT = "research_toolkit"


def _scope() -> Any:
    """A run's scope holding every place (the holders' reach lies inside it)."""
    from auto_research.units import RunScope
    from auto_research.units.reach import PLACES, WRITE_PLACES

    return RunScope(read=frozenset(PLACES) - WRITE_PLACES, write=WRITE_PLACES, network=True,
                    environments=frozenset())


def _table(cap: int = 3) -> Any:
    from auto_research.units import Run

    return Run(max_agents=20, max_depth=5, scope=_scope(), author_cap=cap)


def _row(event: str, toolkit: str, **data: Any) -> dict:
    return {"event": event, "data": {"toolkit": toolkit, **data}}


# ── the pool and its replay ────────────────────────────────────────────────────────────────


def test_the_pool_is_replayed_per_toolkit_from_its_link_lines():
    """Each toolkit's pool counts its own link lines: an opened link spends one credit, a refund
    gives one back; the run table's restore rebuilds every pool, the ones its holders made and the
    ones only the ledger names."""
    rows = [_row(LINK_OPEN, TOOLKIT, group="analyst_lead/c1"), _row(LINK_OPEN, TOOLKIT, group="analyst_lead/c2"),
            _row(LINK_REFUND, TOOLKIT, group="analyst_lead/c2", reason=START_FAILED),
            _row(LINK_OPEN, "beta_toolkit", group="analyst_lead/c3"),
            {"event": "unit.turn.start", "data": {"toolkit": TOOLKIT}}]
    table = _table(cap=3)
    held = table.queue(TOOLKIT)
    table.restore(rows, {})
    assert table.queue(TOOLKIT) is held and held.spent == 1 and held.left() == 2
    assert table.queue("beta_toolkit").left() == 2, "a toolkit only the ledger names is replayed too"
    assert set(table.queues) == {TOOLKIT, "beta_toolkit"}


def test_a_pool_never_lends_past_its_cap_nor_refunds_below_zero():
    pool = ToolkitQueue(toolkit=TOOLKIT, cap=1)
    assert pool.take() and not pool.take() and pool.left() == 0
    pool.refund()
    pool.refund()
    assert pool.spent == 0 and pool.left() == 1
    assert pool.lock_path.name == f"toolkit-{TOOLKIT}.lock", "the merge queue's landing lock"


# ── two holders on one pool, through production wiring ────────────────────────────────────


class _Ledger:
    """The run's ledger as the holders record into it (each line kept, in order)."""

    def __init__(self) -> None:
        self.rows: list[dict] = []

    async def record(self, team, event, *, level, summary, actor=None, data=None, **_):
        self.rows.append({"event": event, "actor": actor, "data": dict(data or {})})


def _holders(tmp_path, monkeypatch, cap: int = 3) -> tuple[Any, list[Any], _Ledger]:
    """Two lead-class holders granted the same toolkit, each wired by ``wire_unit`` on one run whose
    table holds ``cap`` credits per toolkit, each recorded in the table as a starting unit (K6 owns
    the launch rule that lets a second seat hold a grant; this drives two pipelines on one run)."""
    from auto_research import env as app_env
    from auto_research.agents.roles import AnalystAgent
    from auto_research.units.wiring import RunContext, wire_unit
    from tests.seats import NoCallModel

    monkeypatch.setenv(app_env.RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    from auto_research.run_control import RunControl

    table, ledger = _table(cap), _Ledger()
    run = RunContext(run_id="k5", run_table=table, run_control=RunControl())
    holders = []
    for name in ("analyst_lead", "analyst_lead_b"):
        unit = AnalystAgent(model=NoCallModel())
        unit.definition = coordinator_definition()  # a holder (its seat's edits, step 6a row S)
        asyncio.run(wire_unit(unit, name, run))
        unit.monitor = ledger
        table.start(unit.definition, instance=name)
        holders.append(unit)
    return table, holders, ledger


def _chain(unit: Any, built: list) -> Any:
    """The holder's turn chain as its turn begins it (``Pipeline.open_turn``), its sessions stubbed at
    the build."""
    from auto_research.units.pipeline import TurnChainOutcome

    async def build(spec):
        session = StubSession(spec, status="committed", sha="0" * 40)
        built.append((unit.agent_key, spec.proposed_tool_name, session))
        return session

    chain = unit.pipeline.begin(enabled=True, provider=type("P", (), {})(),
                                outcome=TurnChainOutcome(), messages=[])
    chain._build_session = build
    return chain


def _links(*names: str, depends: dict[str, str] | None = None) -> dict:
    links = [{**GOOD_LINK, "proposed_tool_name": n, **({"depends_on": [{"link": depends[n]}]}
                                                        if depends and n in depends else {})}
             for n in names]
    return {"links": links, "rationale": "r"}


def test_two_holders_on_one_toolkit_draw_one_pool(tmp_path, monkeypatch):
    """The run's queue is one object for every holder of the toolkit: the first holder's two links
    spend two of three credits, so the second holder opens one link and its other is never
    attempted; each open line names the toolkit, and the run table holds each group under its
    holder."""
    table, (a, b), ledger = _holders(tmp_path, monkeypatch, cap=3)
    assert a.pipeline.queue is b.pipeline.queue is table.queue(TOOLKIT)
    built: list = []
    first = asyncio.run(execute_author_chain(_chain(a, built), _links("tool_a1", "tool_a2")))
    assert "is open" in first.text
    second = asyncio.run(execute_author_chain(_chain(b, built), _links("tool_b1", "tool_b2")))
    assert "No author credits remain" in second.text
    assert [(holder, tool) for holder, tool, _ in built] == [
        ("analyst_lead", "tool_a1"), ("analyst_lead", "tool_a2"), ("analyst_lead_b", "tool_b1")]
    assert table.queue(TOOLKIT).left() == 0 and b.pipeline.chain.briefs["spec2"].stranded
    opened = [r for r in ledger.rows if r["event"] == LINK_OPEN]
    assert [(r["actor"], r["data"]["toolkit"]) for r in opened] == [
        ("analyst_lead", TOOLKIT), ("analyst_lead", TOOLKIT), ("analyst_lead_b", TOOLKIT)]
    groups = {n: i for n, i in table.instances.items() if i.kind == "group"}
    assert {n: i.parent for n, i in groups.items()} == {
        "analyst_lead/link1": "analyst_lead", "analyst_lead/link2": "analyst_lead",
        "analyst_lead_b/link1": "analyst_lead_b"}
    assert sum(i.kind == "unit" for i in table.instances.values()) == 2, "a group is no unit"
    # A new process's table, restored from the ledger, holds the same pool.
    again = _table(cap=3)
    again.restore(ledger.rows, {})
    assert again.queue(TOOLKIT).left() == 0


def test_independent_links_open_at_once_and_a_dependent_one_when_its_link_ends(tmp_path, monkeypatch):
    """A chain of three links, the third depending on the first: the two independent ones open at
    once (two groups, each with its address); the third opens when the first ends; a text to
    ``coder`` while two are open is refused naming each address; ``turn_end`` is refused while any
    group is open."""
    from auto_research.units.pipeline import OPEN_GROUP

    _, (a, _b), _ = _holders(tmp_path, monkeypatch)
    built: list = []
    chain = _chain(a, built)
    opened = asyncio.run(execute_author_chain(chain, _links("one", "two", "three", depends={"three": "spec1"})))
    assert [tool for _, tool, _ in built] == ["one", "two"]
    assert set(chain.groups) == {"analyst_lead/link1", "analyst_lead/link2"}
    assert "address analyst_lead/link1" in opened.text and "address analyst_lead/link2" in opened.text
    assert a.pipeline.exit_problems() == [OPEN_GROUP]
    assert sorted(a.run_control.authoring_sessions) == ["analyst_lead/link1", "analyst_lead/link2"]
    session, why = a.pipeline.pick("coder")
    assert session is None and "analyst_lead/link1" in why and "analyst_lead/link2" in why
    first = built[0][2]
    assert a.pipeline.pick("analyst_lead/link1") == (first, None)
    told = asyncio.run(chain.advance(first))
    assert [tool for _, tool, _ in built] == ["one", "two", "three"], "the dependent link opened"
    assert "three" in told and set(chain.groups) == {"analyst_lead/link2", "analyst_lead/link3"}
    assert chain.closed == ["spec1"] and first.closed
    asyncio.run(chain.close())
    assert chain.groups == {} and a.pipeline.exit_problems() == [] and a.run_control.authoring_sessions == {}
    assert a.pipeline.queue.left() == 0


def test_a_link_whose_coding_program_never_started_spends_no_credit(tmp_path, monkeypatch):
    """The ruling of 2026-11-28: a link whose coding program fails to start (an infrastructure fault)
    spends no credit; its refund is a ledger line naming the toolkit and ``start_failed``, so a
    replay agrees; a link whose session reports ``start_failed`` at its close is refunded the same
    way."""
    _, (a, _b), ledger = _holders(tmp_path, monkeypatch, cap=2)
    built: list = []
    chain = _chain(a, built)
    real = chain._build_session

    async def build(spec):
        session = await real(spec)
        if spec.proposed_tool_name == "never_starts":
            async def connect():
                raise RuntimeError("the author process did not start")
            session.connect = connect
        return session

    chain._build_session = build
    told = asyncio.run(execute_author_chain(chain, _links("never_starts", "starts")))
    assert "used no author credit" in told.text and "is open on 'starts'" in told.text
    assert a.pipeline.queue.left() == 1
    started = built[1][2]
    started.start_failed = True  # the session's own report that its program never started
    asyncio.run(chain.advance(started))
    assert a.pipeline.queue.left() == 2
    refunds = [r["data"] for r in ledger.rows if r["event"] == LINK_REFUND]
    assert [(d["toolkit"], d["reason"]) for d in refunds] == [(TOOLKIT, START_FAILED)] * 2
    again = _table(cap=2)
    again.restore(ledger.rows, {})
    assert again.queue(TOOLKIT).left() == 2


def test_author_chain_at_an_empty_pool_files_nothing(tmp_path, monkeypatch):
    """CLAUDE.md §9.7 Kind B: with the toolkit's credits spent, ``author_chain`` is answered "the credits for
    <toolkit> are spent", files no brief and leaves the turn's decision as it was, so the debate
    reads no chain from the cycle (a filed chain at an empty pool once looped the debate)."""
    from auto_research.units.pipeline import chain_decision

    _, (a, _b), ledger = _holders(tmp_path, monkeypatch, cap=0)
    built: list = []
    chain = _chain(a, built)
    told = asyncio.run(execute_author_chain(chain, _links("one", "two")))
    assert told.is_error and f"credits for {TOOLKIT} are spent" in told.text
    assert chain.briefs == {} and chain.brief is None and chain_decision(chain, []) is None
    assert built == [] and not [r for r in ledger.rows if r["event"] == LINK_OPEN]


def test_a_text_reaches_the_coder_its_address_names_while_several_are_open(tmp_path, monkeypatch):
    """With two groups open, ``message(to="coder")`` naming a group as ``coder`` (or ``to`` the
    group's address) reaches that group's coder only; with none named it is refused naming each; a
    stopped coder's notice names its address."""
    from types import SimpleNamespace

    from auto_research.guard.channel import Channel, coder_event

    _, (a, _b), _ = _holders(tmp_path, monkeypatch)
    built: list = []
    chain = _chain(a, built)
    asyncio.run(execute_author_chain(chain, _links("one", "two")))
    (_, _, first), (_, _, second) = built
    sent: list = []

    async def record_message(*args, **kwargs):
        sent.append(args[1])

    seat = SimpleNamespace(name="analyst_lead", router=SimpleNamespace(record_message=record_message))
    channel = Channel(seat, coder=a.pipeline.coder_link())
    refused = asyncio.run(channel.message({"to": "coder", "text": "hi"}))
    assert refused.is_error and "analyst_lead/link1" in refused.text and "analyst_lead/link2" in refused.text
    asyncio.run(channel.message({"to": "coder", "coder": "analyst_lead/link2", "text": "use the band table"}))
    asyncio.run(channel.message({"to": "analyst_lead/link1", "text": "add a test"}))
    assert second.driven == ["Brief for two", "[Message from analyst_lead] use the band table"]
    assert first.driven == ["Brief for one", "[Message from analyst_lead] add a test"]
    assert sent == ["analyst_lead/link2", "analyst_lead/link1"]
    second.drive_status, second.drive_failed = "stopped", False
    second.has_unread_result = lambda: True
    notice = coder_event(SimpleNamespace(pipeline=a.pipeline))
    assert "(address analyst_lead/link2)" in notice


def test_a_turns_links_are_named_by_brief_as_they_opened_and_closed(tmp_path, monkeypatch):
    """A crash mid-turn rebuilds the chain from the turn's own lines (``recorded_links``): with
    ``spec2`` waiting on ``spec1`` and ``spec3`` open beside it, the opened links are spec1 and spec3
    (not the first two filed), and a link closed is named by its brief whatever the order."""
    from auto_research.units.pipeline import recorded_links

    _, (a, _b), ledger = _holders(tmp_path, monkeypatch)
    built: list = []
    chain = _chain(a, built)
    rows = [{"event": "unit.turn.start", "actor": "analyst_lead", "data": {"turn": "t1"}}]
    asyncio.run(execute_author_chain(chain, _links("one", "two", "three", depends={"two": "spec1"})))
    asyncio.run(chain.advance(built[1][2]))  # spec3's link ends first
    rows = [{**r, "sequence": i + 1} for i, r in enumerate(rows + ledger.rows)]
    opened, closed = recorded_links(rows, "analyst_lead", "t1")
    assert opened == ["spec1", "spec3"] and closed == ["spec3"]


def test_a_spawned_holder_records_its_groups_and_a_closed_session_closes_nothing(tmp_path, monkeypatch):
    """A spawned holder (named by its parent, row 6a N) records each group under its name; advancing
    past a session no longer open closes no other group."""
    from auto_research.units import load_definitions

    table, (a, _b), _ = _holders(tmp_path, monkeypatch)
    table.spawn("analyst_lead", coordinator_definition(), call="c9", name="judge")
    a.agent_key = "judge"
    built: list = []
    chain = _chain(a, built)
    asyncio.run(execute_author_chain(chain, _links("one", "two")))
    assert set(chain.groups) == {"judge/link1", "judge/link2"}
    assert table.instances["judge/link1"].parent == "judge"
    gone = built[0][2]
    asyncio.run(chain.advance(gone))
    asyncio.run(chain.advance(gone))  # its group is closed already: nothing else closes
    assert set(chain.groups) == {"judge/link2"}


# ── two groups in parallel, landing through the merge queue (slow) ─────────────────────────


_SECOND = "band_sums"


def _second_edit(message: str, worktree: Path) -> dict[str, str | None]:
    """The second link's coder: the oracle's new tool under another name, its manifest entry placed
    first in the manifest (apart from the first link's, so the landing re-applies it cleanly)."""
    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers as d

    manifest = worktree / "demo_utils" / "skills" / "__init__.py"
    text = manifest.read_text(encoding="utf-8")
    head, rest = text.split("{\n", 1)
    entry = (d._NEW_TOOL_ENTRY % fixture.TOOLKIT_NAME).replace("band_totals", _SECOND).replace(
        "demo_utils.lib.demo_totals", "demo_utils.lib.demo_sums")
    return {
        "demo_utils/lib/demo_sums.py": (d._NEW_TOOL_LIB % "high_counts").replace("band_totals", _SECOND),
        "demo_utils/skills/__init__.py": head + "{\n" + entry + rest,
        "demo_utils/tests/test_demo_sums.py": d._NEW_TOOL_TEST.replace("band_totals", _SECOND).replace(
            "demo_utils.lib.demo_totals", "demo_utils.lib.demo_sums"),
    }


@pytest.mark.slow  # the real CI pipeline (jailed tests) on two sessions, and two landings
def test_a_chain_of_two_independent_links_runs_two_groups_that_land_in_order(tmp_path):
    """The lead's one ``author_chain`` of two independent links opens two groups at once, each a
    session in its own worktree with its own coder (scripted); each passes the real CI pipeline and
    the scripted co-lead; the first lands, the second lands after it through the merge queue (its
    base moved, so its CI runs again on the new head, and its unchanged patch is not reviewed again).
    Two credits spent, two commits on the authoring branch in landing order, the root checkout only
    fast-forwarded."""
    from tests.invariants import drivers as d

    tool, arguments = d.brief_step()
    second = {**arguments["links"][0], "proposed_tool_name": _SECOND}
    seen: dict = {}

    def coder(message: str, worktree: Path) -> dict:
        return _second_edit(message, worktree) if _SECOND in message else d.coder_edit()(message, worktree)

    async def go():
        async with d.open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1,
                                                                "tool_author_cap": 3}) as run:
            def both_open(_sent):
                seen["open"] = sorted(run.control.authoring_sessions)
                seen["worktrees"] = {Path(s.worktree) for s in run.control.authoring_sessions.values()}
                return d.submit_step()[0], {"coder": "analyst_lead/c1_0"}

            lead = await run.turn(
                "lead",
                [(tool, {**arguments, "links": [*arguments["links"], second]}), both_open,
                 (d.submit_step()[0], {"coder": "analyst_lead/c1_0.2"}),
                 *run.file_script("lead")],
                coder=[coder, coder], colead=[*d.review_script(True), *d.review_script(True)],
                compactor=["The coder added the first tool.", "The coder added the second tool."],
            )
            return lead, run.toolkit_root, run.spawner.run, run.ledger_events(), len(run.colead_calls())

    lead, root, table, events, colead_calls = asyncio.run(go())
    assert lead.filed, [(r.name, r.text) for r in lead.tool_results]
    assert seen["open"] == ["analyst_lead/c1_0", "analyst_lead/c1_0.2"], "two groups ran at once"
    assert len(seen["worktrees"]) == 2 and root not in seen["worktrees"]
    submits = lead.results_named("submit_for_review")
    assert len(submits) == 2 and all("COMMITTED" in r.text for r in submits), [r.text for r in submits]
    from tests.fixtures.toolkit import git

    # Landed in order: the first on its base, the second re-applied onto the head the first left,
    # its CI run again there and the co-lead's verdict carried (an unchanged patch id).
    landed = [e["data"] for e in events if e["event"] == "pipeline.land"]
    assert len(landed) == 2 and landed[1]["base"] == landed[0]["sha"]
    log = git(root, "log", "--format=%H", "-2").split("\n")[:2]
    assert log == [landed[1]["sha"], landed[0]["sha"]], "the root checkout fast-forwarded to each landing"
    rebased = [e["data"] for e in events if e["event"] == "pipeline.land.rebased"]
    assert len(rebased) == 1 and rebased[0]["to"] == landed[0]["sha"] and not rebased[0]["conflicts"]
    assert len([e for e in events if e["event"] == "review.carried"]) == 1
    assert colead_calls == 4, "two reviews of two calls each, none again at the landing"
    gates = [e for e in events if e["event"] == "gate.start"]
    assert len(gates) == 3, "each submission's CI, and the second's again on the moved base"
    assert (root / "demo_utils" / "lib" / "demo_totals.py").exists()
    assert (root / "demo_utils" / "lib" / "demo_sums.py").exists()
    assert table.queue(lead_target()).left() == 1
    assert {n for n, i in table.instances.items() if i.kind == "group"} == {
        "analyst_lead/c1_0", "analyst_lead/c1_0.2"}


def lead_target() -> str:
    """The toolkit the oracle's lead seat's grant names."""
    from tests.fixtures import toolkit as fixture

    return fixture.TOOLKIT_NAME
