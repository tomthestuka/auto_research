"""The detached backend of ``tests/test_resume_e2e.py`` and ``tests/test_ui_e2e.py``: production's CLI with
the run's outside faked. The parent's side is :func:`prepare` (one scaffold for both files: configuration,
fixture toolkit, stand-in keys, the spawner swap).

Run as ``python -m tests.resume_backend <the CLI's argv>`` in place of ``python -m auto_research``
(the test swaps the module name in the argv production's launcher builds, ``graph.detached``), it
installs the fakes below and then runs ``auto_research.__main__``, the production CLI, unchanged.

Faked, and nothing else (the boundaries the in-process slow tests fake too):

- the provider network: each model member of the test's ``models.yaml`` answered from this leg's
  script (``ScriptedProvider`` beneath production's ``ModelHandle``), routed by the member's name;
  tool call ids carry the leg, so a resumed process never reuses one; every call is appended to
  ``AR_RESUME_CALLS`` (leg, member, ordinal, what the model was sent);
- the literature, web and PDF download networks;
- three groups of the launch's preflight checks (:data:`SKIPPED`), every other check runs as production
  runs it: ``member_media`` (paid: a real call per member), ``anthropic_max_output`` (the Models API
  over the network), ``human_channel`` (a live ping of the person;
  the scripted connector is the person; a run attended on ``ui`` alone keeps it, not applicable there) and the six ``store_*`` checks (the fixture configuration
  declares no store: these runs hold no store keys, and a store needs its local servers, which this
  harness does not start; the CI leftovers notice runs);
- the data store's records: every unit's view is the stand-in (``tests.fixtures.store_records``), as
  the in-process slow tests have it;
- the ``/status`` reporter's model (member ``status``): :func:`status_monitor`, answering from what its own
  tool read of the run's log, unless a scenario scripts it;
- the person at the human channel (``resolve_handler``): a connector answering from this leg's script,
  taking the run's commands as Telegram's does (so ``/stop`` goes through ``dispatch_command``); a run
  attended on ``ui`` keeps production's handler (the browser is the person: the ``ui_*`` scenarios);
- the process's death: ``AR_RESUME_KILL`` names a ledger event (its suffix, actor and a text its data
  holds, the n-th such line); right after that line is written the process SIGKILLs itself.

Environment: ``AR_RESUME_SCENARIO`` (a name in :data:`SCENARIOS`), ``AR_RESUME_LEG`` (1, 2, ...),
``AR_RESUME_KILL`` (JSON or empty), ``AR_RESUME_CALLS`` (a JSONL path), ``AR_UI_RELEASE`` (the folder
:func:`released` watches); the configuration,
runtime folder and stand-in keys as any process of a run reads them. The run's product CSV
(``<run>/inputs/product.csv``) is written before the first leg's CLI starts, so a run launched from the
browser, whose id is not known ahead, has it too.
"""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import signal
import sys
from pathlib import Path
from typing import Any, Callable

QUESTION = "Tabulate the band ratios of the reduced product and state what they show."
PROBE = "Tabulate row 2 again."


# ── script items ──────────────────────────────────────────────────────────────────────────────


async def hold(sent: Any) -> Any:
    """The model call never returns: the process dies (or is stopped) during it."""
    await asyncio.Event().wait()


def stop_run(human: "Human") -> Callable[[Any], Any]:
    """The human's ``/stop`` through the production command, sent while this model call is held."""

    async def item(sent: Any) -> Any:
        from auto_research.hitl.commands import dispatch_command

        await dispatch_command("/stop", human.context)
        await asyncio.Event().wait()

    return item


def _write(role: str, **kwargs: Any) -> tuple[str, dict]:
    from tests.invariants.drivers import report_content

    return ("write_report", {"content": report_content(role, **kwargs)})


WAIT = ("wait_for_reply", {"timeout_s": 300})


def until(marker: str, *then: Any, spare: int = 12) -> list[Any]:
    """A parent's script that waits (``wait_for_reply``) until a call's text holds ``marker`` (a child's
    report, say), then answers with ``then`` in order: a parent's calls interleave with its children's
    work, so how many waits come first is the run's, never the script's. ``spare``: waits allowed."""
    done: list[int] = [0]

    def step(sent: Any) -> Any:
        if not done[0] and marker not in sent.user_text():
            return WAIT
        item = then[done[0]]
        done[0] += 1
        return item(sent) if callable(item) else item

    return [step] * (len(then) + spare)


END = ("turn_end", {"summary": "filed"})


def stored_record() -> dict:
    """The stored object the worker's data tool is handed (``tests.fixtures.store_records.RECORD``)."""
    from tests.fixtures.store_records import RECORD

    return RECORD


def child_name(leg: int, n: int = 1, member: str = "rev") -> str:
    """The name the reviewer gives the child it spawns on its ``n``-th call of leg ``leg`` (row 6a N: the
    child's instance and receipt source)."""
    return f"child_l{leg}_{member}_{n}"


# ── the scenarios: per leg, each member's script, the human's replies ──────────────────────────


#: The worker the coordinator spawns in :func:`coordinated` and :func:`pipeline` (its name and receipt source).
WORKER = "analyst_worker_0"


def coordinated(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The reviewer briefs the coordinator (``rebrief`` of its starting seat); the coordinator spawns a
    worker, which runs a two-call batch (killed with the second call in flight), files (killed once its
    turn_end was accepted); the coordinator re-briefs it on a probe (round 2; killed mid revision); the
    revision files, the coordinator files, the reviewer reports to the human."""
    from tests.invariants.drivers import tool_named

    rebrief = ("rebrief", {"child": "analyst_lead", "brief": "Tabulate the band ratios."})
    spawn = ("spawn", {"definition": "analyst", "name": WORKER,
                       "brief": f"Run the band position-angle summary on {product} and tabulate the band ratios."})
    probe = ("rebrief", {"child": WORKER, "brief": PROBE})
    if leg == 1:
        return {"rev": [rebrief, WAIT], "lead": [spawn, WAIT],
                "w0": [lambda sent: [(tool_named(sent, "band_pa_summary"), {"csv_path": str(product),
                                                                             "src": dict(stored_record())}),
                                     ("list_env", {})]]}
    if leg == 2:
        return {"rev": [WAIT], "lead": [WAIT], "w0": [_write("worker"), END]}
    if leg == 3:
        return {"rev": [WAIT, WAIT], "lead": until(f"[Report from {WORKER}]", probe), "w0": [_write("worker")]}
    return {"w0": [END], "lead": until("(brief/2;", _write("lead"), END),
            "rev": until("[Report from analyst_lead]", _write("reviewer"), END), "human": ["done"]}


def spawn(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The reviewer spawns a librarian (killed before its brief), then an analyst worker that runs a
    toolkit tool and files (killed once its report is in the reviewer's inbox); the human stops the
    run while the reviewer reads it; the resumed run reports to the human."""
    from tests.invariants.drivers import tool_named

    if leg == 1:
        return {"rev": [("spawn", {"definition": "librarian_io", "name": child_name(1),
                                   "brief": "Find one paper on band ratios."})]}
    if leg == 2:
        return {"rev": [("spawn", {"definition": "analyst", "name": child_name(2),
                                   "brief": f"Run the band position-angle summary on {product} and report it."}),
                        ("wait_for_reply", {"timeout_s": 300})],
                "w0": [lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(stored_record())}),
                       _write("worker"), END]}
    if leg == 3:
        return {"rev": [stop_run(human)]}
    return {"rev": [_write("reviewer"), END], "human": ["done"]}


def human_query(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The reviewer spawns an analyst worker, which files; the reviewer's message resumes the child's
    kept turn, which asks the human; the run dies while the human is asked (the child mid-resume).
    The resumed child goes on in that resume, tells the reviewer, and files; the reviewer, waiting for
    it again as before the stop, hears its text, waits for its end, and reports."""
    child = child_name(1)
    # Leg 2 dies inside the resume's restore steps (no model call); leg 3 is the resume that finishes.
    if leg == 1:
        return {"rev": [("spawn", {"definition": "analyst", "name": child,
                                   "brief": "Say in one line what band ratios are."}),
                        ("wait_for_reply", {"timeout_s": 300}),
                        ("message", {"to": child, "text": "Ask the human which band to tabulate first."}),
                        ("wait_for_reply", {"timeout_s": 300})],
                "w0": [_write("worker"), END, ("message", {"to": "human", "text": "Which band first?"})],
                "human": [hold]}
    return {"w0": [("message", {"to": "reviewer", "text": "The human did not answer."}), END],
            "rev": [("wait_for_reply", {"timeout_s": 300}), ("wait_for_reply", {"timeout_s": 300}),
                    _write("reviewer"), END],
            "human": ["done"]}


#: The human's reply to the reviewer's first report in :func:`stale_kept`: it starts the root's next turn.
GO_ON = "Spawn an analyst to say in one line what band ratios are."


def stale_kept(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The reviewer files its first turn (``route@0``) to the human, whose reply starts its next
    (``route@1``); there it spawns a worker and waits; the child files; the run dies with the child's
    report in the reviewer's inbox. The resumed reviewer reads it in ``route@1``, never in a resume of
    the turn it filed before."""
    if leg == 1:
        return {"rev": [_write("reviewer"), END,
                        ("spawn", {"definition": "analyst", "name": child_name(1, 3),
                                   "brief": "Say in one line what band ratios are."}), WAIT],
                "w0": [_write("worker"), END], "human": [GO_ON]}
    return {"rev": [_write("reviewer"), END], "human": ["done"]}


#: The job the reviewer asks its child in :func:`job` (row RC2), as the ``ask`` tool lays it out.
JOB = "# question\nWhat band ratio does the product give?\n# wanted\nThe ratio, a number with its receipt.\n"


def job_name(leg: int = 1, n: int = 3) -> str:
    """The job the reviewer's ``ask`` on its ``n``-th call of leg ``leg`` sends (row RC2)."""
    return f"reviewer/L{leg}revc{n}_0"


def job(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row RC2: the reviewer spawns an analyst worker, which files; it asks that child a job (killed
    once the job is recorded, the ask in flight); the child answers with a toolkit result (killed
    mid answer turn, then once its answer is in the reviewer's inbox, before the delivery's line); the
    reviewer, waiting each time, cites the answer's receipt in its report to the human."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named

    child = source = child_name(1)
    if leg == 1:
        return {"rev": [("spawn", {"definition": "analyst", "name": child,
                                   "brief": "Say in one line what band ratios are."}),
                        ("wait_for_reply", {"timeout_s": 300}), ("ask", {"to": child, "brief": JOB})],
                "w0": [_write("worker"), END]}
    if leg == 2:
        return {"rev": [("wait_for_reply", {"timeout_s": 300})],
                "w0": [lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(stored_record())})]}
    if leg == 3:
        # The child files only once the reviewer's own call is sent (the kill is the answer's put into the
        # reviewer's inbox, which the child's filing would otherwise reach before the reviewer's resume
        # has made its call: the reviewer's call is then never made).
        return {"rev": [("wait_for_reply", {"timeout_s": 300})],
                "w0": [after(calls=("rev",), then=lambda sent: ("write_report", {"content": (
                    "# status\nsucceeded\n# answer\nThe band ratio is "
                    f"{{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}.\n")})), END]}
    return {"rev": [("wait_for_reply", {"timeout_s": 300}),
                    lambda sent: ("write_report", {"content": report_content(
                        "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), source, 'r')[0]}#/ratio}}}}.")}),
                    END],
            "human": ["done"]}


def job_queued(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row RC2 review 3: the reviewer briefs the librarian (a starting seat, by ``rebrief``), which files;
    the reviewer's message resumes the librarian's kept turn, and it asks the librarian a job, which waits
    behind that resume; the run dies once the job is recorded. The resumed run goes on with the stopped
    resume first, then answers the job (re-issued to the starting unit) in a turn of its own."""
    from tests.invariants.drivers import handles_shown, report_content

    async def ask_after_the_resume_began(sent: Any) -> Any:
        await asyncio.sleep(1.0)
        return ("ask", {"to": "librarian_io", "brief": JOB})

    if leg == 1:
        return {"rev": [("rebrief", {"child": "librarian_io", "brief": "Find one paper on band ratios."}), WAIT,
                        ("message", {"to": "librarian_io", "text": "Which band does the paper favour?"}),
                        ask_after_the_resume_began],
                "lib": [("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
                        lambda sent: ("write_report", {"content": report_content(
                            "librarian", support=handles_shown(sent, "lib", "p")[-1:])}), END, hold]}
    return {"lib": [END, ("write_report", {"content": "# status\nsucceeded\n# answer\nThe paper names no ratio.\n"}),
                    END],
            "rev": [WAIT, WAIT, _write("reviewer"), END],
            "human": ["done"]}


def pipeline(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row K8: the reviewer briefs the coordinator (the holder, on its own vendor), which briefs one coding
    link; the run dies as the link opens (1); the restart reopens it at no credit, its coder writes the
    tool, the coordinator submits and the co-lead rejects; the run dies after that submission (2); the
    restart reopens it from that submission, the coordinator submits again, the co-lead approves; the run
    dies with the change in the merge queue (3); the restart lands it again, and the run dies right after
    the fast-forward, before the commit is recorded (4); the restart adopts the landed commit, the
    coordinator files and the reviewer reports to the human (5). ``coder``: the author process's turns."""
    from tests.invariants.drivers import brief_step, coder_edit, review_script, submit_step

    if leg == 1:
        return {"rev": [("rebrief", {"child": "analyst_lead", "brief": "Tabulate the band ratios."}), WAIT],
                "lead": [brief_step()]}
    if leg == 2:
        return {"rev": [WAIT], "lead": [WAIT, submit_step()], "coder": [coder_edit()], "colead": review_script(False)}
    if leg == 3:
        return {"rev": [WAIT], "lead": [WAIT, submit_step()], "coder": [{}], "colead": review_script(True)}
    if leg == 4:
        return {"rev": [WAIT]}  # its turn goes on at the start; the landing at the restart may come first
    return {"lead": [_write("lead"), END], "rev": until("[Report from analyst_lead]", _write("reviewer"), END),
            "human": ["done"]}


#: The re-brief the reviewer hands its child in :func:`rebrief` (row 6a N).
REBRIEF = "Now say in one line which band ratio is largest."


def rebrief(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row 6a N: the reviewer spawns a named analyst worker, which files; it re-briefs the child, and the
    run dies once the re-brief is recorded (the rebrief call in flight). The resumed run restores the
    child under its name, answers the rebrief from the ledger, runs the child's second brief once, and
    the reviewer, waiting for its report, reports to the human."""
    child = child_name(1)
    if leg == 1:
        return {"rev": [("spawn", {"definition": "analyst", "name": child,
                                   "brief": "Say in one line what band ratios are."}),
                        ("wait_for_reply", {"timeout_s": 300}),
                        ("rebrief", {"child": child, "brief": REBRIEF})],
                "w0": [_write("worker"), END]}
    return {"rev": [("wait_for_reply", {"timeout_s": 300}), _write("reviewer"), END],
            "w0": [_write("worker"), END],
            "human": ["done"]}


#: The children the reviewer of :func:`reviewer_only` spawns (their names and receipt sources).
PAPERS, TABULATOR = "papers", "tabulator"


def reviewer_only(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Step 6a row X: a run whose topology is the reviewer alone (``schemas.topology.reviewer_only``). The
    reviewer builds its team by ``spawn``: a librarian, which files, then an analyst, which runs a toolkit
    tool and files; the run dies once the analyst's report is in the reviewer's inbox. The resumed
    reviewer reads it, cites the analyst's receipt in its report, and the human's ``done`` ends the run."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named

    if leg == 1:
        return {"rev": [("spawn", {"definition": "librarian_io", "name": PAPERS,
                                   "brief": "Find one paper on band ratios."}), WAIT,
                        ("spawn", {"definition": "analyst", "name": TABULATOR,
                                   "brief": f"Run the band position-angle summary on {product} and report it."}),
                        WAIT],
                "lib": [("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
                        lambda sent: ("write_report", {"content": report_content(
                            "librarian", support=handles_shown(sent, PAPERS, "p")[-1:])}), END],
                "w0": [lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product),
                                                                            "src": dict(stored_record())}),
                       lambda sent: ("write_report", {"content": report_content(
                           "worker", claim=f"The band ratio is {{{{{handles_shown(sent, TABULATOR, 'r')[0]}#/ratio}}}}.")}),
                       END]}
    return {"rev": until(f"[Report from {TABULATOR}]", lambda sent: ("write_report", {"content": report_content(
                "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), TABULATOR, 'r')[0]}#/ratio}}}}.")}),
                END),
            "human": ["done"]}


#: The run's id (``install``), so a script item can wait on the run's own ledger (:func:`after`).
RUN_ID: str | None = None


def ledger_rows() -> list[dict[str, Any]]:
    """The run's ledger as this process reads it now."""
    from auto_research.monitor.events import read_rows
    from auto_research.sandbox.workspace import resolve_record

    path = resolve_record(str(RUN_ID), "monitor.jsonl")
    return list(read_rows(path)) if path.exists() else []


def called(member: str) -> bool:
    """Whether ``member``'s model was sent a call in this leg (the provider network's own log)."""
    path = Path(os.environ["AR_RESUME_CALLS"])
    leg = int(os.environ["AR_RESUME_LEG"])
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return any(c["leg"] == leg and c["member"] == member for c in map(json.loads, lines))


def after(*lines: tuple[str, str | None, str], then: Any, calls: tuple[str, ...] = (),
          timeout: float = 120.0) -> Callable[[Any], Any]:
    """A script item that waits until the run's ledger holds a line for each ``(event, actor, text)`` (the
    event's suffix, its actor or any, a text its data holds) and each member of ``calls`` was sent a model
    call, then answers ``then``: what a model would do once the work it waits on is under way, read from
    the run's own records rather than a count of calls."""

    def holds(rows: list[dict[str, Any]], event: str, actor: str | None, text: str) -> bool:
        return any(r["event"].endswith(event) and actor in (None, r.get("actor"))
                   and text in json.dumps(r.get("data") or {}, default=str) for r in rows)

    async def item(sent: Any) -> Any:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while not (all(holds(ledger_rows(), *line) for line in lines) and all(map(called, calls))):
            if loop.time() > end:
                raise RuntimeError(f"the ledger never held {lines}")
            await asyncio.sleep(0.2)
        return then(sent) if callable(then) else then

    return item


#: The subtree :func:`subtree_stop` stops: the coordinator's child and the child's own child (row S5).
STOP_WORKER, STOP_HELPER = "stop_worker", "stop_helper"


def subtree_stop(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row S5: the reviewer briefs the coordinator, which spawns ``stop_worker`` (granted to spawn analysts);
    the worker spawns ``stop_helper`` (member ``w1``, whose call never returns), asks the librarian a job
    (its answer turn never returns) and waits; the reviewer asks the worker a job (it waits behind the
    worker's turn). Once all of it is under way the coordinator stops the worker: warned, then confirmed;
    the run dies at the kill point the test names. The resumed run completes the stop once; the
    coordinator files; the reviewer re-briefs the librarian, which files (its answer turn the stop ended no
    longer holds it), and reports to the human."""
    from tests.invariants.drivers import handles_shown, report_content

    if leg == 1:
        spawn_worker = ("spawn", {"definition": "analyst", "name": STOP_WORKER, "grant": {"spawn": ["analyst"]},
                                  "brief": f"Tabulate the band ratios of {product}, splitting the work with a helper."})
        ready = after(("unit.turn.start", STOP_HELPER, ""), ("unit.turn.start", "librarian_io", "job/"),
                      ("job.task", None, f'"to": "{STOP_WORKER}"'), calls=("w1", "lib"),
                      then=("stop", {"child": STOP_WORKER}))
        return {"rev": [("rebrief", {"child": "analyst_lead", "brief": "Tabulate the band ratios."}),
                        after(("unit.spawn", STOP_WORKER, ""), then=("ask", {"to": STOP_WORKER, "brief": JOB})),
                        WAIT, WAIT, WAIT],
                "lead": [spawn_worker, ready, ("stop", {"child": STOP_WORKER, "confirm": True}), WAIT, WAIT],
                "w0": [("spawn", {"definition": "analyst", "name": STOP_HELPER, "model": "analyst/w1",
                                  "brief": "Tabulate the soft band's ratio."}),
                       ("ask", {"to": "librarian_io", "brief": JOB}), WAIT, WAIT],
                "w1": [hold], "lib": [hold]}
    return {"lead": [_write("lead"), END],
            "rev": [after(("spawn.report", None, '"instance": "analyst_lead"'),
                          then=("rebrief", {"child": "librarian_io", "brief": "Find one paper on band ratios."})),
                    after(("spawn.report", None, '"instance": "librarian_io"'), then=_write("reviewer")), END],
            "lib": [("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1}),
                    lambda sent: ("write_report", {"content": report_content(
                        "librarian", support=handles_shown(sent, "lib", "p")[-1:])}), END],
            "human": ["done"]}


def subtree_stop_pipeline(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Row S5 (plan §4.1): the reviewer briefs the coordinator (the holder), which briefs one coding link; the
    coder writes the tool and the link stays open while the holder waits; the reviewer stops the
    coordinator (warned, then confirmed) and the run dies at the kill point the test names, before the
    holder's chain closed the link. The resumed run closes the link ``stopped`` without starting a coder,
    and the reviewer reports to the human."""
    from tests.invariants.drivers import brief_step, coder_edit

    if leg == 1:
        ready = after(("coder.turn_end", None, ""), then=("stop", {"child": "analyst_lead"}))
        return {"rev": [("rebrief", {"child": "analyst_lead", "brief": "Tabulate the band ratios."}), ready,
                        ("stop", {"child": "analyst_lead", "confirm": True}), WAIT],
                "lead": [brief_step(), WAIT, hold], "coder": [coder_edit()]}
    # A coder started at the restart would read this empty script and fail: none may start.
    return {"rev": [_write("reviewer"), END], "coder": [], "human": ["done"]}


def status_monitor(answers: int = 20) -> list[Any]:
    """The ``/status`` reporter's script (``hitl.commands``, the bare-harness ``StatusMonitorAgent``), up to
    ``answers`` questions: it reads the run's spawns through its own tool (``brief_history``, filtered to
    ``unit.spawn``), then answers from what that tool returned: "<instance> was spawned" for each row
    (the row's actor), so its answer holds only what the log it was sent says."""

    def step(sent: Any) -> Any:
        results = getattr(sent.messages[-1], "results", None) or ()
        if not results:
            return ("brief_history", {"event_prefix": "unit.spawn", "order": "head"})
        rows = [line.split(" · ") for result in results for line in str(result.content).splitlines()
                if line.startswith("#")]
        return "From the run's log: " + "; ".join(f"{row[5]} was spawned" for row in rows if len(row) > 5) + "."

    return [step] * (2 * answers)


# ── the browser's scenarios (``tests/test_ui_e2e.py``): the person is production's ``ui`` channel ──────


#: The analyst the root spawns in the ``ui_*`` scenarios (its name and receipt source).
UI_WORKER = "ui_worker"
#: The root's question to the human in :func:`ui_watch`.
ASK = "Which energy band should the ratio use?"
#: How a human's reply reaches a unit (``run_control``): the head of its inbox text.
REPLIED = "[Reply from the human]"
#: The folder :func:`released` watches (``Team.release`` writes ``<folder>/<run id>``).
RELEASE_ENV = "AR_UI_RELEASE"


def in_order(*steps: tuple[str | None, Any], spare: int = 20) -> list[Any]:
    """A unit's script of ``(marker, item)`` steps: each item answers once a call's text holds its marker
    (``None``: at once), the calls before it waiting (``wait_for_reply``), so how many waits come first is
    the run's, never the script's. ``spare``: waits allowed."""
    done: list[int] = [0]

    def step(sent: Any) -> Any:
        marker, item = steps[done[0]]
        if marker is not None and marker not in sent.user_text():
            return WAIT
        done[0] += 1
        return item(sent) if callable(item) else item

    return [step] * (len(steps) + spare)


def released(then: Any) -> Callable[[Any], Any]:
    """A model call held until the test releases the run (``Team.release``: a file named after the run in
    the folder :data:`RELEASE_ENV` names), then answering ``then``."""

    async def item(sent: Any) -> Any:
        flag = Path(os.environ[RELEASE_ENV]) / str(RUN_ID)
        while not flag.exists():
            await asyncio.sleep(0.2)
        return then(sent) if callable(then) else then

    return item


def _ui_spawn(product: Path) -> tuple[str, dict]:
    return ("spawn", {"definition": "analyst", "name": UI_WORKER,
                      "brief": f"Run the band position-angle summary on {product} and report the band ratio."})


def _ui_summary(product: Path) -> Callable[[Any], Any]:
    from tests.invariants.drivers import tool_named

    return lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(stored_record())})


def _ratio(handles: list[str]) -> str:
    return f"{{{{{handles[0]}#/ratio}}}}"


def _ui_worker_report(*, figure: bool = False) -> Callable[[Any], Any]:
    """The worker's report citing its summary's band ratio (``figure``: placing its first figure)."""
    from tests.invariants.drivers import handles_shown, report_content

    def item(sent: Any) -> Any:
        text = report_content("worker", claim=f"The band ratio is {_ratio(handles_shown(sent, UI_WORKER, 'r'))}.")
        return ("write_report", {"content": text + ("# figures\n- [self:1]\n" if figure else "")})

    return item


def ui_hold(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """Leg 1: the root's first model call holds until the test releases the run, then it spawns
    ``ui_worker`` (whose call holds) and waits. Leg 2 (a resume): the root files its report to the human."""
    if leg == 1:
        return {"rev": [released(_ui_spawn(product)), *[WAIT] * 20], "w0": [hold]}
    return {"rev": [_write("reviewer"), END]}


def ui_watch(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The root spawns ``ui_worker``, which runs its toolkit tool; its next model call holds until the
    ledger records the human's steer, then writes its report (its last call carries the steer) and files;
    once the worker's report is in, the root asks the human :data:`ASK` and waits; answered, it files a report on the band ratio that
    restates the human's words. The person is the browser."""
    from tests.invariants.drivers import handles_in, report_content

    def report(sent: Any) -> Any:
        text = sent.user_text()
        said = text[text.rindex(REPLIED) + len(REPLIED):].strip().splitlines()[0]
        claim = f"The band ratio is {_ratio(handles_in(text, UI_WORKER, 'r'))}, in the band the human chose: {said}"
        return ("write_report", {"content": report_content("reviewer", claim=claim)})

    return {"rev": in_order((None, _ui_spawn(product)),
                            (f"[Report from {UI_WORKER}]", ("message", {"to": "human", "text": ASK})),
                            (REPLIED, report), (None, END)),
            "w0": [_ui_summary(product), after(("hitl.command", None, "steer"), then=_ui_worker_report()), END]}


def ui_report(leg: int, product: Path, human: "Human") -> dict[str, Any]:
    """The root spawns ``ui_worker``, which runs its toolkit's value tool and its figure tool (the ratio by
    reference) and files a report citing the value and placing the figure; the root files a report citing
    the value and showing the figure. The person is the browser."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named

    def plot(sent: Any) -> Any:
        return (tool_named(sent, "plot_band_ratio"),
                {"ratios": [{"$ref": f"{handles_shown(sent, UI_WORKER, 'r')[0]}#/ratio"}]})

    def report(sent: Any) -> Any:
        text = sent.user_text()
        claim = f"The band ratio is {_ratio(handles_in(text, UI_WORKER, 'r'))} (Figure 1)."
        figure = handles_in(text, UI_WORKER, "f")[0]
        return ("write_report", {"content": report_content("reviewer", claim=claim) + f"# figures\n- {figure}\n"})

    return {"rev": in_order((None, _ui_spawn(product)), (f"[Report from {UI_WORKER}]", report), (None, END)),
            "w0": [_ui_summary(product), plot, _ui_worker_report(figure=True), END]}


SCENARIOS: dict[str, Callable[[int, Path, "Human"], dict[str, Any]]] = {
    "coordinated": coordinated, "spawn": spawn, "human_query": human_query, "stale_kept": stale_kept, "job": job,
    "job_queued": job_queued, "pipeline": pipeline, "rebrief": rebrief, "reviewer_only": reviewer_only,
    "subtree_stop": subtree_stop, "subtree_stop_pipeline": subtree_stop_pipeline,
    "ui_hold": ui_hold, "ui_watch": ui_watch, "ui_report": ui_report}


# ── the parent's side: one scaffold for every detached scripted run ─────────────────────────────


#: The repository root (on the backend's ``PYTHONPATH``, so ``-m tests.resume_backend`` imports).
REPO = Path(__file__).resolve().parents[1]
#: Each role's members, named so the backend's scripted network answers each seat from its own script: the
#: analysts a parent spawns run on the role's first member (``w0``); the coordinating seat names ``lead``; a
#: spawn naming ``analyst/w1`` runs on its own script (row S5's grandchild).
MEMBERS = {"reviewer": ["rev"], "librarian_io": ["lib"], "analyst": ["w0", "lead", "w1"],
           # Every run holds the overseer (row ON); the backend approves each spawn on its script.
           "overseer": ["overseer"],
           # The /status reporter (``hitl.commands``): answers from the run's log on its script.
           "status_monitor": ["status"]}
#: The run's topology (``config/topology.yaml`` of the run's configuration): the default team, each seat
#: naming its member.
SEAT_MEMBERS = {"reviewer": "reviewer/rev", "librarian_io": "librarian_io/lib", "analyst_lead": "analyst/lead"}


def prepare(tmp_path: Path, monkeypatch: Any, *, pipeline: bool = False, config: dict[str, Any] | None = None,
            spawned: Callable[[int], None] | None = None) -> Path:
    """Set up this process so production's detached launcher (``graph.detached``) starts this module's
    backend in place of ``python -m auto_research``, and return the fixture toolkit's root. Skipped
    without the bwrap jail. Through ``monkeypatch``: the runtime folder ``<tmp_path>/runtime``; the stand-in
    keys (and every key the launch's ``required_env`` asks for), tracing off; the backend's
    ``PYTHONPATH``; the fixture toolkit (``pipeline``: without its store tools, for the coding pipeline's
    CI; else its data tool handed the stored object) and its configuration ``<tmp_path>/config``
    (``drivers._DEFAULT_CONFIG`` and ``config`` over it; :data:`MEMBERS`, the default topology on
    :data:`SEAT_MEMBERS`); the spawner swap (``spawned`` is told each backend's pid). The scenario, leg,
    kill point and call log are the caller's to set (``AR_RESUME_*``)."""
    import pytest
    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.graph import detached
    from auto_research.graph.runtime import read_topology
    from auto_research.models import registry
    from auto_research.sandbox.jail import jail_available
    from tests.conftest import TRACING_OFF
    from tests.fixtures import toolkit as fixture
    from tests.invariants import drivers

    ok, why = jail_available()
    if not ok:
        pytest.skip(f"a detached scripted run needs the bwrap jail ({why})")
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    for name, value in {**drivers._STAND_IN_KEYS, **TRACING_OFF}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(REPO), os.environ.get("PYTHONPATH")])))
    prefix = Path(sys.prefix)
    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=prefix.name)
    if pipeline:
        # The coding pipeline's CI judges a tree with no store tool (no store runs here).
        drivers._drop_store_tools(root)
    else:
        drivers._read_a_record(root)  # the worker's data tool is handed the stored object (value boxes row 6)
    folder = fixture.write_config(tmp_path / "config", root, analysis_prefix=prefix,
                                  **{**drivers._DEFAULT_CONFIG, **(config or {})})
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
    (folder / "models.yaml").write_text(yaml.safe_dump({"roles": roles}, sort_keys=False), encoding="utf-8")
    # The run's team: the configured default topology, each seat on its own scripted member.
    team = read_topology(repo_config_dir() / "topology.yaml")
    team = team.model_copy(update={"seats": tuple(
        seat.model_copy(update={"edits": {**seat.edits, "model": SEAT_MEMBERS[seat.name]}}) for seat in team.seats)})
    (folder / "topology.yaml").write_text(yaml.safe_dump(team.model_dump(mode="json"), sort_keys=False),
                                          encoding="utf-8")
    (folder / "model_capabilities.yaml").write_bytes((repo_config_dir() / "model_capabilities.yaml").read_bytes())
    monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))
    # Every key the launch's required_env asks of this configuration, a stand-in (the networks are
    # faked), so the run reads no person's .env.
    from auto_research import env as app_env

    for group in (*app_env._REQUIRED, *app_env._model_key_groups()[0]):
        if not any(os.environ.get(name) for name in group):
            monkeypatch.setenv(group[0], f"freeze-{group[0].lower()}")
    real = detached._spawn_orphaned

    def spawn(argv: list[str], log: Path, env: dict[str, str] | None = None) -> int:
        assert argv[1:3] == ["-m", "auto_research"], argv  # production's launcher argv
        pid = real([argv[0], "-m", "tests.resume_backend", *argv[3:]], log, env)
        if spawned is not None:
            spawned(pid)
        return pid

    monkeypatch.setattr(detached, "_spawn_orphaned", spawn)
    return root


# ── the fakes ───────────────────────────────────────────────────────────────────────────────


class Human:
    """The person at the human channel: answers each query with the next reply (a callable reply is
    awaited, :func:`hold` never answers); takes the run's commands."""

    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.context: Any = None

    def attach_commands(self, context: Any) -> None:
        self.context = context

    async def notify(self, text: str) -> None:
        return None

    async def __call__(self, query: Any) -> Any:
        from auto_research.schemas.hitl import HumanResponse

        if not self.replies:
            raise RuntimeError(f"a human query came past the end of the script: {query.message!r}")
        reply = self.replies.pop(0)
        if callable(reply):
            reply = await reply(query)
        return HumanResponse(query_id=query.id, answer=reply)


class Network:
    """The provider network of every member: each member's calls answered from its script."""

    def __init__(self, leg: int, scripts: dict[str, list[Any]], log: Path) -> None:
        from tests.doubles import ScriptedProvider

        self.leg, self.log = leg, log
        self.nets: dict[str, ScriptedProvider] = {}
        for member, script in scripts.items():
            net = self.nets[member] = ScriptedProvider()
            net.load(script)

    async def call(self, messages: Any, config: Any, **kwargs: Any) -> Any:
        from tests.invariants.drivers import ScriptError, Sent

        member = config.name
        net = self.nets.get(member)
        sent = Sent(messages=list(messages), tools=[t["name"] for t in kwargs.get("tools") or ()],
                    tool_choice=kwargs.get("tool_choice", "auto"), images=[], documents=[])
        n = (len(net.sent) if net is not None else 0) + 1
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"leg": self.leg, "member": member, "n": n, "text": sent.user_text(),
                                     "left": len(net.script) if net is not None else None}) + "\n")
        if net is None:
            raise ScriptError(f"leg {self.leg}: member {member!r} has no script")
        response = await net.call(messages, config, **kwargs)
        calls = [c.model_copy(update={"id": f"L{self.leg}{member}{c.id}"}) for c in response.tool_calls or ()]
        return response.model_copy(update={"tool_calls": calls}) if calls else response


#: The launch checks this harness leaves out, each with why (every other check runs).
SKIPPED = {
    "member_media": "paid: one image and one PDF per member through the real provider",
    "anthropic_max_output": "network: the Models API through the real provider (row CAP)",
    "model_prices": "the fixture configuration's stand-in members (`fake`) are models litellm cannot price; "
                    "calls are priced at litellm's own map",
    "human_channel": "a live ping of the person at the channel; the scripted connector is the person "
                     "(a run attended on `ui` alone keeps it: production's check reads not applicable there)",
    **{f"store_{name}": "the fixture configuration declares no store, and a store needs its local servers"
       for name in ("config", "servers", "admin", "buckets", "catalog", "integrity")},
}


async def preflight(*, human_handler: Any = None, monitor: Any = None) -> None:
    """Production's launch checklist (``preflight.build_default_preflight``) without :data:`SKIPPED`; a run
    attended on ``ui`` alone (production's edge with no channel) keeps ``human_channel``, which reads not
    applicable there (row LV6b-P of ui_e2e)."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.preflight import Preflight, build_default_preflight

    full, kept = build_default_preflight(human_handler=human_handler), Preflight()
    missing = set(SKIPPED) - set(full.names()) - {"human_channel"}
    if missing:
        raise RuntimeError(f"the harness skips checks production no longer registers: {sorted(missing)}")
    on_ui = isinstance(human_handler, HumanEdge) and human_handler.inner is None
    skipped = set(SKIPPED) - ({"human_channel"} if on_ui else set())
    for name, check in full._checks:
        if name not in skipped:
            kept.register(name, check)
    await kept.run_checklist(monitor=monitor)


def _kill_at(spec: dict[str, Any]) -> None:
    """SIGKILL this process right after the n-th ledger line matching ``spec`` is written."""
    from auto_research.monitor.events import RunMonitor

    original = RunMonitor._append
    seen = [0]

    def _append(self: Any, team: str, event: str, **kwargs: Any) -> Any:
        written = original(self, team, event, **kwargs)
        if (event.endswith(spec["event"]) and spec.get("actor") in (None, kwargs.get("actor"))
                and spec.get("text", "") in json.dumps(kwargs.get("data") or {}, default=str)):
            seen[0] += 1
            if seen[0] == int(spec.get("nth", 1)):
                os.kill(os.getpid(), signal.SIGKILL)
        return written

    RunMonitor._append = _append


def install(argv: list[str]) -> None:
    from auto_research.graph import runtime
    from auto_research.models import registry
    from auto_research.sandbox.workspace import run_dir
    from auto_research.sources import WebSource, downloads
    from tests.invariants import drivers

    global RUN_ID
    leg = int(os.environ["AR_RESUME_LEG"])
    run_id = RUN_ID = argv[argv.index("--run-id") + 1]
    product = run_dir(run_id) / "inputs" / "product.csv"
    if not product.exists():  # the run's product, written before its first leg (a UI launch names no id ahead)
        product.parent.mkdir(parents=True, exist_ok=True)
        product.write_text(drivers._PRODUCT_CSV, encoding="utf-8")
    human = Human()
    scripts = SCENARIOS[os.environ["AR_RESUME_SCENARIO"]](leg, product, human)
    human.replies = list(scripts.pop("human", ()))
    coder = scripts.pop("coder", None)
    if coder is not None:
        # The author process (``scenario["coder"]``): the Claude SDK client of each coding session.
        from auto_research.sandbox import merge_flow
        from tests.invariants.drivers import _CoderScript
        from tests.doubles import ScriptedCoderClient

        author = _CoderScript()
        author.load(coder)
        merge_flow._default_sdk_client_factory = lambda options: ScriptedCoderClient(options, author)
    # The overseer (every run holds it, row ON) approves every spawn, unless the scenario scripts it; the
    # status monitor answers each /status from the run's log.
    scripts.setdefault("overseer", drivers.approving_overseer().script)
    scripts.setdefault("status", status_monitor())
    network = Network(leg, scripts, Path(os.environ["AR_RESUME_CALLS"]))
    registry.provider_for = lambda vendor: network
    downloads.download_pdf = drivers._download
    WebSource.search = drivers._web_search
    WebSource.fetch = drivers._web_fetch
    from auto_research.agents import roles

    roles._default_sources = drivers._sources

    runtime.run_preflight = preflight
    # The store's records: every unit's view is the stand-in (these runs bind no store), so the worker's
    # value, handed the stored object, is evidence whose chain reaches the store (value boxes row 6).
    from tests.fixtures.store_records import stand_in_every_unit
    from tests.doubles import StoreRecordsStandIn

    stand_in_every_unit(setattr, StoreRecordsStandIn(held=(drivers.STORE_RECORD, drivers.VALIDATION_RECORD)))
    # The person: the scripted connector, unless the run is attended on ``ui`` (the browser is the person:
    # production's channel serves the run's UI socket).
    if "--human" not in argv or argv[argv.index("--human") + 1] != "ui":
        runtime.resolve_handler = lambda handler=None, channel=None: human
    kill = os.environ.get("AR_RESUME_KILL")
    if kill:
        _kill_at(json.loads(kill))


if __name__ == "__main__":
    install(sys.argv[1:])
    sys.argv = ["auto_research", *sys.argv[1:]]
    runpy.run_module("auto_research", run_name="__main__", alter_sys=True)
