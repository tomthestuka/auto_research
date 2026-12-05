"""A run killed and resumed end to end (Phase 3 step 5, row R2h; CLAUDE.md §9.7 Resume, §9.10 row 5).

Slow: the detached backend (``graph.detached.run_research_nohup``, production's launcher and its argv,
``--resume`` on a relaunch) runs production's CLI (``auto_research.__main__``) in its own process on the
fixture toolkit, through ``tests/resume_backend.py``, which fakes exactly: the provider network (a script
per model member, the oracle's ``ScriptedProvider`` beneath production's model handles), the
literature, web and PDF download networks, the person at the human channel, three groups of launch
checks (``member_media``, paid; ``human_channel``, a live ping of the person; the six ``store_*``
checks, as the fixture configuration declares no store; every other check runs), and the process's
death (SIGKILL right after a named ledger line is written). Each leg is one process; the next resumes
the same run from its ledger. Per kill point the test asserts, from the run's own ledger and the
provider's call log: the run goes on and finishes, no model call repeats a turn that had ended, a
continued turn keeps its count of model turns, each call in flight is answered as interrupted, a
child's report reaches its parent once and in the turn it was sent to, children are restored, a kill
inside the restore steps tells an asker once, a ``/stop``ped run resumes, and a finished run is refused
(its ``result.json`` kept).

Quick: the CLI keeps a finished run's ``result.json`` when its resume is refused; a resume of a run
whose process still runs is refused before anything is written; a resumed run's
start (``SeatRouter.restart``) goes on with a resume the run stopped in and wakes only an idle seat.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
QUESTION = "Tabulate the band ratios of the reduced product and state what they show."
#: Each role's members, named so the backend's scripted network answers each seat from its own script: the
#: analysts a parent spawns run on the role's first member (``w0``); the coordinating seat names ``lead``; a
#: spawn naming ``analyst/w1`` runs on its own script (row S5's grandchild).
MEMBERS = {"reviewer": ["rev"], "librarian_io": ["lib"], "analyst": ["w0", "lead", "w1"],
           # Every run holds the overseer (row ON); the backend approves each spawn on its script.
           "overseer": ["overseer"]}
#: The run's topology (``config/topology.yaml`` of the run's configuration): the default team, each seat
#: naming its member.
SEAT_MEMBERS = {"reviewer": "reviewer/rev", "librarian_io": "librarian_io/lib", "analyst_lead": "analyst/lead"}


def _rows(path: Path) -> list[dict[str, Any]]:
    from auto_research.monitor.events import read_rows

    return list(read_rows(path))


class _Run:
    """One run of a scenario in ``tests/resume_backend.py``, leg by leg, each leg a detached backend."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, *,
                 pipeline: bool = False, topology: Any = None) -> None:
        from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
        from auto_research.env import RUNTIME_DIR_ENV
        from auto_research.graph import detached
        from auto_research.models import registry
        from auto_research.sandbox.jail import jail_available
        from auto_research.sandbox.workspace import resolve_record, run_dir
        from tests.conftest import TRACING_OFF
        from tests.fixtures import toolkit as fixture
        from tests.invariants import drivers

        ok, why = jail_available()
        if not ok:
            pytest.skip(f"the resume checkpoint needs the bwrap jail ({why})")
        self.monkeypatch, self.scenario, self.run_id = monkeypatch, scenario, f"resume-{scenario.replace('_', '-')}"
        monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
        for name, value in {**drivers._STAND_IN_KEYS, **TRACING_OFF}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(REPO), os.environ.get("PYTHONPATH")])))
        prefix = Path(sys.prefix)
        root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
        self.toolkit_root = root
        if pipeline:
            # The coding pipeline's CI judges a tree with no store tool (no store runs here).
            drivers._drop_store_tools(root)
        else:
            drivers._read_a_record(root)  # the worker's data tool is handed the stored object (value boxes row 6)
        config = fixture.write_config(tmp_path / "config", root, analysis_prefix=prefix, **drivers._DEFAULT_CONFIG)
        # Every member a model the capability table knows (its media checks are production's), named so
        # the backend's scripted network answers each seat from its own script.
        # The roles no seat of these runs calls keep the repository's first member (renamed), so the
        # launch checks that read them (the author/co-lead decorrelation, the coder's runtime) pass.
        repo = yaml.safe_load((repo_config_dir() / "models.yaml").read_text(encoding="utf-8"))["roles"]
        roles = {role: {"members": [{"name": name, "provider": "anthropic", "model": "claude-sonnet-5"}
                                    for name in MEMBERS[role]]
                        if role in MEMBERS else [{**repo[role]["members"][0], "name": f"unused_{role}"}]}
                 for role in sorted(registry.REQUIRED_ROLES)}
        if pipeline:
            # Three vendors (CLAUDE.md §9.7 Kind B): the coder (the scripted Claude SDK client), holder, co-lead.
            roles["coder"] = {"members": [{"name": "coder", "provider": "anthropic", "model": "claude-sonnet-5",
                                           "harness": "claude-agent-sdk"}]}
            roles["analyst"]["members"][1] = {"name": "lead", "provider": "deepseek", "model": "deepseek-flash"}
            roles["analyst_colead"] = {"members": [{"name": "colead", "provider": "openai", "model": "gpt-5.6-sol"}]}
            monkeypatch.setenv("DEEPSEEK_API_KEY", "freeze-deepseek_api_key")
        (config / "models.yaml").write_text(yaml.safe_dump({"roles": roles}, sort_keys=False), encoding="utf-8")
        # The run's team: the configured default topology, each seat on its own scripted member.
        from auto_research.graph.runtime import read_topology

        team = read_topology(repo_config_dir() / "topology.yaml")
        team = team.model_copy(update={"seats": tuple(
            seat.model_copy(update={"edits": {**seat.edits, "model": SEAT_MEMBERS[seat.name]}}) for seat in team.seats)})
        (config / "topology.yaml").write_text(yaml.safe_dump(team.model_dump(mode="json"), sort_keys=False),
                                              encoding="utf-8")
        (config / "model_capabilities.yaml").write_bytes((repo_config_dir() / "model_capabilities.yaml").read_bytes())
        monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
        # Every key the launch's required_env asks of this configuration, a stand-in (the networks are
        # faked), so the run reads no person's .env.
        from auto_research import env as app_env

        for group in (*app_env._REQUIRED, *app_env._model_key_groups()[0]):
            if not any(os.environ.get(name) for name in group):
                monkeypatch.setenv(group[0], f"freeze-{group[0].lower()}")
        product = run_dir(self.run_id) / "inputs" / "product.csv"
        product.parent.mkdir(parents=True, exist_ok=True)
        product.write_text(drivers._PRODUCT_CSV, encoding="utf-8")
        self.calls = tmp_path / "calls.jsonl"
        self.ledger = resolve_record(self.run_id, "monitor.jsonl")
        self.result = resolve_record(self.run_id, "result.json")
        real = detached._spawn_orphaned

        def spawn(argv: list[str], log: Path, env: dict[str, str] | None = None) -> int:
            assert argv[1:3] == ["-m", "auto_research"], argv  # production's launcher argv
            return real([argv[0], "-m", "tests.resume_backend", *argv[3:]], log, env)

        monkeypatch.setattr(detached, "_spawn_orphaned", spawn)
        self.marks: list[int] = []
        #: The topology the first leg is launched with (``run_research_nohup(topology=)``); a resumed leg
        #: gives none, as the shell's ``--resume`` does, and runs the one its launch recorded. ``None``: the
        #: configuration's ``topology.yaml``.
        self.topology = topology

    def leg(self, leg: int, *, kill: dict[str, Any] | None = None, resume: bool = True) -> Any:
        """Run leg ``leg`` to its end: the kill (``RunDied``, the ledger's last line the named one), a
        stop (``UserInterruptionError``) or the run's finish (its ``ResearchRun``)."""
        from auto_research.graph.detached import RunDied, run_research_nohup
        from auto_research.run_control import UserInterruptionError

        self.marks.append(len(_rows(self.ledger)) if self.ledger.exists() else 0)
        for name, value in (("AR_RESUME_SCENARIO", self.scenario), ("AR_RESUME_LEG", str(leg)),
                            ("AR_RESUME_KILL", json.dumps(kill) if kill else ""), ("AR_RESUME_CALLS", str(self.calls))):
            self.monkeypatch.setenv(name, value)
        run = run_research_nohup(QUESTION, run_id=self.run_id, resume=resume, report_formats=["jsonl"],
                                 poll_s=0.5, stream=None, topology=None if resume else self.topology)
        try:
            return asyncio.run(asyncio.wait_for(run, timeout=300))
        except RunDied as died:
            assert kill is not None, f"leg {leg} died: {died}\n{self.log()[-6000:]}"
            last = _rows(self.ledger)[-1]
            assert last["event"].endswith(kill["event"]) and kill.get("actor") in (None, last.get("actor")), (
                f"leg {leg} died elsewhere than at {kill}: {last}\n{self.log()[-6000:]}")
            return died
        except UserInterruptionError as stopped:
            return stopped
        finally:
            self._exited()

    def _exited(self) -> None:
        """Wait for the leg's backend to exit: its result is written before its interpreter ends, and
        the detached client refuses to resume a run whose process is still alive."""
        import time

        from auto_research.graph.detached import is_run_alive
        from auto_research.sandbox.workspace import run_dir

        deadline = time.monotonic() + 60
        while is_run_alive(run_dir(self.run_id)):
            assert time.monotonic() < deadline, f"the backend of {self.run_id} did not exit"
            time.sleep(0.2)

    def git(self, *args: str) -> str:
        """``git`` in the fixture toolkit's checkout."""
        return subprocess.run(["git", *args], cwd=self.toolkit_root, capture_output=True, text=True,
                              check=True).stdout

    def log(self) -> str:
        from auto_research.sandbox.workspace import resolve_record

        path = resolve_record(self.run_id, "backend.log")
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def rows(self, leg: int | None = None) -> list[dict[str, Any]]:
        """The ledger's rows, or those leg ``leg`` wrote."""
        rows = _rows(self.ledger)
        if leg is None:
            return rows
        end = self.marks[leg] if leg < len(self.marks) else len(rows)
        return rows[self.marks[leg - 1]:end]

    def called(self, leg: int, member: str) -> list[dict[str, Any]]:
        """The model calls member ``member`` was sent in leg ``leg``."""
        lines = self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []
        return [c for c in map(json.loads, lines) if c["leg"] == leg and c["member"] == member]


def _of(rows: list[dict], suffix: str, actor: str | None = None) -> list[dict]:
    return [r for r in rows if r["event"].endswith(suffix) and actor in (None, r.get("actor"))]


def _counts(run: _Run, leg: int) -> dict[str, int]:
    return {m: len(run.called(leg, m)) for m in ("rev", "lib", "lead", "w0", "w1", "colead") if run.called(leg, m)}


@pytest.mark.slow  # four detached backends on the fixture toolkit (a jailed REPL and shell each)
def test_a_coordinated_analysis_killed_mid_batch_after_its_acceptance_and_in_round_two_resumes_and_finishes(
        tmp_path, monkeypatch):
    """The reviewer briefs the coordinator, which spawns a worker and re-briefs it once (round 2); the run
    dies mid tool batch, after the worker's accepted turn_end, and mid revision, and each resume goes on
    where it stopped: no model call repeats a turn that ended, a continued turn keeps its count, the call
    in flight is answered as interrupted, and the run finishes once."""
    from auto_research.graph.runtime import run_process_record
    from auto_research.sandbox.workspace import resolve_record
    from tests.resume_backend import WORKER

    run = _Run(tmp_path, monkeypatch, "coordinated")
    worker = WORKER
    # 1: killed mid tool batch (the first of two calls answered, the second in flight).
    run.leg(1, resume=False, kill={"event": "tool_result", "actor": worker, "text": "band_pa_summary"})
    assert _counts(run, 1) == {"rev": 2, "lead": 2, "w0": 1}
    # Every launch records its process: the detached backend's, which a resume checks is gone.
    assert run_process_record(run.run_id)["pid"] == json.loads(
        resolve_record(run.run_id, "backend.pid").read_text(encoding="utf-8"))["pid"]
    # Each report class's jobs are bound at the launch and recorded (row RC0): every resume binds the
    # recorded lists, so a file broken since the launch is never read by this run (its preflight passes).
    orchestration = tmp_path / "config" / "orchestration.yaml"
    config = yaml.safe_load(orchestration.read_text(encoding="utf-8"))
    (start,) = _of(run.rows(1), "run.start")
    assert start["data"]["report_jobs"] == config["report_jobs"]
    orchestration.write_text(yaml.safe_dump({**config, "report_jobs": {}}, sort_keys=False), encoding="utf-8")
    # 2: the worker's turn goes on in its own id; killed after its turn_end was accepted, before its result.
    run.leg(2, kill={"event": "turn.accepted", "actor": worker})
    assert run.called(2, "w0") and len(run.called(2, "w0")) == 2, "the batch is not called again"
    # 3: the accepted turn is answered from its record; the coordinator re-briefs the worker (round 2);
    # killed mid revision.
    run.leg(3, kill={"event": "tool_result", "actor": worker, "text": "write_report"})
    assert len(run.called(3, "w0")) == 1, "the filed round-1 turn made no model call"
    # 4: the revision goes on, the coordinator files, the reviewer reports to the human: the run finishes.
    done = run.leg(4)
    assert done.verdict.title and len(run.called(4, "w0")) == 1

    rows = run.rows()
    starts = [(r["actor"], r["data"].get("key")) for r in _of(rows, "unit.turn.start")]
    # The run's overseer reviewed the coordinator's spawn of the worker before it went (row ON).
    assert starts == [("reviewer", "route@0"), ("analyst_lead", "brief/1"),
                      ("overseer", "overseer/analyst_lead/L1leadc1_0"), (worker, "brief/1"),
                      (worker, "brief/2")], starts
    # The call in flight at the first kill was answered as interrupted, on the turn that went on.
    (interrupted,) = [r for r in _of(rows, "tool_result", worker) if r["data"].get("interrupted")]
    assert interrupted["data"]["tool"] == "list_env" and interrupted in run.rows(2)
    assert "list_env was not run: the run stopped at" in run.called(2, "w0")[0]["text"]
    assert len(_of(run.rows(2), "restarted", worker)) == 1 and not _of(run.rows(3), "restarted", worker)
    # A continued turn keeps its count of model turns (a crash grants no budget): its calls go on
    # from the iteration the first process reached (1: the batch; 2, 3: its report and turn_end).
    r0 = next(r["data"]["turn"] for r in _of(rows, "unit.turn.start", worker))
    iterations = [(r["data"]["tool"].rsplit("_utils_", 1)[-1], r["data"].get("iteration")) for leg in (1, 2)
                  for r in _of(run.rows(leg), "tool_call", worker)]
    assert iterations == [("band_pa_summary", 1), ("write_report", 2), ("turn_end", 3)], iterations
    # Each turn ended once (the overseer's review among them, row ON), the round-1 turn filed in leg 3 from
    # its accepted turn_end.
    ends = [r["data"]["turn"] for r in _of(rows, "unit.turn.end")]
    assert len(ends) == len(set(ends)) == 5
    assert [r["data"]["turn"] for r in _of(run.rows(3), "unit.turn.end", worker)][0] == r0
    # Each brief paired with one report, the second stamped with the re-brief it answers.
    reports = [r["data"] for r in _of(rows, "spawn.report") if r["data"]["instance"] == worker]
    assert [(r["key"], r["filed"]) for r in reports] == [("brief/1", True), ("brief/2", True)]
    assert [r["event"] for r in rows].count("run.finish") == 1
    assert len(_of(rows, "run.resume")) == 3 and not _of(rows, "unit.turn.diverged")
    # Each member's work ran once across the four lives (its waits aside, whose count is the run's):
    # no turn that ended was run again, no brief handed twice.
    acted = {actor: [r["data"]["tool"].rsplit("_utils_", 1)[-1] for r in _of(rows, "tool_call", actor)
                     if r["data"]["tool"] != "wait_for_reply"] for actor in ("reviewer", "analyst_lead", worker)}
    assert acted == {"reviewer": ["rebrief", "write_report", "turn_end"],
                     "analyst_lead": ["spawn", "rebrief", "write_report", "turn_end"],
                     # list_env was in flight at the first kill: answered as interrupted, never run.
                     worker: ["band_pa_summary", "write_report", "turn_end", "write_report", "turn_end"]}, acted

    # A finished run: its resume is refused by the CLI and its result kept; the detached client reconnects.
    before = run.result.read_text(encoding="utf-8")
    refused = subprocess.run([sys.executable, "-m", "auto_research", "--run-id", run.run_id, "--resume",
                              "--human", "none"], capture_output=True, text=True, timeout=180, cwd=REPO)
    assert refused.returncode != 0 and "finished; there is nothing to resume" in refused.stderr, refused.stderr[-3000:]
    assert run.result.read_text(encoding="utf-8") == before and json.loads(before)["status"] == "done"
    assert _of(_rows(run.ledger), "run.resume.refused")
    again = run.leg(5)
    assert again.verdict.title and not run.called(5, "rev")


@pytest.mark.slow  # four detached backends, two spawned children
def test_spawned_children_killed_before_their_brief_and_after_their_report_resume_and_a_stopped_run_resumes(
        tmp_path, monkeypatch):
    from auto_research.run_control import UserInterruptionError
    from tests.resume_backend import child_name

    run = _Run(tmp_path, monkeypatch, "spawn")
    first, second = child_name(1), child_name(2)
    # 1: killed after the child's opening, before its brief line.
    run.leg(1, resume=False, kill={"event": "unit.spawn", "text": f'"instance": "{first}"'})
    assert _counts(run, 1) == {"rev": 1}
    # 2: the first child is told failed; the reviewer spawns a second, which files; killed once its
    # report is in the reviewer's inbox, before the delivery's own line.
    run.leg(2, kill={"event": "inbox.put", "actor": "reviewer", "text": "filed its report"})
    assert _counts(run, 2) == {"rev": 2, "w0": 3}
    # 3: the report is shown to the reviewer once; the human stops the run while the reviewer reads.
    stopped = run.leg(3)
    assert isinstance(stopped, UserInterruptionError), stopped
    assert json.loads(run.result.read_text(encoding="utf-8"))["status"] == "interrupted"
    assert _counts(run, 3) == {"rev": 1}, "the second child's filed turn made no model call"
    shown_to_reviewer = run.called(3, "rev")[0]["text"]
    assert shown_to_reviewer.count(f"{second} (analyst) filed its report") == 1
    # 4: a stopped run resumes (the detached client re-launches it) and finishes.
    done = run.leg(4)
    assert done.verdict.title and _counts(run, 4) == {"rev": 2}

    rows = run.rows()
    (failed,) = [r for r in _of(rows, "spawn.report") if r["data"]["instance"] == first]
    assert failed["data"]["filed"] is False and "before it was handed its brief" in failed["data"]["error"]
    assert not [r for r in _of(rows, "spawn.task") if r["data"]["instance"] == first]
    msg_id = f"report/{second}/brief/1"
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(msg_id) == 1
    assert sum(msg_id in r["data"]["msg_ids"] for r in _of(rows, "inbox.shown", "reviewer")) == 1
    assert [r["data"]["instance"] for r in _of(rows, "spawn.report")].count(second) == 1
    # The child that filed is restored in each later process, never spawned again (opened again on the
    # ledger only after the stop ended it; a kill leaves it open); the one that never had its brief is
    # not wired again (its failure is its parent's news).
    opened = [r["actor"] for r in _of(rows, "unit.spawn")]
    assert opened.count(first) == 1 and opened.count(second) == 2, opened
    # Its name is stable across the stop and the resume (row 6a N): opened again as recorded, the same
    # instance and spawning call, and its receipt source.
    lines = [r["data"] for r in _of(rows, "unit.spawn") if r["actor"] == second]
    assert lines[0] == lines[1] and lines[0]["instance"] == second and lines[0]["parent"] == "reviewer"
    assert [r["data"]["source"] for r in _of(rows, "spawn.task") if r["data"]["instance"] == second] == [second]
    assert [r["actor"] for r in _of(run.rows(4), "unit.spawn")].count(second) == 1
    assert len(_of(rows, "unit.turn.start", second)) == 1
    # The reviewer's calls in flight were answered: its spawn at the first kill, its wait at the second.
    answered = [r["data"]["tool"] for r in _of(rows, "tool_result", "reviewer") if r["data"].get("interrupted")]
    assert answered == ["spawn", "wait_for_reply"], answered
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # two detached backends, one spawned child
def test_a_rebrief_killed_once_recorded_resumes_under_the_childs_name_and_pairs_once(tmp_path, monkeypatch):
    """Row 6a N: the re-brief is recorded (``spawn.task`` ``brief/2``) and the process dies; the resumed
    run restores the child under its name, answers the parent's rebrief from the ledger, runs the second
    brief once, and its report, stamped with that brief, reaches the parent once."""
    from tests.resume_backend import REBRIEF, child_name

    run = _Run(tmp_path, monkeypatch, "rebrief")
    child = child_name(1)
    run.leg(1, resume=False, kill={"event": "spawn.task", "text": '"key": "brief/2"'})
    assert _counts(run, 1) == {"rev": 3, "w0": 2}
    done = run.leg(2)
    assert done.verdict.title and _counts(run, 2) == {"rev": 3, "w0": 2}
    rows = run.rows()
    tasks = [r["data"] for r in _of(rows, "spawn.task") if r["data"]["instance"] == child]
    assert [t["key"] for t in tasks] == ["brief/1", "brief/2"] and {t["source"] for t in tasks} == {child}
    reports = [r["data"] for r in _of(rows, "spawn.report") if r["data"]["instance"] == child]
    assert [r["key"] for r in reports] == ["brief/1", "brief/2"]
    for task, report in zip(tasks, reports, strict=True):
        assert report["filed"] and report["answers"] == {"receipt": task["task_receipt"], "sha256": task["sha256"]}
    msg_id = f"report/{child}/brief/2"
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(msg_id) == 1
    starts = [r["data"]["key"] for r in _of(rows, "unit.turn.start", child) if r["data"]["action"] == "brief"]
    assert starts == ["brief/1", "brief/2"], "each brief ran once"
    # The same name across the kill: the child is restored under it (its ledger lines all name it).
    lines = [r["data"] for r in _of(rows, "unit.spawn") if r["actor"] == child]
    assert len(lines) == 1, "a kill leaves the child open: it goes on under its name, never opened anew"
    # The rebrief in flight was answered with what was done.
    (answer,) = [r["data"] for r in _of(rows, "tool_result", "reviewer") if r["data"].get("interrupted")]
    assert answer["tool"] == "rebrief" and f"{child} took your brief brief/2" in answer["text"]
    assert REBRIEF in run.called(2, "w0")[0]["text"]


@pytest.mark.slow  # two detached backends, one spawned child
def test_a_child_killed_mid_resume_while_the_human_is_asked_goes_on_in_that_resume(tmp_path, monkeypatch):
    from tests.resume_backend import child_name

    run = _Run(tmp_path, monkeypatch, "human_query")
    child = child_name(1)
    # 1: the reviewer's message resumes the child's kept turn; the child asks the human; killed then.
    run.leg(1, resume=False, kill={"event": "channel.message", "actor": child, "text": '"to": "human"'})
    assert _counts(run, 1) == {"rev": 4, "w0": 3}
    resumes = [r["data"]["turn"] for r in _of(run.rows(1), "unit.turn.start", child) if r["data"]["action"] == "resume"]
    assert len(resumes) == 1
    # 2: killed inside the resume's restore steps, at the notice telling the child its question went
    # unanswered (before the line closing the question): nothing ran a model.
    run.leg(2, kill={"event": "inbox.put", "actor": child, "text": "unanswered/"})
    assert _counts(run, 2) == {}
    # 3: the child's resume goes on in its own turn id, told once that its question went unanswered; it
    # tells the reviewer and files; the reviewer, waiting for it again, reports to the human.
    done = run.leg(3)
    assert done.verdict.title and _counts(run, 3) == {"w0": 2, "rev": 4}
    rows, later = run.rows(), run.rows(3)
    assert not _of(run.rows(2) + later, "unit.turn.start", child), "the resume went on; no turn started again"
    (end,) = [r for r in _of(later, "unit.turn.end", child)]
    assert end["data"]["turn"] == resumes[0] and end["data"]["outcome"] == "filed"
    told = [r for r in _of(rows, "inbox.put", child) if r["data"]["msg_id"].startswith("unanswered/")]
    assert len(told) == 1 and len(_of(rows, "channel.reply.unanswered", child)) == 1
    assert sum(told[0]["data"]["msg_id"] in r["data"]["msg_ids"] for r in _of(rows, "inbox.shown", child)) == 1
    first = run.called(3, "w0")[0]["text"]
    assert first.count("was not answered: the run stopped before a reply came") == 1
    assert "Which band first?" in first, "the texts its resume was shown stay in it"
    assert [r["data"]["tool"] for r in _of(rows, "tool_result", child) if r["data"].get("interrupted")] == ["message"]
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # four detached backends, one spawned child asked a job
def test_a_job_killed_once_sent_mid_answer_and_before_its_delivery_is_answered_once(tmp_path, monkeypatch):
    """Row RC2 (CLAUDE.md §9.7): a job is the run's own event (``job.task``), re-issued at a resume by its
    key; the asked unit's turn goes on in its own id; an answer put before the kill is never put again,
    and ``job.answer`` is written once; the asker's ``ask`` in flight is answered with what was done."""
    from tests.resume_backend import child_name, job_name

    run = _Run(tmp_path, monkeypatch, "job")
    child, job = child_name(1), job_name()
    # 1: the reviewer's ask recorded the job; killed then, the ask in flight.
    run.leg(1, resume=False, kill={"event": "job.task", "actor": "reviewer"})
    assert _counts(run, 1) == {"rev": 3, "w0": 2}
    # 2: the job is re-issued; the child's answer turn runs a toolkit tool; killed at its result.
    run.leg(2, kill={"event": "tool_result", "actor": child, "text": "band_pa_summary"})
    assert _counts(run, 2) == {"rev": 1, "w0": 1}
    assert "ask was interrupted when the run stopped at" in run.called(2, "rev")[0]["text"]
    assert f"job {job} was sent to {child}" in run.called(2, "rev")[0]["text"]
    # 3: the answer turn goes on in its own id and files; killed once the answer is in the reviewer's inbox.
    run.leg(3, kill={"event": "inbox.put", "actor": "reviewer", "text": '"kind": "answer"'})
    assert _counts(run, 3) == {"rev": 1, "w0": 2}
    # 4: the job is answered from the child's record (no model call), its answer read once; the run finishes.
    done = run.leg(4)
    assert done.verdict.title and _counts(run, 4) == {"rev": 3}

    rows = run.rows()
    assert [r["data"]["job"] for r in _of(rows, "job.task")] == [job]
    (answered,) = _of(rows, "job.answer")
    assert answered["actor"] == child and answered["data"]["filed"] and answered in run.rows(4)
    msg_id = f"answer/{job}"
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(msg_id) == 1
    assert sum(msg_id in r["data"]["msg_ids"] for r in _of(rows, "inbox.shown", "reviewer")) == 1
    starts = [(r["data"]["action"], r["data"].get("key")) for r in _of(rows, "unit.turn.start", child)]
    assert starts == [("brief", "brief/1"), ("job", f"job/{job}")], "the answer turn went on, never started again"
    assert len(_of(rows, "restarted", child)) == 1
    cited = answered["data"]["handles"]
    assert cited and cited[0] in " ".join(done.verdict.key_findings)
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # two detached backends, the librarian (a starting unit) resumed and asked a job
def test_a_job_queued_behind_a_stopped_resume_runs_after_it_and_its_answer_is_the_kept_turn(tmp_path, monkeypatch):
    """Review RC2 3: a job re-issued at a resume to a starting unit waits for the resume of its kept turn
    the run stopped in (live, it was queued behind it); the resume goes on first, in its own turn id, then
    the answer turn, whose filed answer is the kept turn."""
    from tests.resume_backend import job_name

    run = _Run(tmp_path, monkeypatch, "job_queued")
    job = job_name(1, 4)
    run.leg(1, resume=False, kill={"event": "job.task", "actor": "reviewer"})
    assert _counts(run, 1) == {"rev": 4, "lib": 5}
    done = run.leg(2)
    assert done.verdict.title and _counts(run, 2) == {"lib": 3, "rev": 4}
    rows = run.rows()
    turns = [(r["event"], r["data"]["action"], r["data"]["turn"]) for r in rows
             if r["event"] in ("unit.turn.start", "unit.turn.end") and r["actor"] == "librarian_io"]
    resume = next(t for e, a, t in turns if e == "unit.turn.start" and a == "resume")
    later = [(e, a) for e, a, _ in turns][-3:]
    assert later == [("unit.turn.end", "resume"), ("unit.turn.start", "job"), ("unit.turn.end", "job")], turns
    assert [t for e, a, t in turns if e == "unit.turn.end" and a == "resume"] == [resume], "the resume went on"
    (answered,) = _of(rows, "job.answer")
    assert answered["actor"] == "librarian_io" and answered["data"]["filed"] and answered["data"]["job"] == job
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # five detached backends, the lead's coding link (the real CI pipeline, jailed, each leg)
def test_a_coding_link_killed_open_after_a_submission_in_the_queue_and_after_its_landing_resumes_and_lands_once(
        tmp_path, monkeypatch):
    """Row K8 (ruling 7; main's K8 rulings): a link the run stopped in is reopened at no new credit (its
    tree from its last submission, its coder reopened, its submissions spent carried from the ledger); a
    link waiting in the merge queue lands again on the co-lead's recorded verdict; a landing cut after its
    fast-forward is adopted, never landed again; the holder's calls in flight are answered with the drive
    text and the holder is told each link's state in one notice."""
    from auto_research.sandbox.merge_queue import branch_tip
    from tests.fixtures.toolkit import BRANCH
    from tests.invariants.drivers import NEW_TOOL

    run = _Run(tmp_path, monkeypatch, "pipeline", pipeline=True)
    base = branch_tip(run.toolkit_root, BRANCH)
    lead = "analyst_lead"
    # 1: killed as the link opens (its credit spent, its session never built).
    run.leg(1, resume=False, kill={"event": "pipeline.link.open", "actor": lead})
    # 2: reopened at no credit; the coder writes the tool; the co-lead rejects the first submission;
    # killed after that submission was counted.
    run.leg(2, kill={"event": "pipeline.link.counts"})
    # 3: reopened from submission 1 (its tree restored, one submission spent); approved; killed in the queue.
    run.leg(3, kill={"event": "pipeline.land.queue"})
    # 4: landed again at the restart on the recorded verdict; killed right after the fast-forward.
    run.leg(4, kill={"event": "pipeline.land"})
    landed = branch_tip(run.toolkit_root, BRANCH)
    assert landed != base
    # 5: the landing is adopted; the run finishes.
    done = run.leg(5)
    assert done.verdict.title

    rows = run.rows()
    (opened,) = _of(rows, "pipeline.link.open", lead)  # one credit, never spent again
    group = opened["data"]["group"]
    reopened = [(r["data"]["outcome"], r["data"]["submits_used"]) for r in _of(rows, "pipeline.link.reopen", lead)]
    assert reopened == [("reopened", 0), ("reopened", 1), ("adopted", 1)], reopened
    # The queue leg's landing: the CI pipeline ran again, the co-lead was not asked again (two verdicts in all).
    assert [r["data"]["approved"] for r in _of(rows, "review.result")] == [False, True]
    assert not run.called(4, "colead") and not run.called(4, "lead")
    # Landed once: one intent, one landing, the branch one commit past its base, that commit adopted.
    intents = _of(rows, "pipeline.land.intent")
    assert len(intents) == 1 and intents[0]["data"]["sha"] == landed
    assert len(_of(rows, "pipeline.land")) == 1
    assert run.git("rev-list", "--count", f"{base}..{landed}").strip() == "1"
    (adopted,) = [r for r in _of(rows, "pipeline.link.reopen") if r["data"]["outcome"] == "adopted"]
    assert adopted["data"]["sha"] == landed and adopted in run.rows(5)
    authored = [r for r in _of(rows, "analyst.tool.authored", lead) if r["data"].get("group") == group]
    assert [a["data"]["result"]["status"] for a in authored] == ["committed"]
    assert NEW_TOOL in run.git("show", "--stat", landed)
    # The chain the crash cut closed at the restart: its notice reaches the peers once (main's R3).
    (notice,) = _of(rows, "pipeline.chain.notice", lead)
    assert notice in run.rows(5) and notice["data"]["succeeded"] == [NEW_TOOL]
    # Leg 3's coder was reopened on its last submission, told so.
    assert _of(run.rows(3), "authoring.snapshot.restored")
    # The holder's calls in flight were answered with the drive text; it was told each link's state.
    answered = [r for r in _of(rows, "tool_result", lead) if r["data"].get("interrupted")]
    assert [a["data"]["tool"] for a in answered] == ["author_chain", "submit_for_review", "submit_for_review"]
    told = [run.called(leg, "lead")[0]["text"] for leg in (2, 3, 5)]
    assert all("Your coding links, as the runtime restored them" in t for t in told), told
    assert "is committed" in told[-1] and landed[:10] in told[-1]
    assert [r["event"] for r in rows].count("run.finish") == 1


#: What a stopped unit may still leave on the ledger after its ``unit.stop``: its end and its cleanup (row S1's
#: ``tests/test_subtree_stop.CLEANUP``), and the stop's own record of its jobs.
STOP_CLEANUP = {"unit.stop", "unit.end", "inbox.cleared", "spawn.close_error", "spawn.close_timeout", "job.stopped", "stop.end"}


def _after_stop(rows: list[dict], names: set[str]) -> list[tuple[str, str]]:
    """Every line a stopped unit wrote (or a line naming it as its instance) after its first ``unit.stop``,
    but its end and cleanup."""
    stopped_at: dict[str, int] = {}
    for r in rows:
        if r["event"] == "unit.stop":
            stopped_at.setdefault(r["actor"], r["sequence"])
    out = []
    for r in rows:
        who = r.get("actor") if r.get("actor") in names else (r.get("data") or {}).get("instance")
        if who not in names or who not in stopped_at or r["sequence"] <= stopped_at[who]:
            continue
        if r["event"] in STOP_CLEANUP or (r["event"] == "job.answer" and r["data"].get("stopped")):
            continue
        out.append((who, r["event"]))
    return out


#: Where row S5's kill-point runs die, each a line of the coordinator's stop of ``stop_worker``: the leaf's
#: mark (the child unmarked), the child's mark (nothing cancelled on the ledger), the outside job's answer
#: (mid-cancel: no unit ended), the leaf's end (mid-close), the stop's end (the call's answer unwritten).
STOP_KILLS = {
    "leaf_marked": {"event": "unit.stop", "actor": "stop_helper"},
    "child_marked": {"event": "unit.stop", "actor": "stop_worker"},
    "outside_job_answered": {"event": "job.answer", "text": '"stopped": "analyst_lead"'},
    "leaf_ended": {"event": "unit.end", "actor": "stop_helper", "text": "stopped by"},
    "stop_ended": {"event": "stop.end", "actor": "analyst_lead"},
}


@pytest.mark.slow  # two detached backends, three spawned or asked units at work
@pytest.mark.parametrize("point", list(STOP_KILLS))
def test_a_subtree_stop_killed_mid_way_completes_once_at_the_resume(tmp_path, monkeypatch, point):
    """Row S5 (plan §2.9): the coordinator stops its child ``stop_worker`` while the worker's own child is in
    its turn, the worker waits on a job it asked the librarian (in its answer turn) and the reviewer's job
    to the worker waits for it; the run dies at ``point``. The resumed run completes the stop once: each
    stopped unit is marked and ended once, leaf to root, and nothing of it acts again (no wiring, turn, call
    or report); the stop ends once; the coordinator's restart window holds one failed turn; the reviewer's
    job is answered once; the job the worker asked is closed once and the librarian's answer turn ends once,
    never re-issued, so the librarian takes its next brief; the coordinator's interrupted call is answered
    from the ledger; the run finishes."""
    from auto_research.units.run import child_turns
    from tests.resume_backend import STOP_HELPER, STOP_WORKER

    run = _Run(tmp_path, monkeypatch, "subtree_stop")
    lead, subtree = "analyst_lead", {STOP_HELPER, STOP_WORKER}
    run.leg(1, resume=False, kill=STOP_KILLS[point])
    assert len(run.called(1, "w1")) == 1, "the helper was in its turn"
    done = run.leg(2)
    assert done.verdict.title

    rows = run.rows()
    for name in subtree:
        assert len(_of(rows, "unit.stop", name)) == 1, (name, _of(rows, "unit.stop", name))
        ends = _of(rows, "unit.end", name)
        assert [e["data"]["reason"] for e in ends] == [f"stopped by {lead}"], (name, ends)
    # Leaf to root: every mark before any end, the helper ended before the worker.
    stops = _of(rows, "unit.stop")
    ends = [r for r in _of(rows, "unit.end") if r["actor"] in subtree]
    assert max(r["sequence"] for r in stops) < min(r["sequence"] for r in ends)
    assert [r["actor"] for r in ends] == [STOP_HELPER, STOP_WORKER]
    assert _after_stop(rows, subtree) == [], "a stopped unit acted after its unit.stop"
    assert not run.called(2, "w0") and not run.called(2, "w1"), "a stopped unit's model was called at the resume"
    assert not [r for r in _of(run.rows(2), "unit.spawn") if r["actor"] in subtree], "a stopped unit was wired again"
    # The stop ended once; completed at the restart unless it had ended before the kill.
    (end,) = _of(rows, "stop.end", lead)
    assert end["data"]["instance"] == STOP_WORKER
    assert bool(end["data"].get("resumed")) is (point != "stop_ended"), end["data"]
    assert (end in run.rows(2)) is (point != "stop_ended")
    # One failed turn in the coordinator's window: the brief the stop answered.
    window = child_turns(rows).get(lead, [])
    assert [(t.child, t.key, t.failed) for t in window] == [(STOP_WORKER, "brief/1", True)], window
    # The reviewer's job to the worker: answered once, failed, naming the stop; put in its inbox once.
    (asked,) = [r["data"]["job"] for r in _of(rows, "job.task") if r["data"].get("to") == STOP_WORKER]
    answers = [r["data"] for r in _of(rows, "job.answer") if r["data"]["job"] == asked]
    assert len(answers) == 1 and answers[0]["filed"] is False and answers[0]["stopped"] == lead, answers
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(f"answer/{asked}") == 1
    # The worker's job to the librarian: closed once, never answered or re-issued; its answer turn ended once.
    (outward,) = [r["data"]["job"] for r in _of(rows, "job.task") if r["data"].get("to") == "librarian_io"]
    assert [r["data"]["job"] for r in _of(rows, "job.stopped")] == [outward]
    assert not [r for r in _of(rows, "job.answer") if r["data"]["job"] == outward]
    key = f"job/{outward}"
    turn_ends = [r for r in _of(rows, "unit.turn.end", "librarian_io") if r["data"].get("key") == key]
    assert len(turn_ends) == 1 and turn_ends[0]["data"]["outcome"] == "stopped", turn_ends
    assert not [r for r in _of(run.rows(2), "unit.turn.start", "librarian_io") if r["data"].get("key") == key]
    # The librarian took its next brief and filed it.
    librarian = [(r["data"]["key"], r["data"]["filed"]) for r in _of(rows, "spawn.report")
                 if r["data"]["instance"] == "librarian_io"]
    assert librarian == [("brief/1", True)], librarian
    # The coordinator's stop call in flight was answered from the ledger, naming the subtree.
    told = run.called(2, "lead")[0]["text"]
    assert "stop was interrupted" in told and f"{STOP_WORKER} and its subtree" in told and "were stopped" in told, told
    finished = "before the run stopped" if point == "stop_ended" else "at the restart"
    assert f"its cleanup finished {finished}" in told, told
    assert [r["event"] for r in rows].count("run.finish") == 1


@pytest.mark.slow  # two detached backends, a coding link with its scripted coder
def test_a_stopped_holders_open_link_is_closed_at_the_resume_and_no_coder_starts(tmp_path, monkeypatch):
    """Row S5 (plan §2.9, §4.1): the reviewer stops the coordinator (a starting seat holding the coding
    pipeline) while its link is open, and the run dies right after the holder's mark, before its chain
    closed the link. At the resume the holder is not wired again; its link closes ``stopped`` (reason
    "stopped by reviewer") with no coder started; the coding group ends before its holder; the run finishes."""
    from auto_research.sandbox.merge_queue import branch_tip
    from tests.fixtures.toolkit import BRANCH

    run = _Run(tmp_path, monkeypatch, "subtree_stop_pipeline", pipeline=True)
    base = branch_tip(run.toolkit_root, BRANCH)
    lead = "analyst_lead"
    run.leg(1, resume=False, kill={"event": "unit.stop", "actor": lead})
    done = run.leg(2)
    assert done.verdict.title

    rows = run.rows()
    (opened,) = _of(rows, "pipeline.link.open", lead)
    group = opened["data"]["group"]
    records = [r["data"] for r in _of(rows, "analyst.tool.link_record") if r["data"].get("group") == group]
    assert [(d["status"], d["reason"]) for d in records] == [("stopped", "stopped by reviewer")], records
    assert not _of(run.rows(2), "pipeline.link.reopen") and not _of(run.rows(2), "coder.session_start")
    assert branch_tip(run.toolkit_root, BRANCH) == base, "nothing landed"
    # The group and its holder ended once each, the group first; the holder was not opened again.
    ends = [r for r in _of(rows, "unit.end") if r["actor"] in (group, lead)]
    assert [(r["actor"], r["data"]["reason"]) for r in ends] == [(group, "stopped by reviewer"),
                                                                  (lead, "stopped by reviewer")], ends
    assert not _of(run.rows(2), "unit.spawn", lead)
    assert _after_stop(rows, {lead, group}) == []
    assert not run.called(2, "lead")
    (end,) = _of(rows, "stop.end", "reviewer")
    assert end["data"]["instance"] == lead and end["data"].get("resumed") is True
    assert [r["event"] for r in rows].count("run.finish") == 1


def test_a_run_whose_recorded_report_jobs_this_runtime_cannot_bind_is_refused(tmp_path, monkeypatch):
    """Review RC2 4: a run launched with report jobs lacking a class this runtime files (here the job and the
    answer, RC2) is refused at resume before anything is written, its result.json untouched."""
    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.monitor.events import LEDGER_FORMAT
    from auto_research.sandbox.workspace import resolve_record
    from tests.fixtures.toolkit import repo_report_jobs

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    jobs = {k: v for k, v in repo_report_jobs().items() if k not in ("job", "answer")}
    rows = [{"event": "run.start", "data": {"run_id": "r1", "ledger_format": LEDGER_FORMAT, "request": {"question": QUESTION},
                                            "max_iterations": 3, "report_formats": ["jsonl"], "report_jobs": jobs}},
            {"event": "run.interrupted", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    result.write_text('{"status": "interrupted"}', encoding="utf-8")
    with pytest.raises(ResumeRefused, match="recorded report jobs this runtime cannot bind"):
        main(["--run-id", "r1", "--resume", "--human", "none"])
    assert result.read_text(encoding="utf-8") == '{"status": "interrupted"}'
    (refused,) = [json.loads(line) for line in ledger.read_text().splitlines()
                  if json.loads(line)["event"] == "run.resume.refused"]
    assert "report_jobs.job: list the class's job names" in refused["data"]["error"]


def test_a_run_started_before_the_lineage_job_is_refused_at_resume(tmp_path, monkeypatch):
    """Value boxes row 6: a run launched before ``citations_lineage`` recorded job lists without it, which
    this runtime refuses to bind (the job is required of every result class and the answer), so the run
    is refused at resume before anything is written, the refusal naming the job, its result.json
    untouched; its reports are never judged without the lineage job."""
    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.monitor.events import LEDGER_FORMAT
    from auto_research.sandbox.workspace import resolve_record
    from tests.fixtures.toolkit import repo_report_jobs

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    jobs = {k: [j for j in v if j != "citations_lineage"] for k, v in repo_report_jobs().items()}
    rows = [{"event": "run.start", "data": {"run_id": "r1", "ledger_format": LEDGER_FORMAT, "request": {"question": QUESTION},
                                            "max_iterations": 3, "report_formats": ["jsonl"], "report_jobs": jobs}},
            {"event": "run.interrupted", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    result.write_text('{"status": "interrupted"}', encoding="utf-8")
    with pytest.raises(ResumeRefused, match="recorded report jobs this runtime cannot bind"):
        main(["--run-id", "r1", "--resume", "--human", "none"])
    assert result.read_text(encoding="utf-8") == '{"status": "interrupted"}'
    (refused,) = [json.loads(line) for line in ledger.read_text().splitlines()
                  if json.loads(line)["event"] == "run.resume.refused"]
    for name in ("analyst_report", "analyst_report", "reviewer_report", "literature_report", "answer"):
        assert f"report_jobs.{name}: the class always holds citations_lineage" in refused["data"]["error"]


@pytest.mark.slow  # two detached backends, one spawned child
def test_a_report_put_before_the_kill_reaches_the_turn_it_was_sent_to_not_an_earlier_kept_one(
        tmp_path, monkeypatch):
    """The reviewer filed ``route@0`` to the human, whose reply started ``route@1``; there it spawned and
    waited; its child filed and the run died with the report in the reviewer's inbox. On the resume the
    child's re-delivery wakes the reviewer before the router re-issues ``route@1``: the report waits for
    that turn (the seat is held busy until its key is re-issued), never resuming the kept ``route@0``."""
    from tests.resume_backend import GO_ON, child_name

    run = _Run(tmp_path, monkeypatch, "stale_kept")
    child = child_name(1, 3)
    run.leg(1, resume=False, kill={"event": "inbox.put", "actor": "reviewer", "text": "filed its report"})
    assert _counts(run, 1) == {"rev": 4, "w0": 2}
    assert GO_ON in run.called(1, "rev")[2]["text"], "the human's reply opened the reviewer's next turn"
    done = run.leg(2)
    assert done.verdict.title and _counts(run, 2) == {"rev": 2}
    rows = run.rows()
    turns = {r["data"]["key"]: r["data"]["turn"] for r in _of(rows, "unit.turn.start", "reviewer") if r["data"]["key"]}
    assert list(turns) == ["route@0", "route@1"]
    assert not [r for r in _of(rows, "unit.turn.start", "reviewer") if r["data"]["action"] == "resume"]
    msg_id = f"report/{child}/brief/1"
    (shown,) = [r for r in _of(rows, "inbox.shown", "reviewer") if msg_id in r["data"]["msg_ids"]]
    assert shown["data"]["turn"] == turns["route@1"]
    assert f"{child} (analyst) filed its report" in run.called(2, "rev")[0]["text"]
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(msg_id) == 1
    assert [r["data"]["n"] for r in _of(rows, "route.turn")] == [0, 1], "route@1 is re-issued, never written again"


def test_the_cli_keeps_a_finished_runs_result_when_its_resume_is_refused(tmp_path, monkeypatch):
    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.sandbox.workspace import resolve_record

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    rows = [{"event": "run.start", "data": {"run_id": "r1", "ledger_format": 5}},
            {"event": "run.finish", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    result.write_text('{"status": "done"}', encoding="utf-8")
    with pytest.raises(ResumeRefused, match="finished"):
        main(["--run-id", "r1", "--resume", "--human", "none"])
    assert result.read_text(encoding="utf-8") == '{"status": "done"}'


def test_a_run_launched_before_report_jobs_were_recorded_is_refused_and_keeps_its_marker(tmp_path, monkeypatch):
    """Row RC0: a stopped run launched in ledger format 2 (its seat files name ``validators``) is refused as
    an old-format run through the CLI, before any seat file is read, its ``result.json`` untouched."""
    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused
    from auto_research.sandbox.workspace import resolve_record
    from auto_research.units.seats import seats_dir

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    rows = [{"event": "run.start", "data": {"run_id": "r1", "ledger_format": 2}},
            {"event": "run.interrupted", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    seats_dir("r1").mkdir(parents=True)
    (seats_dir("r1") / "analyst_lead.yaml").write_text("name: analyst_lead\nvalidators: [lead_turn_problems]\n")
    result.write_text('{"status": "interrupted"}', encoding="utf-8")
    from auto_research.graph.router import FORMAT_CHANGES
    from auto_research.monitor.events import LEDGER_FORMAT

    with pytest.raises(ResumeRefused, match=f"recorded in ledger format 2, this runtime reads format {LEDGER_FORMAT}"):
        main(["--run-id", "r1", "--resume", "--human", "none"])
    assert result.read_text(encoding="utf-8") == '{"status": "interrupted"}'
    (refused,) = [json.loads(line) for line in ledger.read_text().splitlines()
                  if json.loads(line)["event"] == "run.resume.refused"]
    assert FORMAT_CHANGES[LEDGER_FORMAT] in refused["data"]["error"]  # what the current format changed


def test_a_resume_of_a_run_whose_process_still_runs_is_refused_and_writes_nothing(tmp_path, monkeypatch):
    """Every launch records its process (``RunLaunch.start``); a resume from any entry, the CLI here, is
    refused while that process runs, before anything is written to the live run's ledger or marker."""
    import subprocess as sp

    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.detached import _proc_create_time
    from auto_research.graph.runtime import RUN_PROCESS_FILE, ResumeRefused, run_process_record
    from auto_research.sandbox.workspace import ledger_dir, resolve_record

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger = resolve_record("r1", "monitor.jsonl")
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"run_id": "r1", "sequence": 1, "team": "run", "level": 1, "summary": "s",
                                  "event": "run.start", "data": {"run_id": "r1", "ledger_format": 5}}) + "\n")
    before = ledger.read_bytes()
    live = sp.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        import socket

        (ledger_dir("r1") / RUN_PROCESS_FILE).write_text(json.dumps(
            {"host": socket.gethostname(), "pid": live.pid, "create_time": _proc_create_time(live.pid)}))
        with pytest.raises(ResumeRefused, match=f"still running \\(pid {live.pid}\\)"):
            main(["--run-id", "r1", "--resume", "--human", "none"])
        assert ledger.read_bytes() == before and not resolve_record("r1", "result.json").exists()
        assert run_process_record("r1")["pid"] == live.pid
    finally:
        live.kill()
        live.wait()


def test_a_resumed_runs_start_resumes_what_each_seat_was_doing_and_wakes_only_an_idle_seat():
    """``SeatRouter.restart`` (step 8): a resume the run stopped in goes on, its senders waiting for it
    again; a seat stopped in another turn is left to the caller that re-issues it; an idle seat with a
    kept turn and a waking text is resumed; an idle seat holding only a notice is not."""
    from auto_research.hitl.router import SeatRouter
    from auto_research.run_control import RunControl
    from auto_research.units.unit import Unfinished

    class Seat:
        def __init__(self, unfinished: Unfinished | None) -> None:
            self.unfinished, self.resumed = unfinished, asyncio.Event()

        def unfinished_turn(self) -> Unfinished | None:
            return self.unfinished

        def has_kept_turn(self) -> bool:
            return True

        async def resume(self) -> None:
            self.resumed.set()
            await asyncio.Event().wait()

    async def scenario() -> dict[str, Any]:
        control = RunControl()
        router = SeatRouter(control)
        seats = {"mid_resume": Seat(Unfinished(True, "t1", ("reviewer", "human"))),
                 "mid_turn": Seat(Unfinished(False, "t2")), "idle": Seat(None), "noticed": Seat(None),
                 "reviewer": Seat(None)}
        for key, seat in seats.items():
            router.register(key, seat)
        for key in ("mid_turn", "idle"):
            control.add_steer(key, "a text", sender="reviewer", kind="message")
        control.add_steer("noticed", "a notice", sender="runtime", kind="notice")
        for key in seats:
            router.restart(key)
        router.wake("mid_turn", [("reviewer", "message")])  # a child's report, say: it waits for the re-issue
        await asyncio.sleep(0.05)
        waits = control.resumed_by("reviewer")
        await control.cancel_resumed(timeout=5)
        return {"resumed": sorted(k for k, s in seats.items() if s.resumed.is_set()), "waits": waits}

    seen = asyncio.run(scenario())
    assert seen == {"resumed": ["idle", "mid_resume"], "waits": ["mid_resume"]}


@pytest.mark.parametrize("launched, given, said", [
    (True, None, "launched with a human attending (channel TelegramConnector), and this resume has no human channel"),
    (False, "handler", "launched with no human attending, and this resume has one"),
])
def test_a_resume_attended_otherwise_than_its_launch_is_refused_naming_the_channel(tmp_path, monkeypatch, launched,
                                                                                given, said):
    """Main's ruling S1-7: the root's route turns are keyed on whether a human attends, so a resume
    attended otherwise than its launch recorded (``run.start`` ``human_attended``, ``human_channel``) is
    refused before anything is written, naming the channel, its result.json untouched."""
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph.runtime import ResumeRefused, run_research
    from auto_research.monitor.events import LEDGER_FORMAT
    from auto_research.sandbox.workspace import resolve_record

    class Handler:
        async def __call__(self, query):
            raise AssertionError("never asked")

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    rows = [{"event": "run.start", "data": {"run_id": "r1", "ledger_format": LEDGER_FORMAT, "request": {"question": QUESTION},
                                            "report_formats": ["jsonl"], "human_attended": launched,
                                            "human_channel": "TelegramConnector" if launched else None}},
            {"event": "run.interrupted", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    result.write_text('{"status": "interrupted"}', encoding="utf-8")
    before = ledger.read_text()
    with pytest.raises(ResumeRefused, match="attending|human attending"):
        asyncio.run(run_research(None, run_id="r1", resume=True, monitor_jsonl=ledger,
                                 human_handler=Handler() if given else None,
                                 human_channel=None if given else "none"))
    assert result.read_text(encoding="utf-8") == '{"status": "interrupted"}'
    (refused,) = [json.loads(line) for line in ledger.read_text().splitlines()[len(before.splitlines()):]
                  if json.loads(line)["event"] == "run.resume.refused"]
    assert said in refused["data"]["error"]


@pytest.mark.slow  # two detached backends, two spawned children
def test_a_reviewer_only_run_builds_its_team_by_spawn_is_killed_and_resumes_to_the_human(tmp_path, monkeypatch):
    """Step 6a row X: a topology launched from code, the reviewer alone (``schemas.topology.reviewer_only``),
    through production's CLI and its launch checks: the reviewer spawns a librarian and an analyst, which
    each file; the run dies once the analyst's report is in the reviewer's inbox; the resume restores both
    children (never briefed again), shows the report once, and the reviewer cites the analyst's receipt in
    the report the human ends the run on."""
    from auto_research.schemas.topology import reviewer_only
    from tests.resume_backend import PAPERS, TABULATOR

    (seat,) = reviewer_only().seats
    topology = reviewer_only().model_copy(update={"seats": (
        seat.model_copy(update={"edits": {"model": "reviewer/rev"}}),)})
    run = _Run(tmp_path, monkeypatch, "reviewer_only", topology=topology)
    run.leg(1, resume=False, kill={"event": "inbox.put", "actor": "reviewer", "text": f"report/{TABULATOR}/"})
    assert _counts(run, 1) == {"rev": 4, "lib": 4, "w0": 3}, _counts(run, 1)
    done = run.leg(2)
    assert done.verdict.title and not run.called(2, "lib") and not run.called(2, "w0")

    rows = run.rows()
    starts = _of(rows, "run.start")  # each life records its start, on the topology the launch recorded
    assert len(starts) == 2 and all(r["data"]["topology"] == starts[0]["data"]["topology"] for r in starts)
    assert starts[0]["data"]["topology"]["name"] == "reviewer_only" and len(starts[0]["data"]["topology"]["seats"]) == 1
    summaries = _of(rows, "preflight.summary")
    assert len(summaries) == 2 and all(not r["data"]["failed"] for r in summaries)
    # Each child opened once, by its spawn, under its parent and spawning call (a kill leaves it open; the
    # restore wires it again without spawning it).
    opened = [r["data"] for r in _of(rows, "unit.spawn") if r["actor"] in (PAPERS, TABULATOR)]
    assert [d["instance"] for d in opened] == [PAPERS, TABULATOR], opened
    assert all(d["parent"] == "reviewer" and d["call"] for d in opened)
    # Each child's spawn reviewed by the run's overseer first (row ON).
    assert [r["actor"] for r in _of(rows, "unit.turn.start") if r["actor"] != "reviewer"] == [
        "overseer", PAPERS, "overseer", TABULATOR]
    msg_id = f"report/{TABULATOR}/brief/1"
    assert [r["data"]["msg_id"] for r in _of(rows, "inbox.put", "reviewer")].count(msg_id) == 1
    assert sum(msg_id in r["data"]["msg_ids"] for r in _of(rows, "inbox.shown", "reviewer")) == 1
    (report,) = [r["data"] for r in _of(rows, "spawn.report") if r["data"]["instance"] == TABULATOR]
    assert report["handles"] and report["handles"][0] in " ".join(done.verdict.key_findings)
    assert [r["event"] for r in rows].count("run.finish") == 1 and len(_of(rows, "run.resume")) == 1
