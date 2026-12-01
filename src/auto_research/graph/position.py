"""The graph's position on the run's ledger (Phase 3 step 5, row R2f; design R1 §1, the
orchestration row; CLAUDE.md §9.7 Resume: the ledger is the run's checkpoint).

Each node of the research graph runs between two lines: ``orch.node.start {step, node}`` before its
body and ``orch.node.end {step, node, update}`` once it returned (``update``: the dict the node
returned, the commit point of its step). A step is one node run, numbered from 0. The lines name
nodes and steps, never the engine, so a topology that compiles to other nodes keeps their shape.

A resume reads them back (:func:`replay`): the state is the run's input folded with every recorded
``update`` through the state's own reducers, and the graph is entered at the node the run stopped in
(started, not ended), or else at the node the graph's routing names after the last node that ended.
The node it re-enters re-runs under its own step; every unit call inside it carries a key built from
that step, so a turn that finished returns from its unit's record without a model call.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, get_origin, get_type_hints

from auto_research.monitor.events import LEDGER_FORMAT

#: The node lines (team ``orchestration``).
NODE_START = "orch.node.start"
NODE_END = "orch.node.end"
NODE_EVENTS = (NODE_START, NODE_END)
TEAM = "orchestration"

#: The run's lines a resume refusal reads.
RUN_START = "run.start"
RUN_FINISH = "run.finish"
#: The event prefixes only a started run writes (a unit's turn lines, the spawn registry's lines).
RAN_PREFIXES = ("unit.turn.", "spawn.")


@dataclass
class Replay:
    """Where a run's graph stands on its ledger: ``state`` the folded state, ``resume_at`` the node to
    enter (``None``: no node ran; else a node name or ``graph.builder.END``), ``step`` the step the
    entered node runs under, ``in_flight`` whether that node had started before the run stopped."""

    state: dict[str, Any] = field(default_factory=dict)
    resume_at: str | None = None
    step: int = 0
    in_flight: bool = False


class Position:
    """The graph's step counter and its node lines: :meth:`wrap` makes a node body write them.

    ``monitor``: the run's ledger (``None``: the steps are counted, nothing is written). ``start``:
    a resume's :class:`Replay`, whose node runs first under its own step."""

    def __init__(self, monitor: Any = None, *, start: Replay | None = None) -> None:
        self.monitor = monitor
        self.next_step = start.step if start is not None else 0
        #: The step of the node running now (``None`` between nodes).
        self.current: int | None = None

    def wrap(self, name: str, body: Callable[[Any], Awaitable[dict[str, Any]]]
             ) -> Callable[[Any], Awaitable[dict[str, Any]]]:
        """``body`` as a graph node: its start line, the body, its end line with what it returned."""

        @functools.wraps(body)
        async def node(state: Any) -> dict[str, Any]:
            step = self.next_step
            self.next_step = step + 1
            self.current = step
            await self._line(NODE_START, f"Node {name} started (step {step})", {"step": step, "node": name})
            update = await body(state)
            await self._line(NODE_END, f"Node {name} ended (step {step})",
                             {"step": step, "node": name, "update": update})
            self.current = None
            return update

        return node

    async def _line(self, event: str, summary: str, data: Mapping[str, Any]) -> None:
        if self.monitor is not None:
            await self.monitor.record(TEAM, event, level=6, summary=summary, data=dict(data))


def reducers(state_type: type) -> dict[str, tuple[Callable[[Any, Any], Any], Callable[[], Any]]]:
    """Each accumulated key of ``state_type`` (a ``TypedDict``): its reducer (the key's ``Annotated``
    metadata) and the empty value it starts from (its type's constructor: ``[]``, ``{}``)."""
    return {key: (hint.__metadata__[0], get_origin(hint.__origin__) or hint.__origin__)
            for key, hint in get_type_hints(state_type, include_extras=True).items()
            if getattr(hint, "__metadata__", None) and callable(hint.__metadata__[0])}


def fold(state: dict[str, Any], update: Mapping[str, Any],
         reduced: Mapping[str, tuple[Callable[[Any, Any], Any], Callable[[], Any]]]) -> None:
    """``update`` folded into ``state`` in place: an accumulated key (``reduced``) through its reducer,
    any other key replaced."""
    for key, value in update.items():
        reduce = reduced.get(key)
        state[key] = reduce[0](state[key], value) if reduce is not None and key in state else value


def replay(rows: Iterable[Mapping[str, Any]], *, initial: Mapping[str, Any], state_type: type,
           route: Callable[[str, Mapping[str, Any]], str]) -> Replay:
    """The graph's position from the run's ledger ``rows`` (``monitor.events.read_rows``).

    ``initial``: the run's input; every ``orch.node.end`` update is folded onto it in ledger order,
    decoded by ``state_type``'s annotations (a ``TypedDict``: models and paths validate back) and
    reduced by each key's reducer (its ``Annotated`` metadata), else replaced. ``route(node, state)``:
    the node the graph goes to after ``node`` (the graph's own edges). The node entered is the last one
    started and not ended, else the route after the last one ended, else ``None`` (nothing ran)."""
    from pydantic import TypeAdapter

    adapter = TypeAdapter(state_type)
    reduced = reducers(state_type)
    state = dict(initial)
    started: tuple[int, str] | None = None
    ended: tuple[int, str] | None = None
    for row in rows:
        event = row.get("event")
        if event not in NODE_EVENTS:
            continue
        data = row.get("data") or {}
        step, node = int(data["step"]), str(data["node"])
        if event == NODE_START:
            started = (step, node)
            continue
        ended = (step, node)
        if started is not None and started[0] == step:
            started = None
        fold(state, adapter.validate_python(data.get("update") or {}), reduced)
    if started is not None:
        return Replay(state=state, resume_at=started[1], step=started[0], in_flight=True)
    if ended is not None:
        return Replay(state=state, resume_at=route(ended[1], state), step=ended[0] + 1)
    return Replay(state=state)


#: What each ledger format changed, as a refusal names it.
FORMAT_CHANGES = {
    2: "since 2026-11-23 a unit's briefs are reports of their own, never fields of its report",
    3: ("since 2026-11-24 each report class's validation jobs are recorded at the run's launch, and a "
        "run's seat files name no validators"),
    4: "since 2026-11-30 an author_chain call files its chain as one list of links",
    5: ("since 2026-11-30 a spawned unit is the name its parent gave it, its briefs are keyed brief/<n>, "
        "and each report is stamped with the brief it answers"),
}


def resume_refusal(rows: Iterable[Mapping[str, Any]], run_id: str) -> str | None:
    """Why a run's ledger ``rows`` cannot resume, or ``None``: its first ``run.start`` carries no
    ``ledger_format`` (recorded before the ledger became the run's checkpoint) or another one than
    this runtime's (``monitor.events.LEDGER_FORMAT``), or the run finished
    (``run.finish``), or it holds what only a started run writes (a node, unit turn or spawn line) and
    no ``run.start`` (a ledger cut or edited by hand: what it ran cannot be read back on a launch). A
    ledger with no ``run.start`` and nothing else a run writes (its launch was refused) is not refused:
    the run starts afresh."""
    first: Mapping[str, Any] | None = None
    ran = False
    for row in rows:
        event = str(row.get("event") or "")
        if event == RUN_FINISH:
            return f"run {run_id} finished; there is nothing to resume"
        if event == RUN_START and first is None:
            first = row.get("data") or {}
        ran = ran or event in NODE_EVENTS or event.startswith(RAN_PREFIXES)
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
    """What the run's first ``run.start`` recorded (its request, ``max_iterations``, and since step 5
    R2f its ``report_formats``), or ``None`` (nothing ran)."""
    for row in rows:
        if row.get("event") == RUN_START:
            return dict(row.get("data") or {})
    return None


def launch_mismatch(launched: Mapping[str, Any] | None, *, request: Any = None, max_iterations: int | None = None,
                    report_formats: list[str] | None = None) -> str | None:
    """Why a resume's given values cannot run (each that differs from what the run's launch recorded,
    ``launched``), or ``None``. A value not given (``None``) is the recorded one."""
    if launched is None:
        return None
    from auto_research.schemas import ResearchRequest

    said: list[str] = []
    if request is not None and "request" in launched:
        recorded = ResearchRequest.model_validate(launched["request"])
        if ResearchRequest.model_validate(request) != recorded:
            said.append(f"its request ({recorded.question!r}; this resume gives {request.question!r})")
    if max_iterations is not None and launched.get("max_iterations") not in (None, max_iterations):
        said.append(f"max_iterations={launched['max_iterations']} (this resume gives {max_iterations})")
    if report_formats is not None and "report_formats" in launched and launched["report_formats"] != report_formats:
        said.append(f"report formats {launched['report_formats']} (this resume gives {report_formats})")
    if not said:
        return None
    return "the run was launched on " + "; ".join(said) + ": a resume runs on what its launch recorded"


__all__ = ["NODE_END", "NODE_EVENTS", "NODE_START", "Position", "RAN_PREFIXES", "Replay", "fold",
           "launch_mismatch", "recorded_launch", "reducers", "replay", "resume_refusal"]
