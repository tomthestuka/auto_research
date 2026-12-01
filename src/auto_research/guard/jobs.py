"""Report validation as a CI-style pipeline (row RC0; user ruling 2026-11-23: "a report's validator
works like a CI pipeline, with different report classes collecting different jobs").

A report class (a result report kind, a brief kind, the co-lead's verdict) runs an ordered list of
named jobs, configured in ``orchestration.yaml`` (``report_jobs:``, ruling 3; the names resolve in
``agents.report_jobs``). Each job belongs to one of :data:`JOB_NAMES`, runs at one stage (a
``write_report``/``edit_report`` or ``turn_end``) and returns its problems; a refusal lists them under
``<report> · <job>:``. Two rules hold for every class:

1. a report's ``parse`` problem stops that report's later jobs (nothing else can be read yet);
2. ``render`` jobs run only once every other job of every report of the turn is clean.

This module is the data model and the runner only: it imports nothing of ours.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

#: The jobs a class may hold, in the order a class lists them and a refusal shows them.
JOB_NAMES: tuple[str, ...] = ("parse", "resolve", "evidence", "route", "render")
#: When a job runs: on a write to the report (``write``) or when the turn ends (``turn_end``).
Stage = Literal["write", "turn_end"]
#: The id of a turn's result report (``agents.react.RESULT_REPORT``).
RESULT = "result"


@dataclass(frozen=True)
class Job:
    """One job: the group it is listed under (one of :data:`JOB_NAMES`), the stage it runs at and its
    check, ``check(turn, report) -> problem texts`` (``turn`` a :class:`UnitTurn`, ``report`` the
    report or brief it judges; each text says what is wrong and what to write)."""

    name: str
    stage: Stage
    check: Callable[[Any, Any], Any]  # list[str], or an awaitable of it for a job doing I/O

    def __post_init__(self) -> None:
        if self.name not in JOB_NAMES:
            raise ValueError(f"a job is one of {', '.join(JOB_NAMES)}, not {self.name!r}")


class Problem(NamedTuple):
    """One problem a job found: the report it is on (``result`` or a brief's id), the job, its text."""

    report: str
    job: str
    text: str


@dataclass(frozen=True)
class UnitTurn:
    """What a turn's jobs read: one shape for every check.

    ``report`` is the turn's report holder (a report workspace; the librarian's: its provider);
    ``cycle`` the lead's; ``lookup``, ``budgets`` and ``render`` the reviewer's; ``viewable`` what a
    brief may name beyond the unit's scope (a receipt that reached it by message); ``records`` the
    unit's view of the store's records (``store.records.StoreRecords``; ``None`` with no store keys);
    ``report_class`` the result report's class when it is not the unit's kind (a job's answer);
    ``pipeline_target`` the toolkit (a ``ToolkitContract``) the unit's coding pipeline authors into,
    its definition's ``grant.author_tools`` (``None``: it holds none). ``memo`` holds what one run of the
    pipeline computes once for several jobs (the citation pass), cleared at each run.
    """

    report: Any
    cycle: Any = None
    lookup: Any = None
    budgets: Mapping[str, int] | None = None
    render: Any = None
    viewable: Callable[[str], bool] | None = None
    records: Any = None
    #: The class of the turn's result report when it is not the unit's report kind: ``answer`` in a
    #: turn answering a job (row RC2); ``None``, the unit's own.
    report_class: str | None = None
    pipeline_target: Any = None
    memo: dict = field(default_factory=dict, compare=False, repr=False)


def _pending(reports: Sequence[tuple[str, Any, Sequence[Job]]], stage: Stage, turn: Any):
    """The pipeline's walk, shared by :func:`run` and :func:`arun`: yields each ``(report id, report,
    job)`` to check and is sent back its problems' texts; rules 1 and 2 hold here."""
    memo = getattr(turn, "memo", None)
    if isinstance(memo, dict):
        memo.clear()
    problems: list[Problem] = []
    renders: list[tuple[str, Any, Job]] = []
    for report_id, report, jobs in reports:
        for job in jobs:
            if job.stage != stage:
                continue
            if job.name == "render":
                renders.append((report_id, report, job))
                continue
            found = [Problem(report_id, job.name, text) for text in (yield report_id, report, job)]
            problems += found
            if found and job.name == "parse":
                break
    if not problems:
        for report_id, report, job in renders:
            problems += [Problem(report_id, job.name, text) for text in (yield report_id, report, job)]
    return problems


def run(reports: Sequence[tuple[str, Any, Sequence[Job]]], stage: Stage, turn: Any) -> list[Problem]:
    """Run each report's jobs of ``stage`` in its class's order, reports in the order given (the
    result, then the briefs in filing order), under rules 1 and 2 above. ``reports``: ``(report id,
    report, its class's jobs)``. Returns every problem found, in that order. A job that does I/O (an
    ``async`` check) runs only under :func:`arun`; here it is passed over (a write's note)."""
    walk = _pending(reports, stage, turn)
    try:
        report_id, report, job = next(walk)
        while True:
            texts = [] if inspect.iscoroutinefunction(job.check) else job.check(turn, report)
            report_id, report, job = walk.send(texts)
    except StopIteration as done:
        return done.value


async def arun(reports: Sequence[tuple[str, Any, Sequence[Job]]], stage: Stage, turn: Any) -> list[Problem]:
    """:func:`run`, with every job run, an ``async`` one (I/O off the event loop) awaited."""
    walk = _pending(reports, stage, turn)
    try:
        report_id, report, job = next(walk)
        while True:
            texts = job.check(turn, report)
            if inspect.isawaitable(texts):
                texts = await texts
            report_id, report, job = walk.send(texts)
    except StopIteration as done:
        return done.value


#: The reports a refusal names by their id alone: the turn's result, a job's answer and a job's brief
#: (row RC2), and a task brief (``brief``, row 6a N); every other id is a brief of the turn.
NAMED: frozenset[str] = frozenset({RESULT, "answer", "job", "brief"})


def label(report_id: str) -> str:
    """How a refusal names a report: ``result``, ``answer``, ``job`` or ``brief``, else ``brief <id>``."""
    return report_id if report_id in NAMED else f"brief {report_id}"


def grouped(problems: Sequence[Problem | str]) -> list[str]:
    """The refusal's lines: each ``<report> · <job>:`` header once, in first appearance, its problems
    under it as ``  - <text>``. A plain string (a check outside any class) is listed first, unheaded."""
    plain = [f"  - {p}" for p in problems if isinstance(p, str)]
    groups: dict[tuple[str, str], list[str]] = {}
    for p in problems:
        if not isinstance(p, str):
            groups.setdefault((p.report, p.job), []).append(p.text)
    lines = list(plain)
    for (report_id, job), texts in groups.items():
        lines.append(f"{label(report_id)} · {job}:")
        lines += [f"  - {text}" for text in texts]
    return lines


__all__ = ["JOB_NAMES", "Job", "Problem", "RESULT", "Stage", "UnitTurn", "arun", "grouped", "label", "run"]
