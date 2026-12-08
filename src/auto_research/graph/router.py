"""The run's router (Phase 3 step 6a row S; plan ``tmp_step6a.md`` §2, user rulings 2026-11-30).

No unit routes by turns (user ruling 2): every edge but the human's is inside a unit's own turn (``spawn``,
``rebrief``, ``wait_for_reply``, ``ask``), so the router is small. It runs the root's turns, keyed
``route@<n>``:

```
 route.turn{n} ─► root's turn route@n ─(filed)─► publish v<n+1> ─► send to the human ─┬─ reply ─► route.turn{n+1}
                                                                                     └─ done / unattended / timeout ─► route.end
```

- **The root holding the human edge** (``SeatSpec.human``; its report kind the reviewer's) runs
  ``ReviewerAgent.route_turn``: every turn answers the request's receipt (main's ruling Q2); the first
  carries the brief the human wrote for the seat, a later one the human's reply, a nudge minting
  nothing, and every file the human sent so far (``input:`` receipts). Its ``turn_end`` renders the
  report (``ReviewerRender``, the version's folder). The router then publishes it (``report.publish_report``:
  ``rev:dN`` receipts, the JSONL; ``run.report {version, ...}``), sends it through the human channel
  (``run.human.sent``) and reads the reply: ``done`` (trimmed, any case, with no file), an unattended
  run (no handler) and a handler ``TimeoutError`` end the run (``run.human.done`` / ``.unattended`` /
  ``.timeout``); any other reply is recorded (``run.human.reply {version, answer, files, notes, source}``, its
  files minted by ``hitl.attachments.mint_reply_attachments``) and starts the root's next turn.
- **A root without the human edge** runs one turn from its brief (``Unit.run_brief``, keyed
  ``route@0``; its brief the seat's, else the request); its filed report is the run's result.

**The ledger is the run's checkpoint.** ``route.turn {n, key, reply, files}`` is written before each
root turn (``reply`` and ``files``: what it is handed); ``route.end {reason, turns}`` when the run ends.
A resume folds them with ``run.report`` and ``run.human.*`` (:func:`route_replay`): the root's turn the
run stopped in is re-issued under its key (its own record answers a turn that ended), a version already
published is not published again, a reply already recorded starts the next turn, an ended route ends.
A failure of the root's turn ends the run (its parent is the human).
"""

from __future__ import annotations

import os
import contextlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research.monitor.events import LEDGER_FORMAT
from auto_research.provenance.store import INPUT_SOURCE
from auto_research.sandbox.workspace import ledger_dir as _ledger_dir
from auto_research.sandbox.workspace import report_path as _report_dir  # the folder, made by nothing

#: The router's lines (team ``run``).
ROUTE_TURN = "route.turn"
ROUTE_END = "route.end"
ROUTE_EVENTS = (ROUTE_TURN, ROUTE_END)
#: The run lines a refusal reads.
RUN_START = "run.start"
RUN_FINISH = "run.finish"
#: Event prefixes only a started run writes (a ledger holding one and no ``run.start`` is refused).
RAN_PREFIXES = ("unit.turn.", "spawn.", "route.")
#: The whole reply that ends the run. Plain text: a chat connector reads ``/…`` as a command.
END_REPLY = "done"
#: The human-edge lines a resume folds (``hitl``'s, written here).
HUMAN_SENT, HUMAN_REPLY = "run.human.sent", "run.human.reply"
HUMAN_ENDS = ("run.human.done", "run.human.unattended", "run.human.timeout")
REPORT_EVENT = "run.report"


def route_key(n: int) -> str:
    """The root's ``n``-th turn's key (``Unit`` keyed turns)."""
    return f"route@{n}"


@dataclass
class RouteState:
    """Where the route stands, folded from the ledger (:func:`route_replay`) or built as it runs: the
    next turn ``n`` and what it is handed (``reply``; ``files``, every file the human sent so far); the
    versions published (``published``: version -> the ``run.report`` data) and the replies recorded
    (``replies``: version -> the ``run.human.reply`` data); ``ended`` the reason the route ended, if it
    did; ``started``: turn ``n``'s ``route.turn`` is written (a resume re-issues it, never writes it again)."""

    n: int = 0
    reply: str | None = None
    files: list[str] = field(default_factory=list)
    published: dict[int, dict[str, Any]] = field(default_factory=dict)
    replies: dict[int, dict[str, Any]] = field(default_factory=dict)
    ended: str | None = None
    started: bool = False
    #: The versions sent to the human (``run.human.sent``) and how the human ended the route, by version.
    sent: set[int] = field(default_factory=set)
    human_end: dict[int, str] = field(default_factory=dict)

    @property
    def resumed(self) -> bool:
        return self.started or bool(self.published) or self.ended is not None


def route_replay(rows: Iterable[Mapping[str, Any]]) -> RouteState:
    """The route as the ledger ``rows`` hold it (module docstring): the last ``route.turn`` names the turn
    the run is in; a reply recorded for its version (``n + 1``) moves it to the next turn."""
    state = RouteState()
    for row in rows:
        event, data = row.get("event"), row.get("data") or {}
        if event == ROUTE_TURN:
            state.n, state.started = int(data.get("n") or 0), True
            state.reply = data.get("reply")
            state.files = list(data.get("files") or [])
        elif event == ROUTE_END:
            state.ended = str(data.get("reason") or "ended")
        elif event == REPORT_EVENT and data.get("version") is not None:
            state.published[int(data["version"])] = dict(data)
        elif event == HUMAN_SENT and data.get("version") is not None:
            state.sent.add(int(data["version"]))
        elif event == HUMAN_REPLY and data.get("version") is not None:
            state.replies[int(data["version"])] = dict(data)
        elif event in HUMAN_ENDS and data.get("version") is not None:
            state.human_end[int(data["version"])] = str(event).rsplit(".", 1)[1]
    version = state.n + 1
    if state.started and version in state.replies and state.ended is None:
        reply = state.replies[version]
        state.n, state.started = state.n + 1, False
        state.reply = _nudge(reply.get("answer") or "", reply.get("notes") or [])
        state.files = [*state.files, *(reply.get("files") or [])]
    return state


def _nudge(answer: str, notes: Sequence[str]) -> str:
    """The human's reply as the root reads it: its text, and the channel's notes on it."""
    return answer + ("\n\n[channel notes] " + " ".join(notes) if notes else "")


@dataclass
class RouteResult:
    """What the route ended with: the root's last filed report, the reports it filed, the published
    artifacts of the last version (``artifacts``, ``research_report``, ``report_jsonl``, the files), the
    human's rounds and the reason the route ended."""

    verdict: Any = None
    verdicts: list[Any] = field(default_factory=list)
    artifacts: dict[str, Any] = field(default_factory=dict)
    research_report: Any = None
    report_jsonl: Path | None = None
    report_latex: Path | None = None
    report_pdf: Path | None = None
    report_html: Path | None = None
    human_rounds: int = 0
    reason: str | None = None

    def state(self) -> dict[str, Any]:
        """The result as the run's ``final_state`` (``ResearchRun``)."""
        return {"verdict": self.verdict, "verdicts": list(self.verdicts), "report_artifacts": dict(self.artifacts),
                "research_report": self.research_report, "report_jsonl": self.report_jsonl,
                "report_latex": self.report_latex, "report_pdf": self.report_pdf, "report_html": self.report_html,
                "human_rounds": self.human_rounds, "route_end": self.reason}


class Router:
    """The run's router (module docstring) over its ``root`` (the root seat's unit), on ``request``.

    ``human``: the root holds the human edge; ``brief``: the brief the human wrote for the root
    (``SeatSpec.brief``); ``human_handler``: the human channel (``None``: nobody attends; the first
    report is published and ends the run); ``receipts``: the run's store; ``formats``: the run's report
    formats."""

    def __init__(self, *, root: Any, request: Any, human: bool, brief: str | None, human_handler: Any,
                 monitor: Any, receipts: Any, run_id: str, formats: Sequence[str]) -> None:
        self.root, self.request, self.human, self.brief = root, request, human, brief
        self.human_handler, self.monitor, self.receipts = human_handler, monitor, receipts
        self.run_id, self.formats = run_id, list(formats)
        #: The last root turn's ``ReviewerRender`` (:meth:`turn`).
        self.render: Any = None

    async def run(self, state: RouteState | None = None) -> RouteResult:
        """Run the route from ``state`` (a resume's :func:`route_replay`; ``None``: from the start) until
        it ends; a root turn's failure raises (the run's error)."""
        state = state or RouteState()
        result = RouteResult()
        async with _span("research", run_id=self.run_id):
            if not self.human:
                await self._turn_line(state)
                report = await self.root.run_brief(self._root_brief(), sender="human", key=route_key(0))
                result.verdict, result.verdicts = report, [report]
                return await self._end(result, state.ended or "filed", 1, record=state.ended is None)
            while True:
                version = state.n + 1
                report = await self.turn(state)
                result.verdict = report
                result.verdicts.append(report)
                if state.ended is not None:  # a resumed route that had ended: its last report, from the record
                    return await self._end(result, state.ended, version, record=False, sent=len(state.sent))
                await self._publish(report, self.render, version, state, result)
                ending = await self._human(report, version, state, result)
                if ending is not None:
                    return await self._end(result, ending, version, sent=len(state.sent))
                reply = state.replies[version]
                state.n, state.started = state.n + 1, False
                state.reply = _nudge(reply.get("answer") or "", reply.get("notes") or [])
                state.files = [*state.files, *(reply.get("files") or [])]

    async def turn(self, state: RouteState) -> Any:
        """One turn of the root holding the human edge, ``route@<state.n>`` (module docstring): its line
        written unless a resume re-issues it, its render for report ``state.n + 1`` (``self.render``),
        the turn run, and a renderer's defect recorded; returns the filed report (a turn that files none
        raises)."""
        await self._turn_line(state)
        self.render = self._render(state.n + 1)
        report = await self.root.route_turn(
            self.request, reply=state.reply, files=tuple(state.files),
            brief=self.brief if state.n == 0 else None, render=self.render,
            human_attended=self.human_handler is not None, key=route_key(state.n))
        await self._renderer_errors(self.render)
        return report

    def _root_brief(self) -> str:
        """A root without the human edge: its brief, else the request's text."""
        if self.brief:
            return self.brief
        context = getattr(self.request, "context", None)
        return self.request.question + (f"\n\n{context}" if context else "")

    async def _turn_line(self, state: RouteState) -> None:
        if state.started:
            return  # a resume re-issues the turn the run stopped in; its line is written
        await self._record(ROUTE_TURN, level=3, summary=f"The root's turn {state.n} starts",
                           data={"n": state.n, "key": route_key(state.n), "reply": state.reply,
                                 "files": list(state.files)})
        state.started = True

    async def _end(self, result: RouteResult, reason: str, version: int, *, record: bool = True,
                   sent: int = 0) -> RouteResult:
        # The human's rounds: the reports sent to the human (review S1 9; none for an unattended run or
        # a root without the human edge).
        result.reason, result.human_rounds = reason, sent
        if record:
            await self._record(ROUTE_END, level=2, summary=f"The route ended ({reason})",
                               data={"reason": reason, "turns": version})
        return result

    def _render(self, version: int) -> Any:
        """The ``ReviewerRender`` of report ``version`` (its folder ``report/v<version>/``)."""
        from auto_research.agents.reviewer_tools import ReviewerRender

        from functools import partial

        from auto_research.graph.runtime import bound_stores
        from auto_research.store.retire import retirements

        # The run's retirements, read at each render from the catalog (module retire, row RT5).
        read = partial(retirements, self.run_id) if bound_stores() else None
        return ReviewerRender(report_dir=version_dir(self.run_id, version), run_id=self.run_id,
                              formats=tuple(self.formats), ledger=getattr(self.monitor, "jsonl_path", None),
                              retirements=read)

    async def _renderer_errors(self, render: Any) -> None:
        """A report accepted with a format's file missing: the renderer's defect, recorded loudly (it
        never holds the root in a loop it cannot leave)."""
        if "tex" in self.formats:
            tex = render.render.tex_path if render.render is not None else None
            pdf = render.compile.pdf_path if render.compile is not None else None
            errors = list(render.compile.errors) if render.compile is not None else []
            if errors or pdf is None:
                await self._record("reviewer.compose_report.renderer_error", level=1, actor=_actor(self.root),
                                   summary="The report was accepted but no PDF was produced — a renderer defect",
                                   data={"errors": errors, "tex": str(tex) if tex else None})
        if "html" in self.formats and (render.html is None or render.html.html_path is None):
            await self._record("reviewer.compose_report.renderer_error", level=1, actor=_actor(self.root),
                               summary="The report was accepted but no HTML page was produced — a renderer defect",
                               data={"errors": render.html_errors, "format": "html"})

    async def _publish(self, report: Any, render: Any, version: int, state: RouteState, result: RouteResult) -> None:
        """Publish report ``version`` (``rev:dN`` receipts for its files, the JSONL when configured), once:
        a version the ledger shows published is read back from its ``run.report`` line."""
        tex = render.render.tex_path if "tex" in self.formats and render.render is not None else None
        pdf = render.compile.pdf_path if "tex" in self.formats and render.compile is not None else None
        html = render.html.html_path if "html" in self.formats and render.html is not None else None
        result.report_latex, result.report_pdf, result.report_html = tex, pdf, html
        recorded = state.published.get(version)
        if recorded is not None:
            result.artifacts = dict(recorded.get("artifacts") or {})
            result.report_jsonl = Path(recorded["jsonl"]) if recorded.get("jsonl") else None
            if result.report_jsonl is not None and result.report_jsonl.is_file():  # as the first life returned it
                from auto_research.schemas import ResearchReport

                result.research_report = ResearchReport.model_validate_json(
                    result.report_jsonl.read_text(encoding="utf-8"))
            return
        if not self.formats:
            return  # no report files: the human still receives the report's text
        if self.receipts is None:
            await self._record("reviewer.compose_report.no_store", level=1, actor=_actor(self.root),
                               summary="No receipt store in this run, so the report was not published")
            return
        from auto_research.report import publish_report

        published = publish_report(report, store=self.receipts, run_id=self.run_id,
                                   request_question=self.request.question, report_dir=version_dir(self.run_id, version),
                                   formats=self.formats, tex_path=tex, pdf_path=pdf, html_path=html,
                                   own_source=getattr(self.root, "source", "rev"), retired=render.retired)
        result.artifacts = dict(published.artifacts)
        if published.research_report is not None:
            result.research_report, result.report_jsonl = published.research_report, published.jsonl_path
        data = {"version": version, "artifacts": published.artifacts,
                "jsonl": str(published.jsonl_path) if published.jsonl_path else None,
                "tex": str(tex) if tex else None, "pdf": str(pdf) if pdf else None,
                "html": str(html) if html else None}
        await self._record(REPORT_EVENT, level=1, summary="Research report artifacts published", data=data)
        state.published[version] = data

    async def _human(self, report: Any, version: int, state: RouteState, result: RouteResult) -> str | None:
        """Send report ``version`` to the human and read the reply (module docstring): the reason the run
        ends, or ``None`` with the reply recorded in ``state.replies``. A resumed version whose reply or
        end is recorded is not sent again; one sent without either is sent again (the human answers it)."""
        if version in state.human_end:
            return state.human_end[version]
        if self.human_handler is None:
            await self._record("run.human.unattended", level=2, data={"version": version},
                               summary="No human attends this run: the report is published and the run ends")
            return "unattended"
        from auto_research.hitl import resolve_human
        from auto_research.schemas.hitl import HumanQuery

        artifacts = result.artifacts
        pdf = artifacts.get("pdf") or artifacts.get("html")
        extra: dict[str, Any] = {}
        if pdf is not None and self.receipts is not None:
            from auto_research.hitl.attachments import resolve_attachments
            from auto_research.provenance import ScopedLookup

            attachments, problems = resolve_attachments(
                ScopedLookup(self.receipts, own_source=getattr(self.root, "source", "rev"), admitted=[pdf]), [pdf])
            if problems:
                # The runtime minted this file itself; a handle it cannot resolve is a defect.
                raise RuntimeError(f"the published report cannot be attached: {problems}")
            extra["attachments"] = attachments
        reply_dir = _ledger_dir(self.run_id) / "human_replies" / f"v{version}"
        reply_dir.mkdir(parents=True, exist_ok=True)
        query = HumanQuery(kind="report", message=report_message(report, attached=bool(extra),
                                                                 retired=getattr(self.render, "retired", ())),
                           asked_by=_actor(self.root), model=_model_label(self.root),
                           # Outside every role's reach, beside the ledger: a file the human sends is read
                           # through its receipt, never re-read from disk and re-minted as the root's own.
                           reply_dir=reply_dir, **extra)
        await self._record(HUMAN_SENT, level=1, actor=_actor(self.root), summary=f"Report {version} sent to the human",
                           data={"version": version, "query": query, "attachment": pdf})
        state.sent.add(version)
        try:
            response = await resolve_human(self.human_handler, query)
        except TimeoutError:
            await self._record("run.human.timeout", level=1, data={"version": version},
                               summary="The human did not reply; the published report stands and the run ends")
            return "timeout"
        if response.answer.strip().lower() == END_REPLY and not response.attachments:
            await self._record("run.human.done", level=1, summary="The human ended the run", data={"version": version})
            return "done"
        files: list[str] = []
        if response.attachments:
            if self.receipts is None:
                raise RuntimeError("the human's files need the run's receipt store to be minted")
            from auto_research.hitl.attachments import mint_reply_attachments

            files = [r.handle for r in mint_reply_attachments(self.receipts, source=INPUT_SOURCE,
                                                               response=response, parent=None)]
        data = {"version": version, "answer": response.answer, "files": files, "notes": list(response.notes),
                "source": response.source}
        await self._record(HUMAN_REPLY, level=1, actor="human", data=data,
                           summary=f"The human replied; {_actor(self.root)} takes it up")
        state.replies[version] = data
        return None

    async def _record(self, event: str, *, level: int, summary: str, actor: str | None = None,
                      data: Mapping[str, Any] | None = None) -> None:
        if self.monitor is not None:
            await self.monitor.record("run", event, level=level, summary=summary, actor=actor, data=data)


def version_path(run_id: str, version: int) -> Path:
    """The folder of the ``version``-th report to the human, created by nothing here (a reader's path)."""
    return _report_dir(run_id) / f"v{version}"


def version_dir(run_id: str, version: int) -> Path:
    """The folder of the ``version``-th report to the human (:func:`version_path`), with its figures folder."""
    d = version_path(run_id, version)
    (d / "figures").mkdir(parents=True, exist_ok=True)
    return d


def report_message(report: Any, *, attached: bool, retired: Sequence[Any] = ()) -> str:
    """The message the human receives with the report: its title, abstract, the store products a unit of the
    run retired (``retired``, module retire) and how to answer."""
    where = "The report is attached." if attached else "The report's text follows."
    body = [f"**{report.title}**", "", report.abstract, "", where]
    if retired:
        from auto_research.store.retire import size_text

        body += ["", f"Products retired in this run ({len(retired)}):"]
        body += [f"- {r.instance}: {r.bucket}/{r.kind}/{r.subject} ({size_text(r.size)}): {r.reason}" for r in retired]
    if not attached:
        for section in report.sections:
            body += ["", f"**{section.heading}**", "", section.body]
    body += ["", f"Reply to discuss it with the reviewer, or reply `{END_REPLY}` to end the run."]
    return "\n".join(body)


def _actor(unit: Any) -> str:
    return getattr(unit, "agent_key", None) or getattr(unit, "role", None) or "root"


def _model_label(unit: Any) -> str:
    """The model behind a unit, for the human's message header (blank when unknown)."""
    config = getattr(getattr(unit, "model", None), "config", None)
    label = getattr(config, "model", None)
    return label if isinstance(label, str) else ""


def _span(name: str, **metadata: Any) -> Any:
    """A LangSmith chain span when tracing is on (``LANGCHAIN_TRACING_V2=true``), else nothing: the
    run's model calls group under it."""
    if os.getenv("LANGCHAIN_TRACING_V2", "").lower() != "true":
        return contextlib.nullcontext()
    from langsmith import trace

    return trace(name, run_type="chain", metadata=metadata)


# -- a resume's refusals --------------------------------------------------------------------------

#: What each ledger format changed, as a refusal names it.
FORMAT_CHANGES = {
    2: "since 2026-11-23 a unit's briefs are reports of their own, never fields of its report",
    3: ("since 2026-11-24 each report class's validation jobs are recorded at the run's launch, and a "
        "run's seat files name no validators"),
    4: "since 2026-11-30 an author_chain call files its chain as one list of links",
    5: ("since 2026-11-30 a spawned unit is the name its parent gave it, its briefs are keyed brief/<n>, "
        "and each report is stamped with the brief it answers"),
    6: ("since 2026-12-01 a run's team is a topology of seats run by the router (route.turn lines), with one "
        "analyst definition and report"),
    7: ("since 2026-12-04 a unit may run several toolkits, and each turn's start records the commit each "
        "toolkit's REPL reads"),
}


def resume_refusal(rows: Iterable[Mapping[str, Any]], run_id: str) -> str | None:
    """Why a run's ledger ``rows`` cannot resume, or ``None``: its first ``run.start`` carries no
    ``ledger_format`` or another one than this runtime's (``monitor.events.LEDGER_FORMAT``), or the run
    finished (``run.finish``), or it holds what only a started run writes (a route, unit turn or spawn
    line) and no ``run.start``. A ledger with no ``run.start`` and nothing else a run writes (its launch
    was refused) is not refused: the run starts afresh."""
    first: Mapping[str, Any] | None = None
    ran = False
    for row in rows:
        event = str(row.get("event") or "")
        if event == RUN_FINISH:
            return f"run {run_id} finished; there is nothing to resume"
        if event == RUN_START and first is None:
            first = row.get("data") or {}
        ran = ran or event.startswith(RAN_PREFIXES)
    if first is None and ran:
        return (f"run {run_id}'s ledger holds what a started run writes but no run.start: it cannot be read "
                "back; start it again as a new run")
    if first is not None and not first.get("ledger_format"):
        return (f"run {run_id} was recorded before the ledger became the run's checkpoint (2026-11-23) "
                "and cannot resume; start it again as a new run")
    if first is not None and first.get("ledger_format") != LEDGER_FORMAT:
        return (f"run {run_id} was recorded in ledger format {first.get('ledger_format')}, this runtime "
                f"reads format {LEDGER_FORMAT} ({FORMAT_CHANGES.get(LEDGER_FORMAT, 'its records changed')}), "
                "so it cannot resume; start it again as a new run")
    return None


def recorded_launch(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """What the run's first ``run.start`` recorded (its request, topology and report formats), or
    ``None`` (nothing ran)."""
    for row in rows:
        if row.get("event") == RUN_START:
            return dict(row.get("data") or {})
    return None


def topology_sha256(topology: Any) -> str:
    """The canonical hash of a topology (its serialized mapping, keys sorted), as a resume compares it."""
    import hashlib
    import json

    data = topology.model_dump(mode="json") if hasattr(topology, "model_dump") else topology
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def topology_difference(recorded: Mapping[str, Any], given: Any) -> str | None:
    """How ``given`` (a ``Topology`` as the launch reads it) differs from the ``recorded`` one (its
    ``run.start`` mapping), or ``None`` when their canonical hashes agree (main's ruling S1-6): the seats
    one holds and the other lacks, each seat's differing fields (its edits by field), the caps, the name."""
    data = given.model_dump(mode="json")
    if topology_sha256(recorded) == topology_sha256(data):
        return None
    said: list[str] = []
    if recorded.get("schema_version") != data.get("schema_version"):
        said.append(f"schema_version {recorded.get('schema_version')!r} (given {data.get('schema_version')!r})")
    if recorded.get("name") != data.get("name"):
        said.append(f"name {recorded.get('name')!r} (given {data.get('name')!r})")
    then = {seat.get("name"): seat for seat in recorded.get("seats") or ()}
    now = {seat.get("name"): seat for seat in data.get("seats") or ()}
    if lacking := [name for name in then if name not in now]:
        said.append(f"seat(s) {', '.join(lacking)} (the given topology lacks them)")
    if added := [name for name in now if name not in then]:
        said.append(f"no seat {', '.join(added)} (the given topology adds them)")
    for name in (n for n in then if n in now):
        fields = sorted({*then[name], *now[name]} - {"edits"})
        changed = [f for f in fields if then[name].get(f) != now[name].get(f)]
        edits_then, edits_now = then[name].get("edits") or {}, now[name].get("edits") or {}
        changed += [f"edits.{f}" for f in sorted({*edits_then, *edits_now}) if edits_then.get(f) != edits_now.get(f)]
        if changed:
            said.append(f"seat {name} with other {', '.join(changed)}")
    if recorded.get("caps") != data.get("caps"):
        said.append(f"caps {recorded.get('caps')} (given {data.get('caps')})")
    return "; ".join(said) or "another serialized form"


def launch_mismatch(launched: Mapping[str, Any] | None, *, request: Any = None, topology: Any = None,
                    report_formats: list[str] | None = None) -> str | None:
    """Why a resume's given values cannot run (each that differs from what the run's launch recorded,
    ``launched``), or ``None``. A value not given (``None``) is the recorded one; a ``topology`` (a
    ``Topology`` as the launch reads it, ``graph.runtime.launch_topology``) identical to the recorded one
    by canonical hash proceeds, another is refused naming the difference (main's ruling S1-6)."""
    if launched is None:
        return None
    from auto_research.schemas import ResearchRequest

    said: list[str] = []
    if request is not None and "request" in launched:
        recorded = ResearchRequest.model_validate(launched["request"])
        if ResearchRequest.model_validate(request) != recorded:
            said.append(f"its request ({recorded.question!r}; this resume gives {request.question!r})")
    if topology is not None and "topology" in launched:
        difference = topology_difference(launched["topology"], topology)
        if difference is not None:
            said.append(f"another topology than this resume gives: the recorded one has {difference}")
    if report_formats is not None and "report_formats" in launched and launched["report_formats"] != report_formats:
        said.append(f"report formats {launched['report_formats']} (this resume gives {report_formats})")
    if not said:
        return None
    return "the run was launched on " + "; ".join(said) + ": a resume runs on what its launch recorded"


__all__ = [
    "END_REPLY", "FORMAT_CHANGES", "RAN_PREFIXES", "ROUTE_END", "ROUTE_EVENTS", "ROUTE_TURN", "RouteResult",
    "RouteState", "Router", "launch_mismatch", "recorded_launch", "report_message", "resume_refusal",
    "route_key", "route_replay", "topology_difference", "topology_sha256", "version_dir", "version_path",
]
