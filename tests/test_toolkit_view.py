"""The pinned toolkit view (Phase 3 step 6, row K7; CLAUDE.md §9.7 Kind B, ruling Q1 2026-11-28).

Quick: a view holds a commit's tracked files and is shared; its owners' marks are dropped at a run's
end and for owners no longer running, and a view nobody holds is deleted; a registry pinned at a
commit reads that commit's manifests while the checkout moves, and an unpinned one re-reads a moved
checkout on ``refresh``; the jail binds a view at its checkout's own path; a unit's toolkit view is
restored from its ledger lines; the coding session's coder refresh onto a moved tip, clean and in
conflict, and a coder turn that ends without a submission read as idle (production's session and
holder tools, the coder process scripted).

Slow: a REPL in its jail reads the toolkit at its pinned commit while the checkout moves (its calls
run that commit's code and stamp it), keeps the pin across a restart, and moves only by ``move_to``.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from auto_research import toolkit_contract
from tests.fixtures import toolkit as fixture
from tests.test_merge_queue import kit  # noqa: F401 — the merge queue's toolkit fixture
from tests.test_toolkits_per_unit import BETA, BETA_PKG, _contract, _entry, build_mini, configure  # noqa: F401


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    return tmp_path / "runtime"


def _repo(root: Path) -> list[str]:
    """A checkout with two commits of ``mod.py`` (``A`` then ``B``) and an untracked file; the SHAs."""
    root.mkdir(parents=True)
    (root / "mod.py").write_text("VALUE = 'A'\n", encoding="utf-8")
    fixture.commit_root(root)
    first = fixture.git(root, "rev-parse", "HEAD").strip()
    (root / "mod.py").write_text("VALUE = 'B'\n", encoding="utf-8")
    (root / "new.py").write_text("NEW = True\n", encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-qm", "B")
    (root / "scratch.txt").write_text("untracked\n", encoding="utf-8")
    return [first, fixture.git(root, "rev-parse", "HEAD").strip()]


# ── quick: the views and their owners ───────────────────────────────────────────────────────────


def test_a_view_holds_the_commits_tracked_files_and_is_shared(tmp_path, runtime):
    from auto_research.sandbox.toolkit_view import toolkit_view, view_path

    first, second = _repo(tmp_path / "kit")
    old = toolkit_view(tmp_path / "kit", first, owner="r1")
    assert old == view_path(tmp_path / "kit", first) and old.is_relative_to(runtime / "toolkit_views")
    assert (old / "mod.py").read_text() == "VALUE = 'A'\n"
    assert not (old / "new.py").exists() and not (old / "scratch.txt").exists() and not (old / ".git").exists()
    new = toolkit_view(tmp_path / "kit", second, owner="r2")
    assert (new / "mod.py").read_text() == "VALUE = 'B'\n" and (new / "new.py").exists()
    assert toolkit_view(tmp_path / "kit", first, owner="r2") == old  # shared, made once
    assert sorted(p.name for p in (old.parent / f"{first}.pins").iterdir()) == ["r1", "r2"]
    with pytest.raises(RuntimeError, match="cannot export commit"):
        toolkit_view(tmp_path / "kit", "0" * 40, owner="r1")


def test_a_runs_end_and_a_launch_delete_the_views_no_running_owner_holds(tmp_path, runtime):
    from auto_research.sandbox.toolkit_view import prune_views, release_views, toolkit_view

    first, second = _repo(tmp_path / "kit")
    held = toolkit_view(tmp_path / "kit", first, owner="r1")
    toolkit_view(tmp_path / "kit", first, owner="r2")
    alone = toolkit_view(tmp_path / "kit", second, owner="r1")
    assert release_views("r1") == [alone]  # r2 still holds the first view
    assert held.is_dir() and not alone.exists() and not (alone.parent / f"{second}.pins").exists()
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    other = toolkit_view(tmp_path / "kit", second, owner=f"pid-{gone.pid}")  # a process that exited
    mine = toolkit_view(tmp_path / "kit", second, owner=f"pid-{os.getpid()}")
    assert mine == other
    # At a launch: r2 is a run no longer running; this process is alive, the exited one is not.
    assert prune_views(lambda run: run == "r2") == [held]
    assert not held.exists() and mine.is_dir()
    assert sorted(p.name for p in (mine.parent / f"{second}.pins").iterdir()) == [f"pid-{os.getpid()}"]


def test_a_pinned_registry_reads_its_commit_and_an_unpinned_one_follows_the_checkout(tmp_path, runtime, configure):
    from auto_research.sandbox.registry import ToolkitRegistry

    root = build_mini(tmp_path / "beta")
    configure(_contract(BETA, root, BETA_PKG, "beta"))
    contract = toolkit_contract.toolkit_named(BETA)
    first = fixture.git(root, "rev-parse", "HEAD").strip()
    pinned, follows = ToolkitRegistry(contract), ToolkitRegistry(contract)
    assert pinned.pin({BETA: first}) == [BETA] and pinned.pin({BETA: first}) == []
    follows.load()
    manifest = root / BETA_PKG / "skills" / "__init__.py"
    manifest.write_text("TOOL_MANIFEST: dict = {\n" + _entry(BETA, BETA_PKG, "count_words")
                        + _entry(BETA, BETA_PKG, "count_lines", "count_lines") + "}\n", encoding="utf-8")
    fixture.git(root, "commit", "-qam", "count_lines")
    second = fixture.git(root, "rev-parse", "HEAD").strip()
    added = f"{BETA}.{BETA_PKG}.count_lines"
    pinned.reload()
    assert added not in pinned.list_tools() and pinned.pinned == {BETA: first}  # its commit, not the checkout
    assert not pinned.refresh()  # a pinned registry moves only by pin
    assert added not in follows.list_tools() and follows.refresh() and added in follows.list_tools()
    assert not follows.refresh()  # nothing moved since
    assert pinned.pin({BETA: second}) == [BETA] and added in pinned.list_tools()
    with pytest.raises(ValueError, match="serves beta_toolkit, not gamma"):
        pinned.pin({"gamma": second})


def test_the_jail_binds_a_view_at_its_checkouts_own_path(tmp_path, runtime):
    from auto_research.sandbox import jail
    from auto_research.sandbox.toolkit_view import toolkit_view

    if not jail.bwrap_path():
        pytest.skip("no bwrap here")
    first, _ = _repo(tmp_path / "kit")
    view = toolkit_view(tmp_path / "kit", first, owner="r1")
    inner = tmp_path / "kit" / "work"  # a write folder inside the checkout (a test's), untracked
    inner.mkdir()
    policy = jail.unit_policy(kind="repl", read=(), write=(str(inner),), toolkits=(str(tmp_path / "kit"),),
                              tmp=tmp_path / "t", home=tmp_path / "h", views={str(tmp_path / "kit"): view})
    argv = jail.jail_argv(policy)
    root = str((tmp_path / "kit").resolve())
    i = argv.index(root)
    assert argv[i - 2:i + 1] == ["--ro-bind", str(view.resolve()), root]
    assert argv.index(str(inner.resolve())) > i  # the writable folder lands on top of the view
    assert (view / "work").is_dir()  # its mount point, made in the view
    plain = jail.unit_policy(kind="repl", read=(), toolkits=(str(tmp_path / "kit"),), tmp=tmp_path / "t",
                             home=tmp_path / "h")
    plain_argv = jail.jail_argv(plain)
    j = plain_argv.index(root)
    assert plain_argv[j - 1:j + 2] == ["--ro-bind", root, root]


def test_a_resumed_unit_reads_each_toolkit_at_the_commit_its_last_turn_read(tmp_path, runtime, configure):
    """``Unit.restore`` (rows K7, T1): per toolkit the unit runs, the latest of its turn starts'
    ``toolkits`` entry and its ``unit.toolkit.view`` line for that toolkit; both views restored, each
    REPL and the registry pinned at its own commit."""
    from auto_research.agents.roles import AnalystAgent
    from auto_research.sandbox.registry import ToolkitRegistry

    gamma = "gamma_toolkit"
    beta_root = build_mini(tmp_path / "beta")
    gamma_root = build_mini(tmp_path / "gamma", toolkit=gamma, package="gamma_utils", env="gamma")
    configure(_contract(BETA, beta_root, BETA_PKG, "beta"), _contract(gamma, gamma_root, "gamma_utils", "gamma"))

    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox
    from tests.fixtures.reach import own_folder

    def repl(root, name, **others):  # never started: a restore pins, and each REPL starts at its call
        return PersistentSandbox(root, tmp_path / "wd", environment=Environment(name="host", prefix=Path(sys.prefix)),
                                 reach=own_folder(tmp_path / "wd"), view_owner="r1", toolkit=name, **others)

    sandbox = repl(beta_root, BETA, other_toolkits={gamma: repl(gamma_root, gamma)})
    worker = AnalystAgent.__new__(AnalystAgent)
    worker.__dict__.update(agent_key="analyst_worker_0", role="analyst_worker", sandbox=sandbox,
                           registry=ToolkitRegistry(toolkit_contract.toolkits()))

    def later(root):
        first = fixture.git(root, "rev-parse", "HEAD").strip()
        (root / "NOTES.md").write_text("a later commit\n", encoding="utf-8")
        fixture.git(root, "add", "-A")
        fixture.git(root, "commit", "-qm", "later")
        return first, fixture.git(root, "rev-parse", "HEAD").strip()

    (b1, b2), (g1, g2) = later(beta_root), later(gamma_root)
    rows = [{"actor": "analyst_worker_0", "event": "unit.turn.start", "data": {"toolkits": {BETA: b1, gamma: g1}}},
            {"actor": "analyst_worker_1", "event": "unit.toolkit.view", "data": {"toolkit": BETA, "commit": b2}},
            {"actor": "analyst_worker_0", "event": "unit.toolkit.view", "data": {"toolkit": gamma, "commit": g2}}]
    worker._restore_toolkit_view(rows)
    assert worker.sandbox.pinned_commits == {BETA: b1, gamma: g2} == worker.registry.pinned
    worker._restore_toolkit_view(rows[:2])  # another unit's line is not its own
    assert worker.sandbox.pinned_commits == {BETA: b1, gamma: g1} == worker.registry.pinned
    # A recorded commit the checkout no longer holds: the resume goes on, that toolkit's pin left as it
    # was (none for a resumed process: its view follows the head at its start), the other restored.
    worker._restore_toolkit_view([{"actor": "analyst_worker_0", "event": "unit.turn.start",
                                   "data": {"toolkits": {BETA: "a" * 40, gamma: g2}}}])
    assert worker.sandbox.pinned_commits == {BETA: b1, gamma: g2} == worker.registry.pinned


GAMMA = "gamma_toolkit"


def _two_toolkit_unit(tmp_path, configure, *, first: str = BETA, stamp: bool = False):
    """``(worker, roots)``: a bare analyst running beta_toolkit and gamma_toolkit (``first`` its default),
    each with its REPL (never started; the default's holding the other's), one registry over both, a
    ledger of its own; ``roots`` by toolkit name. ``stamp``: beta also holds a package naming no
    environment (``tests.test_unit_toolkits.add_stamp_package``)."""
    from auto_research.agents.roles import AnalystAgent
    from auto_research.monitor import RunMonitor
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.units.definitions import definition_of
    from tests.fixtures.reach import own_folder
    from tests.test_toolkits_per_unit import WORKER_B

    roots = {BETA: build_mini(tmp_path / "beta"),
             GAMMA: build_mini(tmp_path / "gamma", toolkit=GAMMA, package="gamma_utils", env="gamma")}
    if stamp:
        from tests.test_unit_toolkits import add_stamp_package

        add_stamp_package(roots[BETA])
    second = GAMMA if first == BETA else BETA
    configure(_contract(BETA, roots[BETA], BETA_PKG, "beta"), _contract(GAMMA, roots[GAMMA], "gamma_utils", "gamma"),
              worker_b=[first, second])
    envs = {BETA: Environment(name="ar-beta", prefix=Path(sys.prefix)),
            GAMMA: Environment(name="ar-gamma", prefix=Path(sys.prefix))}

    def repl(name, **others):
        return PersistentSandbox(roots[name], tmp_path / "wd", environment=envs[name], reach=own_folder(tmp_path / "wd"),
                                 view_owner="r1", toolkit=name, environments=lambda: list(envs.values()), **others)

    worker = AnalystAgent.__new__(AnalystAgent)
    worker.__dict__.update(agent_key="analyst_worker_0", role="analyst_worker", model=None,
                           sandbox=repl(first, other_toolkits={second: repl(second)}),
                           registry=ToolkitRegistry(toolkit_contract.toolkits()), _definition=definition_of(WORKER_B),
                           monitor=RunMonitor(chatter=10, jsonl_path=tmp_path / "m.jsonl", run_id="r1"))
    return worker, roots


def test_a_holders_commit_moves_its_targets_view_alone_and_a_fresh_turn_every_toolkit_that_moved(
        tmp_path, runtime, configure):
    """``Unit.move_toolkit`` (rows K7, T1): a holder's commit (``toolkit=`` its target) moves that
    toolkit's REPL and registry view alone and returns its new commit; a fresh turn moves each toolkit
    whose checkout moved, one ``unit.toolkit.view`` line per toolkit."""
    import json

    worker, roots = _two_toolkit_unit(tmp_path, configure)
    assert asyncio.run(worker.move_toolkit(why="fresh_turn")) is None  # a first pin: nothing moved
    b1, g1 = (fixture.git(roots[name], "rev-parse", "HEAD").strip() for name in (BETA, GAMMA))
    assert worker.sandbox.pinned_commits == {BETA: b1, GAMMA: g1} == worker.registry.pinned
    for root in roots.values():
        (root / "NOTES.md").write_text("a later commit\n", encoding="utf-8")
        fixture.git(root, "add", "-A")
        fixture.git(root, "commit", "-qm", "later")
    b2, g2 = (fixture.git(roots[name], "rev-parse", "HEAD").strip() for name in (BETA, GAMMA))
    assert asyncio.run(worker.move_toolkit(why="commit", toolkit=GAMMA)) == g2
    assert worker.sandbox.pinned_commits == {BETA: b1, GAMMA: g2} == worker.registry.pinned
    assert asyncio.run(worker.move_toolkit(why="fresh_turn")) == b2  # the default's new commit
    assert worker.sandbox.pinned_commits == {BETA: b2, GAMMA: g2} == worker.registry.pinned
    lines = [json.loads(line)["data"] for line in (tmp_path / "m.jsonl").read_text().splitlines()
             if json.loads(line)["event"] == "unit.toolkit.view"]
    assert [(d["toolkit"], d["from"], d["commit"], d["why"]) for d in lines] == [
        (GAMMA, g1, g2, "commit"), (BETA, b1, b2, "fresh_turn")]


def test_a_package_naming_no_environment_is_tested_in_its_own_toolkits_default(tmp_path, runtime, configure):
    """``SandboxToolProvider`` (row T1, ruling D4): a tool of the unit's second toolkit runs in that
    toolkit's REPL; one whose package names no environment is tested in that toolkit's default
    environment, so naming it is no untested choice and naming the unit's default one is."""
    from auto_research.agents.react import SandboxToolProvider
    from auto_research.guard.receipts import Call, ToolEntry

    worker, _roots = _two_toolkit_unit(tmp_path, configure, first=GAMMA, stamp=True)
    provider = SandboxToolProvider(worker.registry, worker.sandbox)
    stamp, own = f"{BETA}.stamp_utils.stamp", f"{GAMMA}.gamma_utils.count_words"
    beta_repl = worker.sandbox.other_toolkits[BETA]
    assert provider._toolkit_repl(stamp) == (BETA, beta_repl)
    assert provider._toolkit_repl(own) == (None, worker.sandbox)

    def route(kind, args):
        environment, error, untested = asyncio.run(provider._route_environment(kind, args, {}))
        return (environment.name if environment is not None else None), error, untested

    assert route(stamp, {}) == (None, None, False)  # beta's REPL in its own default
    assert route(stamp, {"env": "ar-beta"}) == (None, None, False)
    assert route(stamp, {"env": "ar-gamma"}) == ("ar-gamma", None, True)
    assert route(own, {}) == (None, None, False)
    assert route(own, {"env": "ar-beta"}) == ("ar-beta", None, True)

    # The call goes to beta's REPL, and the result's stamps name that REPL's.
    calls = []

    async def ran(module, fn, args, *, timeout_s=None, environment=None):
        calls.append((module, fn, environment))
        beta_repl.call_environment, beta_repl.call_stamp, beta_repl.call_commit = beta_repl.environment, "fp", "c" * 40
        return {"exit_code": 0, "stdout": "ok"}

    async def started():  # beta's REPL process stands in (its start: row O1-fix, T1-F5)
        calls.append("start")

    beta_repl.call_tool, beta_repl.start_for_unit = ran, started
    spec = worker.registry.spec(stamp)
    call = Call(entry=ToolEntry(producer=stamp, module=spec["module"], fn=spec["fn"]), call_id="c1", context={},
                args={"path": "x"}, sent={"path": "x"})
    # A call routed to another environment runs in beta's pool alone: beta's default REPL is not started.
    gamma_env = worker.sandbox.other_toolkits[BETA].environments()[-1]
    routed = Call(entry=call.entry, call_id="c0", context={}, args={"path": "x"}, sent={"path": "x"}, route=gamma_env)
    assert gamma_env.name == "ar-gamma" and asyncio.run(provider.run(routed)) == {"exit_code": 0, "stdout": "ok"}
    assert calls == [("stamp_utils.lib.words", "stamp", gamma_env)]
    calls.clear()
    assert asyncio.run(provider.run(call)) == {"exit_code": 0, "stdout": "ok"}
    assert calls == ["start", ("stamp_utils.lib.words", "stamp", None)]
    assert (worker.sandbox.call_environment.name, worker.sandbox.call_stamp, worker.sandbox.call_commit) == (
        "ar-beta", "fp", "c" * 40)


def _later_commit(root: Path, manifest: str | None = None) -> str:
    """A commit on the checkout at ``root`` (``manifest``: its package's new ``TOOL_MANIFEST`` body); its SHA."""
    if manifest is not None:
        package = next(p for p in root.iterdir() if p.name.endswith("_utils"))
        (package / "skills" / "__init__.py").write_text("TOOL_MANIFEST: dict = {\n" + manifest + "}\n",
                                                        encoding="utf-8")
    notes = root / "NOTES.md"
    notes.write_text((notes.read_text(encoding="utf-8") if notes.exists() else "") + "a later commit\n",
                     encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "later")
    return fixture.git(root, "rev-parse", "HEAD").strip()


def test_a_holders_commit_names_the_repl_that_moved_and_says_restarted_only_for_a_running_one(
        tmp_path, runtime, configure):
    """Row O1-fix (main's ruling on T1's F7): the holder's answer at a commit names its target's REPL; that
    REPL restarted (its variables gone) only when it was running; one never started takes the commit at
    its first call (the holder's other REPLs are untouched)."""
    from auto_research.schemas.unit import Grant
    from auto_research.units.pipeline import Chain

    worker, roots = _two_toolkit_unit(tmp_path, configure)
    worker._definition = worker._definition.model_copy(update={"grant": Grant(author_tools=(GAMMA,))})
    asyncio.run(worker.move_toolkit(why="fresh_turn"))  # the first pin
    head = _later_commit(roots[GAMMA])
    said = asyncio.run(Chain(lead=worker)._reload_holder())
    assert said == (f"Your toolkit {GAMMA} now reads at {head[:10]}: the tool is declared to you and callable in "
                    f"this turn. Your {GAMMA} REPL starts on it at its first call."), said
    restarted = []

    async def restart():  # the REPL process stands in: a running one restarts on the commit
        restarted.append(worker.sandbox.other_toolkits[GAMMA].pinned_commit)

    gamma = worker.sandbox.other_toolkits[GAMMA]
    gamma.restart, gamma._proc, gamma._alive = restart, type("Running", (), {"returncode": None})(), True
    head = _later_commit(roots[GAMMA])
    said = asyncio.run(Chain(lead=worker)._reload_holder())
    assert restarted == [head]
    assert said.endswith(f"Your {GAMMA} REPL restarted on it, so its earlier variables are gone."), said
    # A REPL whose start failed for good (T1-F5): the tool is declared, and a unit running gamma calls it.
    gamma._alive, gamma.start_failure = False, "the gamma_toolkit REPL could not start (OSError: no)"
    head = _later_commit(roots[GAMMA])
    said = asyncio.run(Chain(lead=worker)._reload_holder())
    assert said == (f"Your toolkit {GAMMA} now reads at {head[:10]}: the tool is declared to you. Your {GAMMA} REPL "
                    f"could not start (the gamma_toolkit REPL could not start (OSError: no)); brief a unit running "
                    f"{GAMMA} to call it."), said


def test_a_moved_toolkits_load_error_lists_its_own_problems_never_another_toolkits(tmp_path, runtime, configure):
    """Row O1-fix (main's ruling on T1's F8): ``analyst.toolkit.load_error`` at a move lists only what the
    toolkits that moved leave unserved: a problem standing in an unmoved toolkit is not said again."""
    import json

    worker, roots = _two_toolkit_unit(tmp_path, configure)
    kindless = _entry(BETA, BETA_PKG, "count_bad").replace('"kind": "path", ', "")
    _later_commit(roots[BETA], _entry(BETA, BETA_PKG, "count_words") + kindless)  # beta: a standing problem
    asyncio.run(worker.move_toolkit(why="fresh_turn"))  # the first pin
    _later_commit(roots[GAMMA])
    assert asyncio.run(worker.move_toolkit(why="commit", toolkit=GAMMA)) is not None

    def said() -> list[dict]:
        return [json.loads(line) for line in (tmp_path / "m.jsonl").read_text().splitlines()
                if json.loads(line)["event"] == "analyst.toolkit.load_error"]

    assert said() == [], "gamma moved clean; beta's standing problem is not gamma's"
    gamma_bad = _entry(GAMMA, "gamma_utils", "gamma_bad").replace('"kind": "path", ', "")
    _later_commit(roots[GAMMA], _entry(GAMMA, "gamma_utils", "count_words") + gamma_bad)
    asyncio.run(worker.move_toolkit(why="commit", toolkit=GAMMA))
    (line,) = said()
    problems = line["data"]["manifest_errors"]
    assert any("gamma_bad" in p for p in problems) and not any("count_bad" in p for p in problems), problems
    assert line["summary"].startswith(f"{GAMMA} at "), line["summary"]


def test_a_default_repl_that_never_ran_and_cannot_start_fails_each_turn_start_without_starting_again(
        tmp_path, runtime, configure, monkeypatch):
    """Row O1-fix (main's ruling on T1's F5): the default toolkit's REPL starts at the unit's first turn
    (``Unit._start_processes``); a start that fails before it ever ran raises ``ReplStartFailed`` (the
    turn's recorded failure), and the unit keeps it: a later turn's start raises it again and starts
    nothing (here its environment is a human one with no activation, which a REPL refuses to start in)."""
    from auto_research.sandbox.persistent import PersistentSandbox, ReplStartFailed

    worker, _roots = _two_toolkit_unit(tmp_path, configure)
    starts = []
    real = PersistentSandbox.start

    async def counted(self):
        starts.append(self.toolkit)
        return await real(self)

    monkeypatch.setattr(PersistentSandbox, "start", counted)
    for _ in range(2):
        with pytest.raises(ReplStartFailed, match=f"the {BETA} REPL could not start \\(ValueError: ar-beta has no "
                                                  "activation script"):
            asyncio.run(worker._start_processes(None))
    assert starts == [BETA]


# ── quick: the coder's tree follows the toolkit at each turn's start (ruling 2026-11-29) ──────


def test_a_coder_turn_starts_on_its_tree_refreshed_onto_a_landing_and_a_conflict_costs_nothing(tmp_path, kit):
    """Two links on one toolkit: the first lands. The second link's next coder turn starts on its tree
    moved onto the new tip with its change re-applied (the landed tool there), told so first; a third
    link whose change conflicts finds the conflict marked and is told, spending no submission."""
    from tests.test_merge_queue import MANIFEST, _settle, _tip, open_session, submit, write_tool

    first = open_session(kit, tmp_path, "count_lines")
    write_tool(first.session.worktree, "count_lines", "count_lines", where="top")
    second = open_session(kit, tmp_path, "count_text")
    write_tool(second.session.worktree, "count_text", "count_words", where="bottom")
    third = open_session(kit, tmp_path, "count_chars")
    write_tool(third.session.worktree, "count_chars", "count_words", where="top")
    assert "COMMITTED count_lines" in submit(first).text
    tip = _tip(kit)

    def turn(seen):
        async def go():
            assert await seen.session.send("Carry on.") == "started"
            await _settle(seen.session)
            return seen.session.take_drive_result()
        return asyncio.run(go())

    text, error = turn(second)
    assert error is None and second.session._base_ref == tip
    tree = second.session.worktree
    manifest = (tree / MANIFEST).read_text(encoding="utf-8")
    assert "count_lines" in manifest and "count_text" in manifest and "<<<<<<<" not in manifest
    told = second.coder.instructions[-1]
    assert told.startswith(f"The authoring branch moved to {tip[:10]} since your last turn") and "cleanly" in told
    assert told.endswith("Carry on.")
    # The third link's entry sits where the first one's landed: a conflict, marked, at no cost.
    text, error = turn(third)
    told = third.coder.instructions[-1]
    assert error is None and "hold conflict markers" in told and MANIFEST in told
    assert "No credit or review submission is spent" in told
    assert third.session.submits_used == 0 and third.session._base_ref == tip
    assert "<<<<<<<" in (third.session.worktree / MANIFEST).read_text(encoding="utf-8")
    for seen in (first, second, third):
        asyncio.run(seen.session.aclose())


def test_a_coder_turn_ending_without_a_submission_reads_as_idle_and_a_later_message_wakes_it(tmp_path, kit):
    """The holder pauses a group by message (ruling 2026-11-29): the coder's turn ends, nothing is
    submitted; the holder's wait reads it as stopped, no error, the link still open; a later message
    starts its next turn."""
    from auto_research.agents.react import execute_wait_coder
    from tests.test_merge_queue import _settle, open_session

    seen = open_session(kit, tmp_path, "count_lines")

    async def go():
        session = seen.session
        assert await session.send("Wait until I release you: end your turn now.") == "started"
        waited = await execute_wait_coder(session, {"timeout_s": 30})
        idle = await execute_wait_coder(session, {"timeout_s": 1})
        status = session.drive_status
        woken = await session.send("Released: carry on.")
        await _settle(session)
        return waited, idle, status, woken

    waited, idle, status, woken = asyncio.run(go())
    assert not waited.is_error and "It has stopped" in waited.text, waited.text
    assert not idle.is_error and "The coder is not working" in idle.text, idle.text
    assert status == "stopped" and seen.session.submits_used == 0 and not seen.session._closed
    assert woken == "started" and seen.coder.instructions[-1].endswith("Released: carry on.")
    asyncio.run(seen.session.aclose())


# ── slow: a REPL in its jail reads its pinned commit ─────────────────────────────────────────────


@pytest.mark.slow
def test_a_repl_runs_and_stamps_its_pinned_commit_while_the_checkout_moves(tmp_path, runtime):
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox
    from tests.fixtures.reach import own_folder

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    root = tmp_path / "kit"
    root.mkdir()
    (root / "mod.py").write_text("def value():\n    return {'stdout': 'A'}\n", encoding="utf-8")
    (root / "env.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    fixture.commit_root(root)
    first = fixture.git(root, "rev-parse", "HEAD").strip()
    env = Environment(name="host", prefix=Path(sys.prefix), activate=root / "env.sh", boot=None)

    async def go():
        sb = PersistentSandbox(toolkit_root=root, workdir=tmp_path / "wd", environment=env,
                               reach=own_folder(tmp_path / "wd", read=(sys.prefix,)), view_owner="r1")
        await sb.start()
        before = await sb.call_tool("mod", "value", {})
        # A landing moves the checkout: a changed module and a new one.
        (root / "mod.py").write_text("def value():\n    return {'stdout': 'B'}\n", encoding="utf-8")
        (root / "late.py").write_text("def value():\n    return {'stdout': 'late'}\n", encoding="utf-8")
        fixture.git(root, "add", "-A")
        fixture.git(root, "-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-qm", "B")
        late = await sb.call_tool("late", "value", {})  # first imported after the landing
        stamped = sb.call_commit
        await sb._restart_own()  # a failure's restart keeps the pin
        again = await sb.call_tool("mod", "value", {})
        kept = sb.call_commit
        second = fixture.git(root, "rev-parse", "HEAD").strip()
        moved = await sb.move_to(second)
        after = await sb.call_tool("mod", "value", {})
        await sb.shutdown()
        return before, late, stamped, again, kept, moved, after, sb.call_commit, second

    before, late, stamped, again, kept, moved, after, now, second = asyncio.run(go())
    assert before["stdout"] == "A" and late["exit_code"] != 0  # the landed module is not in its view
    assert stamped == first and again["stdout"] == "A" and kept == first
    assert moved and after["stdout"] == "B" and now == second


@pytest.mark.slow
def test_every_toolkits_repl_ends_with_the_units_abort_kill_and_shutdown(tmp_path, runtime):
    """Row T1 (review F2): a unit's other toolkits' REPLs, and their pools, are its processes too: the
    default REPL's ``abort`` (a ``/stop``'s aborter), ``kill_now`` (the interrupt) and ``shutdown`` (the
    teardown) end each of them; a call of the other toolkit runs in its own REPL on its own commit."""
    import dataclasses

    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox
    from tests.fixtures.reach import own_folder

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    roots = {}
    for name in ("kit_a", "kit_b"):
        root = roots[name] = tmp_path / name
        root.mkdir()
        (root / f"{name}_mod.py").write_text(f"def value():\n    return {{'stdout': '{name}'}}\n", encoding="utf-8")
        (root / "env.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        fixture.commit_root(root)
    env = Environment(name="host", prefix=Path(sys.prefix), activate=roots["kit_a"] / "env.sh", boot=None)
    pooled = dataclasses.replace(env, name="host-pool")
    reach = own_folder(tmp_path / "wd", read=(sys.prefix,))

    def unit():
        other = PersistentSandbox(roots["kit_b"], tmp_path / "wd", environment=env, reach=reach, view_owner="r1",
                                  label="repl-kit_b", toolkit="kit_b")
        return PersistentSandbox(roots["kit_a"], tmp_path / "wd", environment=env, reach=reach, view_owner="r1",
                                 toolkit="kit_a", other_toolkits={"kit_b": other}), other

    async def started():
        sb, other = unit()
        await sb.start()
        ran = await sb.call_tool("kit_b_mod", "value", {}, toolkit="kit_b")
        assert ran["stdout"] == "kit_b" and sb.call_commit == fixture.git(roots["kit_b"], "rev-parse", "HEAD").strip()
        await sb.call_tool("kit_b_mod", "value", {}, toolkit="kit_b", environment=pooled)  # its pool's REPL
        procs = [sb._proc, other._proc, other._pool["host-pool"]._proc]
        assert all(proc.returncode is None for proc in procs)
        return sb, procs

    async def ended(how):
        sb, procs = await started()
        await getattr(sb, how)()
        for proc in procs:
            await asyncio.wait_for(proc.wait(), timeout=10)
        await sb.shutdown()
        return [proc.returncode is not None for proc in procs]

    for how in ("abort", "kill_now", "shutdown"):
        assert asyncio.run(ended(how)) == [True, True, True], how


def test_the_runs_end_releases_its_views_and_a_launch_prunes_its_own_dead_ones(tmp_path, runtime):
    """Production's sites (``graph.runtime``): ``end_run`` drops the run's marks and deletes what nobody
    holds; ``_prune_dead_views`` at a launch drops the marks of the launching run's own earlier process
    (a resume) and of runs no longer running, keeping a run it cannot judge."""
    from types import SimpleNamespace

    from auto_research.graph.runtime import _prune_dead_views, end_run
    from auto_research.monitor import RunMonitor
    from auto_research.run_control import RunControl
    from auto_research.sandbox.toolkit_view import toolkit_view

    first, second = _repo(tmp_path / "kit")
    mine = toolkit_view(tmp_path / "kit", first, owner="run-a")
    unknown = toolkit_view(tmp_path / "kit", second, owner="run-elsewhere")  # no process record here

    async def revoke():
        return None

    monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="run-a")
    asyncio.run(end_run(RunControl(), sandboxes=[], mcp_client=None, launch=SimpleNamespace(revoke=revoke),
                        human_handler=None, monitor=monitor))
    assert not mine.exists() and unknown.is_dir()
    again = toolkit_view(tmp_path / "kit", first, owner="run-b")  # run-b died; it resumes now
    assert _prune_dead_views("run-b") == [again] and unknown.is_dir()


# ── quick: the notices a unit is told, and where ────────────────────────────────────────────────


def test_a_notice_posted_between_a_turns_read_and_its_start_is_told_at_the_next_fresh_turn(tmp_path):
    """``Unit.landing_notices`` reads past what the unit's last fresh turn start says it was told
    (``notices_through``), so a notice landing between that read and that start is not lost; a resumed
    turn's start moves nothing; a notice of another toolkit or of its own chain is never told."""
    from auto_research.agents.roles import AnalystAgent
    from auto_research.monitor import RunMonitor
    from auto_research.units.definitions import definition_of
    from auto_research.units.pipeline import CHAIN_NOTICE
    from auto_research.units.unit import TURN_START

    monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="r1")
    worker = AnalystAgent.__new__(AnalystAgent)
    worker.__dict__.update(agent_key="analyst_worker_0", role="analyst_worker", monitor=monitor,
                           _definition=definition_of("analyst"))

    async def line(event, actor, **data):
        await monitor.record("analyst", event, level=4, summary=event, actor=actor, data=data)

    async def go():
        told = [worker.landing_notices()]  # its first fresh turn: no notice written yet
        await line(CHAIN_NOTICE, "analyst_lead", toolkit="research_toolkit", holder="analyst_lead", text="N1")
        await line(TURN_START, "analyst_worker_0", action="analyze", notices_through=worker._notices_through)
        await line(CHAIN_NOTICE, "analyst_lead", toolkit="other_toolkit", holder="analyst_lead", text="other")
        await line(CHAIN_NOTICE, "analyst_worker_0", toolkit="research_toolkit", holder="analyst_worker_0",
                   text="mine")
        await line(TURN_START, "analyst_worker_0", action="resume")  # a kept turn resumed: no fresh turn
        told.append(await worker.take_toolkit(notices=False))  # a job's answer (ruling R5) takes none
        await line(TURN_START, "analyst_worker_0", action="job")  # and its start moves no cursor
        told.append(worker.landing_notices())
        await line(TURN_START, "analyst_worker_0", action="analyze", notices_through=worker._notices_through)
        told.append(worker.landing_notices())
        return told

    assert asyncio.run(go()) == [[], [], ["N1"], []]


def test_a_units_first_fresh_turn_is_told_every_notice_since_it_opened_and_none_from_before(tmp_path):
    """Main's ruling 2026-11-30 (LV6: a starting worker idle until a peer's landing was marked told
    through the notice and shown nothing): with no earlier fresh turn, ``Unit.landing_notices`` tells
    every notice written after the unit's own first ``unit.spawn`` line, never one from before it."""
    from auto_research.agents.roles import AnalystAgent
    from auto_research.monitor import RunMonitor
    from auto_research.units.definitions import definition_of
    from auto_research.units.pipeline import CHAIN_NOTICE

    monitor = RunMonitor(chatter=10, jsonl_path=tmp_path / "monitor.jsonl", run_id="r1")

    def unit(name):
        worker = AnalystAgent.__new__(AnalystAgent)
        worker.__dict__.update(agent_key=name, role="analyst_worker", monitor=monitor,
                               _definition=definition_of("analyst"))
        return worker

    async def notice(text):
        await monitor.record("analyst", CHAIN_NOTICE, level=4, summary=text, actor="analyst_lead",
                             data={"toolkit": "research_toolkit", "holder": "analyst_lead", "text": text})

    async def go():
        await monitor.open_instance("analyst_worker_1", definition="analyst")  # a starting unit
        await notice("N1")
        await monitor.open_instance("analyst_lead/call_1", definition="analyst",
                                    parent="analyst_lead", call="call_1")  # a child spawned after N1
        await notice("N2")
        starting, child = unit("analyst_worker_1"), unit("analyst_lead/call_1")
        return starting.landing_notices(), starting._notices_through, child.landing_notices()

    told, through, child = asyncio.run(go())
    assert told == ["N1", "N2"] and child == ["N2"]
    # The mark its turn start records reaches the last notice it was shown, and no further.
    import json

    rows = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    assert through == max(r["sequence"] for r in rows if r["event"] == CHAIN_NOTICE)


def test_a_starting_units_first_turn_from_a_brief_shows_the_notice_its_start_marks_told(tmp_path):
    """LV6 (2026-11-30) through production: the seats wired by ``wire_seats`` (the provider network
    scripted), a peer's chain notice on the run's ledger, then the lead's first fresh turn from a brief
    (``Unit.run_brief``). The ruled text is at the end of the first request the provider receives, and
    the turn's start line marks it told: the mark never runs past what the model was shown."""
    from auto_research.units.pipeline import CHAIN_NOTICE, chain_notice_text
    from tests.invariants.drivers import open_run

    async def go():
        async with open_run(tmp_path) as run:
            text = chain_notice_text("analyst_worker_0", ["tool_a", "tool_b"], ["tool_a"])
            await run.monitor.record("analyst", CHAIN_NOTICE, level=4, summary=text, actor="analyst_worker_0",
                                     data={"toolkit": toolkit_contract.toolkits()[0].name,
                                           "holder": "analyst_worker_0", "text": text})
            model = run._model("lead")
            mark = len(model.sent)
            model.load(run.file_script("lead"))
            await run.seats["lead"].run_brief("Judge the band ratios.", sender="human")
            return text, model.sent[mark:], run.ledger_events()

    text, sent, events = asyncio.run(go())
    assert sent and sent[0].messages[-1].content.endswith("\n\n" + text), sent[0].messages[-1].content[-400:]
    (notice,) = [e for e in events if e["event"] == CHAIN_NOTICE]
    (start,) = [e["data"] for e in events if e["event"] == "unit.turn.start" and e["data"].get("action") == "brief"]
    assert start["notices_through"] == notice["sequence"]


def test_the_notices_join_the_turns_own_message_list():
    """``_with_notices`` changes the turn's list in place (the lead's cycle shares it with its chain)."""
    from auto_research.models import ModelMessage
    from auto_research.units.unit import _with_notices

    messages = [ModelMessage(role="system", content="s"), ModelMessage(role="user", content="task")]
    assert _with_notices(messages, ["a", "b"]) is messages and messages[-1].content == "task\n\na\n\nb"
    assert _with_notices(messages, []) is messages and len(messages) == 2


def test_a_pin_made_while_a_prune_deletes_its_view_waits_for_the_lock_and_holds_a_whole_view(tmp_path, runtime,
                                                                                            monkeypatch):
    """Ruling R1: a launch's prune and another run's pin share the views' lock, so a view nobody held
    when the prune judged it, pinned while the prune deletes it, is made again and held, never handed
    over half deleted."""
    import shutil
    import threading

    from auto_research.sandbox import toolkit_view as views

    first, _ = _repo(tmp_path / "kit")
    path = views.toolkit_view(tmp_path / "kit", first, owner="dead-run")
    deleting, pinned = threading.Event(), []
    real = shutil.rmtree

    def slow_rmtree(target, *args, **kwargs):
        if Path(target) == path:
            deleting.set()  # the prune judged the view unheld and starts deleting it
            threading.Event().wait(0.5)  # a pin arriving now must wait for the lock
        return real(target, *args, **kwargs)

    monkeypatch.setattr(views.shutil, "rmtree", slow_rmtree)

    def pin():
        deleting.wait(10)
        pinned.append(views.toolkit_view(tmp_path / "kit", first, owner="live-run"))

    pinner = threading.Thread(target=pin)
    pinner.start()
    assert views.prune_views(lambda run: run == "dead-run") == [path]
    pinner.join(10)
    assert pinned == [path] and (path / "mod.py").read_text() == "VALUE = 'A'\n"
    assert [p.name for p in (path.parent / f"{first}.pins").iterdir()] == ["live-run"]
