"""Async-safe run monitor events and rendering."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
from threading import Lock
from typing import Any, TextIO
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


TEAM_ORDER = ("run", "reviewer", "librarian", "analyst", "tooling", "orchestration")
TEAM_LABELS = {
    "run": "Run",
    "reviewer": "Reviewer",
    "librarian": "Librarians",
    "analyst": "Analysts",
    "tooling": "Tools",
    "orchestration": "Orchestration",
}


def _last_sequence(path: Path) -> int:
    """Highest ``sequence`` already recorded in a monitor JSONL (0 for absent/empty/unreadable).

    Lets a resumed run continue one coherent, monotonically-numbered ledger instead of restarting
    at 1 — numbering matters because readers key on ``(run_id, sequence)`` (the spend rollup
    de-duplicates on it, so a restarted count would collide and drop rows from the totals).
    """

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return 0
    highest = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            highest = max(highest, int(json.loads(line).get("sequence", 0) or 0))
        except (json.JSONDecodeError, TypeError, ValueError):
            continue  # a torn tail line from a hard kill must not reset the count
    return highest


def _instances_of(rows: Any) -> tuple[dict[str, "UnitIdentity"], set[str]]:
    """The unit instances a ledger's events name, by actor, and the actors whose instance ended last
    (a ``unit.spawn`` after a ``unit.end`` reopens it). ``rows``: ``(actor, event, unit)``."""
    instances: dict[str, UnitIdentity] = {}
    ended: set[str] = set()
    for actor, event, unit in rows:
        if not actor or unit is None:
            continue
        instances[actor] = unit if isinstance(unit, UnitIdentity) else UnitIdentity.model_validate(unit)
        if event == "unit.end":
            ended.add(actor)
        elif event == "unit.spawn":
            ended.discard(actor)
    return instances, ended


def _ledger_instances(path: Path) -> tuple[dict[str, "UnitIdentity"], set[str]]:
    """:func:`_instances_of` over a monitor JSONL (empty for an absent or unreadable one; a torn or
    foreign line is skipped)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}, set()
    rows = []
    for line in text.splitlines():
        try:
            data = json.loads(line)
            rows.append((data.get("actor"), data.get("event"), data.get("unit")))
        except (json.JSONDecodeError, AttributeError):
            continue
    try:
        return _instances_of(rows)
    except ValueError:
        return {}, set()


def _terminate_partial_line(path: Path) -> None:
    """End the file on a newline before appending to it.

    A hard kill can stop mid-write, leaving a truncated last line; appending straight onto it would
    glue the next event to that fragment and cost a readable record. Adding the newline keeps the
    fragment its own (skipped-as-corrupt) line instead.
    """

    try:
        with path.open("rb+") as handle:
            handle.seek(0, 2)
            if handle.tell() == 0:
                return
            handle.seek(-1, 2)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
    except OSError:
        pass


def validate_chatter(chatter: int) -> int:
    """Return a validated 1-10 chatter level."""

    if not 1 <= chatter <= 10:
        raise ValueError("chatter must be between 1 and 10")
    return chatter


def default_monitor_jsonl_path(stem: str = "run") -> Path:
    """Return a timestamped monitor JSONL path in the runtime data dir."""

    from auto_research.env import runtime_data_dir  # local import avoids circularity at module load

    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return runtime_data_dir() / "monitors" / f"{timestamp}_{stem}.jsonl"


class UnitIdentity(BaseModel):
    """The unit instance an event belongs to (CLAUDE.md §9.7, ruling 2026-11-18): the instance, its
    definition, its parent instance and the call that spawned it. A starting unit is depth 0: no
    parent and no call, its instance id its name."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instance: str
    definition: str
    parent: str | None = None
    call: str | None = None


def instance_id(name: str, *, parent: str | None = None, call: str | None = None) -> str:
    """A unit instance's id, derived from its parent and the call that spawned it, so the same
    spawn names the same instance on resume. A starting unit (no parent) is named by ``name``."""
    if parent is None:
        if call is not None:
            raise ValueError("a starting unit has no spawning call")
        return name
    if not call:
        raise ValueError("a spawned unit names the call that spawned it")
    return f"{parent}/{call}"


class MonitorEvent(BaseModel):
    """One ordered monitor event from a research run."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    sequence: int = Field(ge=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    team: str = Field(min_length=1)
    event: str = Field(min_length=1)
    level: int = Field(ge=1, le=10)
    summary: str = Field(min_length=1)
    actor: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    cost_usd_total: float | None = None
    """The run's accumulated LLM spend at the moment this event was recorded, read from the
    :class:`~auto_research.observability.costs.CostMeter` wired onto the monitor. ``None`` when no
    meter is attached (a unit test, a monitor reconstructed from an older log), which also keeps
    the rendered line byte-identical to the pre-cost format."""
    unit: UnitIdentity | None = None
    """The unit instance whose event this is: set on every event whose ``actor`` names an instance
    the monitor opened (:meth:`RunMonitor.open_instance`); ``None`` (and absent from the JSONL line)
    for every other event."""


def _ledger_line(event: MonitorEvent) -> str:
    """One JSONL line of ``event``: ``unit`` is written only when the event has one, so a line of
    any other event is what it was before instance identity."""
    data = event.model_dump(mode="json")
    if data.get("unit") is None:
        data.pop("unit", None)
    return json.dumps(data, sort_keys=True)


class RunMonitor:
    """Collect and render run events at an XSPEC-like chatter level."""

    def __init__(
        self,
        *,
        chatter: int = 10,
        run_id: str | None = None,
        jsonl_path: str | Path | None = None,
        stream: TextIO | None = None,
        cost_meter: Any | None = None,
    ) -> None:
        self.chatter = validate_chatter(chatter)
        self.run_id = run_id or uuid4().hex
        self.jsonl_path = Path(jsonl_path).expanduser() if jsonl_path is not None else None
        self.stream = stream
        # Duck-typed CostMeter (kept loose so `monitor` imports nothing from `observability`):
        # anything exposing `.total_usd`. Set by `run_research`; see costs.CostMeter.
        self.cost_meter = cost_meter
        self._events: list[MonitorEvent] = []
        self._sequence = 0
        self._lock = Lock()
        #: The unit instances opened on this ledger, by name (the ``actor`` their events carry),
        #: and the names whose instance ended (§9.7).
        self._instances: dict[str, UnitIdentity] = {}
        self._ended: set[str] = set()
        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            # APPEND to an existing ledger, continuing its numbering — never erase it. A resumed
            # run (`--resume`) constructs a new monitor over the SAME file, so truncating here
            # threw away everything the run had recorded before the interruption: the durable-resume
            # evidence (a reader looks for new events *after* the restart) and, since cost joined
            # the ledger, all spend booked before it. Only a deliberate fresh start is destructive,
            # and that is `run_research_nohup(overwrite=True)`, which removes the whole run dir
            # first — so nothing here needs to clear anything.
            self._sequence = _last_sequence(self.jsonl_path)
            # A resumed run continues the instances its ledger holds: one still open is not opened
            # (spawned) again, one that ended is opened anew.
            self._instances, self._ended = _ledger_instances(self.jsonl_path)
            _terminate_partial_line(self.jsonl_path)

    @property
    def events(self) -> tuple[MonitorEvent, ...]:
        """Return a stable snapshot of recorded events."""

        with self._lock:
            return tuple(self._events)

    async def record(
        self,
        team: str,
        event: str,
        *,
        level: int,
        summary: str,
        actor: str | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> MonitorEvent | None:
        """Record an event.

        Always streams to JSONL at full fidelity (level 1–10).
        Only stores in memory and returns the event when level <= chatter,
        so chatter controls terminal/notebook output without affecting the log.
        Every event carries the run's accumulated spend (``cost_usd_total``) when a cost meter
        is attached, so cost is readable on any line of the ledger without a second log.
        """
        validate_chatter(level)
        with self._lock:
            self._sequence += 1
            monitor_event = MonitorEvent(
                run_id=self.run_id,
                sequence=self._sequence,
                team=team,
                event=event,
                level=level,
                summary=summary,
                actor=actor,
                data=_jsonable_dict(data or {}),
                cost_usd_total=self._cost_total(),
                unit=self._instances.get(actor) if actor is not None else None,
            )
            if self.jsonl_path is not None:
                with self.jsonl_path.open("a", encoding="utf-8") as stream:
                    stream.write(_ledger_line(monitor_event))
                    stream.write("\n")
            if level > self.chatter:
                return None
            self._events.append(monitor_event)
            if self.stream is not None:
                _write_stream_event(self.stream, monitor_event)
        return monitor_event

    async def open_instance(
        self, name: str, *, definition: str, parent: str | None = None, call: str | None = None
    ) -> UnitIdentity:
        """Open the unit instance ``name`` on the ledger (``unit.spawn``): from here on every event
        whose ``actor`` is ``name`` carries its identity. ``parent`` and ``call``: the instance that
        spawned it and the call that did; a starting unit has neither (depth 0). Opening a name
        already open records nothing and returns its identity."""
        identity = UnitIdentity(instance=instance_id(name, parent=parent, call=call),
                                definition=definition, parent=parent, call=call)
        with self._lock:
            known = self._instances.get(name)
            if known is not None and name not in self._ended:
                return known
            self._instances[name] = identity
            self._ended.discard(name)
        await self.record(
            "run", "unit.spawn", level=3, actor=name,
            summary=f"{name} opened ({definition})",
            data={"instance": identity.instance, "definition": definition, "parent": parent, "call": call},
        )
        return identity

    async def close_instances(self, *, reason: str) -> list[str]:
        """End every open unit instance on the ledger (``unit.end``, with ``reason``) and return their
        names; an instance already ended is not ended again."""
        with self._lock:
            names = [name for name in self._instances if name not in self._ended]
            self._ended.update(names)
        for name in names:
            await self.record("run", "unit.end", level=3, actor=name,
                              summary=f"{name} ended: {reason}",
                              data={"instance": self._instances[name].instance, "reason": reason})
        return names

    def _cost_total(self) -> float | None:
        """Read the attached cost meter's running total (guarded — a meter fault never blocks a
        recording, mirroring [J2]: observability must not decide whether real work proceeds)."""

        meter = self.cost_meter
        if meter is None:
            return None
        try:
            return float(meter.total_usd)
        except Exception:  # noqa: BLE001
            return None

    def events_by_team(self) -> OrderedDict[str, list[MonitorEvent]]:
        """Return events grouped by team, in report order."""

        snapshot = sorted(self.events, key=lambda event: event.sequence)
        grouped: dict[str, list[MonitorEvent]] = {}
        for event in snapshot:
            grouped.setdefault(event.team, []).append(event)

        ordered: OrderedDict[str, list[MonitorEvent]] = OrderedDict()
        for team in TEAM_ORDER:
            if team in grouped:
                ordered[team] = grouped.pop(team)
        for team in sorted(grouped):
            ordered[team] = grouped[team]
        return ordered

    def render_markdown(self, *, grouped: bool = True) -> str:
        """Render the recorded events as a human-readable Markdown report."""

        lines = [
            f"# auto_research monitor {self.run_id}",
            "",
            f"- Chatter: {self.chatter}",
            f"- Events: {len(self.events)}",
        ]
        # Derived from the events themselves (not the live meter) so a monitor reconstructed from
        # JSONL reports the same total as the run that wrote it.
        spend = [event.cost_usd_total for event in self.events if event.cost_usd_total is not None]
        if spend:
            lines.append(f"- Accumulated cost: ${max(spend):.4f}")
        lines.append("")
        if grouped:
            for team, events in self.events_by_team().items():
                lines.extend([f"## {TEAM_LABELS.get(team, team.title())}", ""])
                lines.extend(_render_events(events))
        else:
            lines.extend(_render_events(sorted(self.events, key=lambda event: event.sequence)))
        return "\n".join(lines).rstrip() + "\n"

    def write_jsonl(self, path: str | Path | None = None) -> Path:
        """Write the **in-memory** events as JSONL to a *copy* path and return it.

        In-memory events are chatter-filtered, so this is a snapshot for export — writing it over
        the run's own live ledger would replace the full-fidelity record with a subset (and drop
        the level-10 ``cost.call`` events below chatter 10). Passing the live path is therefore
        refused; the live ledger is only ever appended to, by ``record()``.
        """

        target = Path(path).expanduser() if path is not None else self.jsonl_path
        if target is None:
            target = default_monitor_jsonl_path()
        if self.jsonl_path is not None and target.resolve() == self.jsonl_path.resolve():
            raise ValueError(
                f"refusing to rewrite the live monitor ledger {target} from chatter-filtered "
                "in-memory events — pass a copy path (the live file is append-only)"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as stream:
            for event in sorted(self.events, key=lambda item: item.sequence):
                stream.write(_ledger_line(event))
                stream.write("\n")
        return target

    def write_markdown(self, path: str | Path, *, grouped: bool = True) -> Path:
        """Write a Markdown monitor report and return the path."""

        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.render_markdown(grouped=grouped), encoding="utf-8")
        return target

    @classmethod
    def from_jsonl(cls, path: str | Path, *, chatter: int = 10) -> "RunMonitor":
        """Reconstruct a RunMonitor from a previously written JSONL file."""

        source = Path(path).expanduser()
        events = [
            MonitorEvent.model_validate_json(line)
            for line in source.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        run_id = events[0].run_id if events else uuid4().hex
        monitor = cls.__new__(cls)
        monitor.chatter = validate_chatter(chatter)
        monitor.run_id = run_id
        monitor.jsonl_path = None
        monitor.stream = None
        monitor._events = events
        # Highest sequence, not the row count: a resumed ledger's numbering continues across
        # segments and a torn line is skipped, so counting rows could hand out a used number.
        monitor._sequence = max((event.sequence for event in events), default=0)
        monitor._lock = Lock()
        monitor._instances, monitor._ended = _instances_of(
            (e.actor, e.event, e.unit) for e in events
        )
        monitor.cost_meter = None  # a replayed run's cost lives in the events, not a live meter
        return monitor


def _render_events(events: Sequence[MonitorEvent]) -> list[str]:
    lines: list[str] = []
    for event in events:
        title = f"### {event.sequence}. {event.event}"
        if event.actor:
            title = f"{title} - {event.actor}"
        lines.extend(
            [
                title,
                "",
                f"- Time: {event.created_at.isoformat()}",
                f"- Level: {event.level}",
                *(
                    [f"- Cost so far: ${event.cost_usd_total:.4f}"]
                    if event.cost_usd_total is not None
                    else []
                ),
                f"- Summary: {event.summary}",
                "",
            ]
        )
        if event.data:
            lines.extend(
                [
                    "```json",
                    json.dumps(event.data, indent=2, sort_keys=True),
                    "```",
                    "",
                ]
            )
    return lines


def write_stream_event(stream: TextIO, event: MonitorEvent) -> None:
    """Write one concise, live-friendly monitor line (public: the detached-run follower in
    ``graph/detached.py`` reuses this so a tailed JSONL renders identically to a live run)."""
    _write_stream_event(stream, event)


def _write_stream_event(stream: TextIO, event: MonitorEvent) -> None:
    """Write one concise, live-friendly monitor line."""

    try:
        stream.write(_format_stream_event(event))
        stream.flush()
    except (OSError, ValueError):
        pass


def _format_stream_event(event: MonitorEvent) -> str:
    # The end-of-run summary is a block, not a line: render it in full so a live terminal, a
    # detached follower and a notebook cell all end on the same readable digest.
    if event.event == "run.summary" and event.data:
        from auto_research.monitor.summary import render_run_summary

        return render_run_summary(event.data)
    timestamp = event.created_at.strftime("%H:%M:%S")
    subject = _stream_subject(event)
    actor = f" {event.actor}" if event.actor else ""
    detail = _stream_detail(event.data)
    suffix = f" | {detail}" if detail else ""
    # Accumulated spend rides in a fixed column right after the sequence, so burn rate is
    # eyeballable down the log without a second file to correlate.
    cost = f" ${event.cost_usd_total:,.2f}" if event.cost_usd_total is not None else ""
    return (
        f"[{timestamp}] #{event.sequence:04d}{cost} {subject} L{event.level} "
        f"{event.event}{actor}: {event.summary}{suffix}\n"
    )


def _stream_subject(event: MonitorEvent) -> str:
    model = event.data.get("model")
    if isinstance(model, str) and model:
        return f"{event.team}({model})"
    return event.team


def _stream_detail(data: Mapping[str, Any]) -> str:
    parts: list[str] = []
    if not data:
        return ""

    run_id = data.get("run_id")
    if isinstance(run_id, str):
        parts.append(f"run_id={run_id[:12]}")

    search_request = data.get("search_request")
    if isinstance(search_request, Mapping):
        query = search_request.get("query")
        sources = search_request.get("sources")
        if query:
            parts.append(f"query={_short(query)}")
        if sources:
            parts.append(f"sources={','.join(str(s) for s in sources)}")

    for key in ("results", "paths"):
        value = data.get(key)
        if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
            parts.append(f"{key}={len(value)}")

    calls = data.get("calls")
    if isinstance(calls, Sequence) and not isinstance(calls, str | bytes | bytearray):
        names: list[str] = []
        for call in calls[:5]:
            if isinstance(call, Mapping):
                name = str(call.get("name", "tool"))
                if call.get("is_error"):
                    name += "!"
                names.append(name)
        if len(calls) > 5:
            names.append(f"+{len(calls) - 5}")
        if names:
            parts.append(f"tools={','.join(names)}")

    tool = data.get("tool")
    if isinstance(tool, str) and tool:
        parts.append(f"tool={tool}")
        parts.append(f"status={'error' if data.get('is_error') else 'ok'}")

    chars = data.get("chars")
    if isinstance(chars, int):
        parts.append(f"chars={chars}")

    figure_count = data.get("figure_count")
    if isinstance(figure_count, int):
        parts.append(f"figures={figure_count}")

    verdict = data.get("verdict")
    if isinstance(verdict, Mapping):
        flags = [
            f"accepted={verdict.get('accepted')}",
            f"assign_to={verdict.get('assign_to')}",
        ]
        parts.append(" ".join(flags))

    path = data.get("path")
    if path:
        parts.append(f"path={_short(path, limit=120)}")

    error = data.get("error")
    if error:
        parts.append(f"error={_short(error, limit=160)}")

    return " ".join(parts)


def _short(value: Any, *, limit: int = 80) -> str:
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "~"


def _jsonable_dict(data: Mapping[str, Any]) -> dict[str, Any]:
    return {str(key): _jsonable(value) for key, value in data.items()}


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_jsonable(item) for item in value]
    if isinstance(value, set):
        return sorted(_jsonable(item) for item in value)
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return repr(value)
