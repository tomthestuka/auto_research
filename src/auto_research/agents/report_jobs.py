"""Each report class's validation jobs (row RC0, ``guard.jobs``): the jobs by name and the classes'
ordered job lists, read from ``orchestration.yaml`` (``report_jobs:``; user ruling 3, 2026-11-23: each
report class's jobs are configuration, frozen at runtime; a unit definition names none).

A class is a result report kind (``units.definitions.REPORTS``: ``reviewer_report``,
``literature_report``, ``worker_report``, ``lead_report``), a brief kind (``tool_request``,
``what_to_probe``, ``follow_up``, and ``tool_brief`` for a chain link ``spec<n>``), the co-lead's
``verdict``, the overseer's ``overseer_verdict`` on a hand-out, a job (``job``) and its ``answer``, or a
task brief (``brief``: what ``spawn`` and ``rebrief`` hand a child, row 6a N). Every class is configured; a class lists only jobs of this registry, in pipeline order
(``guard.jobs.JOB_NAMES``). The write tools parse a document before any job runs (``parse`` at a
write is the editor's own: blocks, lines, the report's model); the jobs here run on what parsed.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from auto_research.guard.jobs import JOB_NAMES, RESULT, Job, Problem, UnitTurn, arun, run

#: The ``orchestration.yaml`` key holding each class's job list.
CONFIG_KEY = "report_jobs"
#: The class of a chain link's tool brief (``spec<n>``).
TOOL_BRIEF_CLASS = "tool_brief"
#: A job's brief and its answer (row RC2): the document ``ask`` carries, judged once at the ask, and
#: the report the asked unit files in a turn of its own. Each is listed under its own name in a refusal.
JOB_CLASS = "job"
ANSWER_CLASS = "answer"
#: A task brief (row 6a N): the whole task ``spawn`` or ``rebrief`` hands a child, judged once at the call.
TASK_BRIEF_CLASS = "brief"
#: The overseer's verdict on a spawn (``units.overseer``).
OVERSEER_CLASS = "overseer_verdict"
#: Every report class the runtime files, each configured.
REPORT_CLASSES: tuple[str, ...] = (
    "reviewer_report", "literature_report", "worker_report", "lead_report",
    "tool_request", "what_to_probe", "follow_up", TOOL_BRIEF_CLASS, "verdict", JOB_CLASS, ANSWER_CLASS,
    OVERSEER_CLASS, TASK_BRIEF_CLASS,
)


def _jobs() -> dict[str, Job]:
    """The jobs by name, each bound to the check it runs (read where the check lives)."""
    from auto_research.agents import librarian_tools, react, reviewer_tools, roles
    from auto_research.units import overseer

    return {
        "overseer_written": Job("parse", "turn_end", overseer.overseer_written),
        "overseer_rules": Job("route", "turn_end", overseer.overseer_rules),
        "report_written": Job("parse", "turn_end", react.report_written),
        "verdict_written": Job("parse", "turn_end", roles.verdict_written),
        "figures_in_catalog": Job("resolve", "write", react.figures_in_catalog),
        "figure_files": Job("resolve", "turn_end", react.figure_files),
        "citations_resolve": Job("resolve", "turn_end", react.citations_resolve),
        "librarian_support": Job("resolve", "turn_end", librarian_tools.librarian_support),
        "brief_handles": Job("resolve", "turn_end", react.brief_handles),
        "brief_records": Job("resolve", "turn_end", react.brief_records),
        "depends_on_links": Job("resolve", "write", react.depends_on_links),
        "depends_on_tools": Job("resolve", "turn_end", react.depends_on_tools),
        "citations_evidence": Job("evidence", "turn_end", react.citations_evidence),
        "citations_lineage": Job("evidence", "turn_end", react.citations_lineage),
        "bound_name": Job("route", "write", react.bound_name),
        "worker_rules": Job("route", "turn_end", react.worker_rules),
        "answer_rules": Job("route", "turn_end", react.answer_rules),
        "lead_rules": Job("route", "turn_end", react.lead_rules),
        "reviewer_rules": Job("route", "turn_end", reviewer_tools.reviewer_rules),
        "librarian_rules": Job("route", "turn_end", librarian_tools.librarian_rules),
        "verdict_rules": Job("route", "turn_end", roles.verdict_rules),
        "reviewer_render": Job("render", "turn_end", reviewer_tools.reviewer_render),
    }


#: The result report kinds, the brief kinds and the verdict.
RESULT_CLASSES: tuple[str, ...] = ("reviewer_report", "literature_report", "worker_report", "lead_report")
BRIEF_CLASSES: tuple[str, ...] = ("tool_request", "what_to_probe", "follow_up", TOOL_BRIEF_CLASS)
#: Each result kind's own role job.
ROLE_JOBS: Mapping[str, str] = {"reviewer_report": "reviewer_rules", "literature_report": "librarian_rules",
                                "worker_report": "worker_rules", "lead_report": "lead_rules"}
#: The classes each job was written for: a job on another class is refused at launch (a check run on
#: a report it cannot read would fault mid-turn). A write-stage job fits only classes whose editor runs
#: write jobs (the shared editor's: the worker's and the lead's result, the briefs).
FITS: Mapping[str, frozenset[str]] = {
    # Every class but the verdict (its own parse job): a report is written, and holds no ⟦ ⟧ (row 5).
    "report_written": frozenset({*RESULT_CLASSES, ANSWER_CLASS, *BRIEF_CLASSES, JOB_CLASS, TASK_BRIEF_CLASS}),
    "figure_files": frozenset(RESULT_CLASSES),
    "citations_resolve": frozenset({*RESULT_CLASSES, ANSWER_CLASS}),
    "citations_evidence": frozenset({*RESULT_CLASSES, ANSWER_CLASS}), "answer_rules": frozenset({ANSWER_CLASS}),
    "citations_lineage": frozenset({*RESULT_CLASSES, ANSWER_CLASS}),
    "figures_in_catalog": frozenset({"worker_report", "lead_report"}),
    **{job: frozenset({kind}) for kind, job in ROLE_JOBS.items()},
    "librarian_support": frozenset({"literature_report"}), "reviewer_render": frozenset({"reviewer_report"}),
    "brief_handles": frozenset({*BRIEF_CLASSES, JOB_CLASS, TASK_BRIEF_CLASS}),
    "brief_records": frozenset({"tool_request", TOOL_BRIEF_CLASS, JOB_CLASS}),
    "depends_on_links": frozenset({TOOL_BRIEF_CLASS}), "depends_on_tools": frozenset({TOOL_BRIEF_CLASS}),
    "bound_name": frozenset({TOOL_BRIEF_CLASS}),
    "verdict_written": frozenset({"verdict"}), "verdict_rules": frozenset({"verdict"}),
    "overseer_written": frozenset({OVERSEER_CLASS}), "overseer_rules": frozenset({OVERSEER_CLASS}),
}


def required_jobs(class_name: str) -> frozenset[str]:
    """The jobs a class always holds (CLAUDE.md §9.3: the invariants no configuration turns off): a
    result report is written, its citations resolve and ground its numbers, every evidence citation's
    chain reaches the store (the lineage job, value boxes row 6), and its role's rules hold;
    a brief is written and names receipts of the run; the verdict is written and holds its rules. A job's answer is a
    result report whose rules are ``answer_rules``; a job's brief is a brief (row RC2)."""
    if class_name in RESULT_CLASSES:
        return frozenset({"report_written", "citations_resolve", "citations_evidence", "citations_lineage",
                          ROLE_JOBS[class_name]})
    if class_name == ANSWER_CLASS:
        return frozenset({"report_written", "citations_resolve", "citations_evidence", "citations_lineage",
                          "answer_rules"})
    if class_name in BRIEF_CLASSES or class_name in (JOB_CLASS, TASK_BRIEF_CLASS):
        return frozenset({"report_written", "brief_handles"})
    if class_name == OVERSEER_CLASS:
        return frozenset({"overseer_written", "overseer_rules"})
    return frozenset({"verdict_written", "verdict_rules"})


class ReportJobsError(ValueError):
    """``report_jobs`` in ``orchestration.yaml`` that does not resolve; the message names each fault."""


def resolve_classes(config: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """Every class's job names from an ``orchestration.yaml`` mapping, or :class:`ReportJobsError`
    naming each class missing or unknown, each unknown job, a job on a class it was not written for, a
    class without its required jobs (:func:`required_jobs`), and each list out of pipeline order."""
    raw = config.get(CONFIG_KEY)
    if not isinstance(raw, Mapping):
        raise ReportJobsError(f"{CONFIG_KEY}: declare each report class's jobs ({', '.join(REPORT_CLASSES)}) "
                              "as a mapping of class to a list of job names")
    jobs = _jobs()
    problems: list[str] = []
    classes: dict[str, tuple[str, ...]] = {}
    problems += [f"{CONFIG_KEY}.{name}: no such report class (classes: {', '.join(REPORT_CLASSES)})"
                 for name in raw if name not in REPORT_CLASSES]
    for name in REPORT_CLASSES:
        listed = raw.get(name)
        if not isinstance(listed, (list, tuple)) or not all(isinstance(j, str) for j in listed):
            problems.append(f"{CONFIG_KEY}.{name}: list the class's job names")
            continue
        unknown = [j for j in listed if j not in jobs]
        problems += [f"{CONFIG_KEY}.{name}: unknown job {j!r} (jobs: {', '.join(jobs)})" for j in unknown]
        if unknown:
            continue
        problems += [f"{CONFIG_KEY}.{name}: job {j!r} is written for {', '.join(sorted(FITS[j]))}, not {name}"
                     for j in listed if name not in FITS[j]]
        missing = sorted(required_jobs(name) - set(listed))
        if missing:
            problems.append(f"{CONFIG_KEY}.{name}: the class always holds {', '.join(missing)}")
        order = [JOB_NAMES.index(jobs[j].name) for j in listed]
        if order != sorted(order) or len(set(listed)) != len(listed):
            problems.append(f"{CONFIG_KEY}.{name}: list each job once, in pipeline order ({', '.join(JOB_NAMES)})")
        classes[name] = tuple(listed)
    if problems:
        raise ReportJobsError("; ".join(problems))
    return classes


#: The classes bound for the runs of this process (:func:`bind`), as job names, and those runs: a run
#: binds its launch's lists (a resume: the ones its launch recorded) and holds them until it ends, so
#: an edit of the file mid-run changes nothing. Outside a run the configured file is read at each use.
#: The checks are looked up at each use, so the function a job names is the one bound where it lives.
_BOUND: dict[str, tuple[str, ...]] | None = None
_BOUND_RUNS: set[str] = set()


def bind(classes: Any, run_id: str) -> dict[str, tuple[str, ...]]:
    """Bind ``classes`` (a ``report_jobs`` mapping) for run ``run_id`` until :func:`release`, after
    :func:`resolve_classes`; refused (``RuntimeError``) when another run of this process holds other
    lists. Returns the bound classes."""
    global _BOUND
    resolved = resolve_classes({CONFIG_KEY: classes})
    if _BOUND_RUNS - {run_id} and resolved != _BOUND:
        raise RuntimeError(f"run {run_id}: the configuration's report_jobs differ from those run(s) "
                           f"{sorted(_BOUND_RUNS - {run_id})} in this process run on; start it when they finish, "
                           "or in a process of its own")
    _BOUND = resolved
    _BOUND_RUNS.add(run_id)
    return resolved


def release(run_id: str) -> None:
    """Run ``run_id`` no longer holds the bound classes; the last one to let go unbinds them."""
    global _BOUND
    _BOUND_RUNS.discard(run_id)
    if not _BOUND_RUNS:
        _BOUND = None


def bound_classes() -> dict[str, list[str]] | None:
    """The bound classes as the ledger records them (``run.start``), or ``None`` outside a run."""
    return None if _BOUND is None else {name: list(jobs) for name, jobs in _BOUND.items()}


def _configured() -> dict[str, tuple[str, ...]]:
    from auto_research.config_paths import load_orchestration_config, orchestration_yaml

    if _BOUND is not None:
        return _BOUND
    try:
        return resolve_classes(load_orchestration_config())
    except ReportJobsError as exc:
        raise ReportJobsError(f"{Path(orchestration_yaml())}: {exc}") from None


def class_jobs(name: str) -> tuple[Job, ...]:
    """The jobs of report class ``name``, in order, as the run's bound lists (else the configuration)
    name them."""
    jobs = _jobs()
    return tuple(jobs[job] for job in _configured()[name])


def check_report_jobs() -> None:
    """Launch preflight (no LLM): every report class's jobs resolve (:class:`ReportJobsError`): the
    run's bound lists, else the configured file's."""
    _configured()


def brief_class(brief_id: str) -> str:
    """The class of brief ``brief_id``: a chain link's (``spec<n>``) is :data:`TOOL_BRIEF_CLASS`."""
    from auto_research.agents.react import BRIEF_TYPES

    return brief_id if brief_id in BRIEF_TYPES else TOOL_BRIEF_CLASS


def turn_reports(result_class: str | None, turn: Any) -> list[tuple[str, Any, tuple[Job, ...]]]:
    """Every report ``turn_end`` judges, with its class's jobs: the result report (``None`` when not
    written; left out with no ``result_class``), then each open brief in filing order (a locked brief
    was judged at its lock; a stranded one is handed to no one)."""
    holder = getattr(turn, "report", None)
    if holder is None:
        return []
    reports = ([] if result_class is None else
               [(report_label(result_class), getattr(holder, "written_report", None), class_jobs(result_class))])
    for brief in (getattr(holder, "briefs", None) or {}).values():
        if brief.locked_by is None and not brief.stranded:
            reports.append((brief.id, brief, class_jobs(brief_class(brief.id))))
    return reports


async def turn_problems(result_class: str | None, turn: Any) -> list[Problem]:
    """What ``turn_end`` refuses for a turn whose result report is of ``result_class`` (``None``: its
    briefs alone): every report's turn-end jobs (``guard.jobs.arun``: a job doing I/O, a brief's store
    records or the committed tools a link depends on, runs off the event loop)."""
    return await arun(turn_reports(result_class, turn), "turn_end", turn)


def report_label(class_name: str | None) -> str:
    """The name a result report's problems are listed under: ``answer`` for a job's answer, else
    ``result`` (``guard.jobs.label``)."""
    return ANSWER_CLASS if class_name == ANSWER_CLASS else RESULT


def write_problems(class_name: str, report_id: str, report: Any, holder: Any) -> list[Problem]:
    """What refuses a write to ``report_id`` (of ``class_name``) once its document parsed: its class's
    write-stage jobs over ``report``, the parsed draft."""
    return run([(report_id, report, class_jobs(class_name))], "write", UnitTurn(report=holder))


def preview_problems(class_name: str, report_id: str, report: Any, holder: Any) -> list[Problem]:
    """What ``turn_end`` will refuse in ``report`` once written: its class's ``parse``, ``resolve`` and
    ``evidence`` jobs at the turn's end, shown as a note after an accepted write."""
    jobs = tuple(job for job in class_jobs(class_name) if job.name in ("parse", "resolve", "evidence"))
    return run([(report_id, report, jobs)], "turn_end", UnitTurn(report=holder))


def texts(problems: list[Problem]) -> list[str]:
    """The problems' texts, in order (a check read on its own)."""
    return [problem.text for problem in problems]


__all__ = [
    "ANSWER_CLASS", "BRIEF_CLASSES", "FITS", "JOB_CLASS", "OVERSEER_CLASS", "report_label", "RESULT_CLASSES", "ROLE_JOBS", "bind", "bound_classes", "release", "required_jobs",
    "CONFIG_KEY", "REPORT_CLASSES", "ReportJobsError", "TASK_BRIEF_CLASS", "TOOL_BRIEF_CLASS", "brief_class",
    "check_report_jobs", "class_jobs", "preview_problems", "resolve_classes", "texts", "turn_problems",
    "turn_reports", "write_problems",
]
