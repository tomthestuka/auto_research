"""One config file per seat (CLAUDE.md §9.4, ruling 2026-11-22).

A definition in ``config/units/`` is a frozen template. Each seat of a run (a unit instance: a
starting seat by its topology name, a spawned unit by the name its parent gave it) runs from its own file,
``<DATA_DIR>/runs/<run_id>/seats/<instance>.yaml``: its definition with the launch's per-seat edits
(the topology a launch is given: ``run_research(topology=...)``, later the agent map's), validated by
``schemas.unit.UnitDefinition`` and resolved like a definition (``units.definitions.resolve_problems``).

:func:`seat_definitions` applies the edits and refuses, naming the seat and the field, what the
launch's checks of the templates would refuse (an unknown seat or field, a value that does not validate
or resolve, an executing seat naming no toolkit or one twice, a reach holding this repository or another
toolkit, a model role on a runtime the seat cannot run on, a coding pipeline grant whose target no
unit the holder runs, may spawn or has as a starting child runs, or whose vendors no (coder, co-lead)
pair passes); :func:`seed` writes the files and the run's seat record (:func:`record_path`, beside the
checkpoint, out of every unit's reach); :func:`add_seat` writes a spawned unit's (step 5); :func:`topology_definitions` checks a
``schemas.topology.Topology``'s starting seats against the templates and the run's configuration
(row 6a T1);
:func:`read_seats` reads them back on a resume, refusing a seat
whose file is missing from the record or whose bytes differ from it; :func:`read_seat` reads one (at
each fresh turn too, against the hash its unit holds); :func:`regrant_seat` writes a new version of
a child's file when its parent changes its grant (row K6b: the grant only, the old bytes kept). Only
the runtime writes a seat's file.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from auto_research.config_paths import load_yaml
from auto_research.schemas.topology import Topology
from auto_research.schemas.unit import UnitDefinition
from auto_research.units.definitions import (RUN_ONLY_DEFINITIONS, DefinitionError, load_definitions,
                                             pipeline_target_problem, resolve_problems, units_dir)

#: The ledger event mirroring a seat file's hash (the run's seat record holds it: :func:`record_path`).
SEAT_EVENT = "unit.seat"


class SeatError(DefinitionError):
    """A seat's configuration the launch refuses; the message names the seat and the field. ``seat`` (the seat's
    instance) and ``field`` (a dotted field of the seat's spec or its definition, ``caps.max_agents`` for the
    topology's caps) say the same structurally, ``None`` where the refusal names none (the first problem's
    when it names several): read by ``graph.runtime.check_launch`` to point into the file that was sent."""

    def __init__(self, message: str, *, seat: str | None = None, field: str | None = None) -> None:
        super().__init__(message)
        self.seat, self.field = seat, field


def _first_field(problems: Sequence[str]) -> str | None:
    """The field a first ``field: why`` problem line names (``None`` when it names none)."""
    head, sep, _ = problems[0].partition(": ") if problems else ("", "", "")
    return head if sep and " " not in head else None


@dataclass(frozen=True)
class Seat:
    """One seat's file: its instance, path, definition and the SHA-256 of its bytes."""

    instance: str
    path: Path
    definition: UnitDefinition
    sha256: str


def seats_dir(run_id: str) -> Path:
    """The run's seat files: ``<DATA_DIR>/runs/<run_id>/seats/``."""
    from auto_research.sandbox.workspace import run_dir

    return run_dir(run_id) / "seats"


def seat_definitions(
    templates: Mapping[str, UnitDefinition],
    edits: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    classes: Mapping[str, Any] | None = None,
    members: Mapping[str, Any] | None = None,
    children: Mapping[str, Any] | None = None,
) -> dict[str, UnitDefinition]:
    """Each seat's definition: its template (``templates``, instance -> definition) with its edits
    (``edits``, instance -> field -> value) applied and the whole validated again. Raises
    :class:`SeatError` naming the seat and the field for an unknown seat or field, an edited ``name``
    (a seat instantiates its definition) or a value that does not validate or resolve, and for what
    the launch checks of the templates refuse (:func:`_launch_problems`); ``classes``: each seat's
    role class, whose ``report_problem`` refuses a report it cannot file; ``members``: the model member
    each seat runs (``graph.runtime._seat_members``; default its model's first, ``models.resolve``),
    whose vendor a seat holding a coding pipeline grant is checked against; ``children``: each seat's
    starting children by instance (the topology's parent pointers), whose toolkits a holder's target may
    be (``units.definitions.pipeline_target_problem``)."""
    edits = edits or {}
    unknown = sorted(set(edits) - set(templates))
    if unknown:
        raise SeatError(f"seats: unknown seat(s) {', '.join(map(repr, unknown))} (this run's seats: "
                        f"{', '.join(templates)})", seat=unknown[0])
    fields = UnitDefinition.model_fields
    seats: dict[str, UnitDefinition] = {}
    for instance, template in templates.items():
        edit = dict(edits.get(instance) or {})
        problems = [f"{field}: unknown field (fields: {', '.join(fields)})" for field in edit if field not in fields]
        if "name" in edit:
            problems.append("name: a seat instantiates its definition; its name stays the definition's")
        if problems:
            raise SeatError(f"seat {instance}: " + "; ".join(problems), seat=instance, field=_first_field(problems))
        if not edit:
            seats[instance] = template
            continue
        try:
            definition = UnitDefinition.model_validate({**template.model_dump(mode="json"), **edit})
        except ValidationError as exc:
            lines = [f"{'.'.join(str(p) for p in e['loc']) or '(seat)'}: {e['msg']}" for e in exc.errors()]
            raise SeatError(f"seat {instance}: " + "; ".join(lines), seat=instance,
                            field=".".join(str(p) for p in exc.errors()[0]["loc"]) or None) from exc
        problems = resolve_problems(definition)
        if problems:
            raise SeatError(f"seat {instance}: " + "; ".join(problems), seat=instance, field=_first_field(problems))
        seats[instance] = definition
    _launch_problems(seats, classes or {}, members or {}, children or {})
    return seats


def topology_definitions(
    topology: Topology,
    config: Mapping[str, Any] | None = None,
    *,
    classes: Mapping[str, Any] | None = None,
    members: Mapping[str, Any] | None = None,
) -> dict[str, UnitDefinition]:
    """Each starting seat's definition under ``topology`` (row 6a T1), by seat name in the topology's
    order, once what the topology's data alone cannot decide holds (``schemas.topology`` checks the rest):
    each seat names a definition of the configuration's ``units/`` other than the run's own
    (``RUN_ONLY_DEFINITIONS``); each cap is at most the run's (``config``: ``orchestration.yaml``, default
    the configured one, read by ``Run.from_config``; ``max_agents``, ``max_depth``, ``max_briefs``); each
    seat mints under a receipt source of its own (its definition's ``source``, else its name), none the run
    reserves; each seat's edits pass as a launch seat edit does (:func:`seat_definitions`, with
    ``classes`` and ``members`` as it takes them); and each seat starts as a starting unit does
    (``units.run.Run.start`` under the topology's caps and the run's scope: its grant's caps, its reach,
    the seat count). A starting seat is the human's spawn, so no grant is compared with its parent's.
    Raises :class:`SeatError` naming the seat and the field."""
    import dataclasses

    from auto_research.schemas.topology import RESERVED_NAMES
    from auto_research.units.run import Run, SpawnRefused

    base = Run.from_config(config)
    caps: dict[str, int] = {}
    for key in ("max_agents", "max_depth", "max_briefs"):
        held, asked = getattr(base, key), getattr(topology.caps, key)
        if asked is not None and asked > held:
            raise SeatError(f"topology: caps.{key}: give at most the run's {held} (orchestration.yaml {key}), "
                            f"or null for the run's; {asked} was given", field=f"caps.{key}")
        caps[key] = held if asked is None else asked
    known = load_definitions()
    team = sorted(set(known) - RUN_ONLY_DEFINITIONS)
    for seat in topology.seats:
        if seat.definition not in team:
            raise SeatError(f"seat {seat.name}: definition: name one of {', '.join(team)}; "
                            f"{seat.definition} is not a team definition of {units_dir()}", seat=seat.name,
                            field="definition")
    templates = {seat.name: known[seat.definition] for seat in topology.seats}
    children: dict[str, list[str]] = {}
    for seat in topology.seats:
        if seat.parent is not None:
            children.setdefault(seat.parent, []).append(seat.name)
    seats = seat_definitions(templates, {seat.name: seat.edits for seat in topology.seats if seat.edits},
                             classes=classes, members=members, children=children)
    held_by: dict[str, str] = {}  # receipt source -> the seat minting under it (a seat without one: its name)
    for name, definition in seats.items():
        source = definition.source or name
        if source in RESERVED_NAMES:
            raise SeatError(f"seat {name}: source: the run reserves {source}; give the seat another source", seat=name, field="source")
        if source in held_by:
            raise SeatError(f"seat {name}: source: {held_by[source]} mints receipts under {source} already; give "
                            f"seat {name} a source of its own (edits: source: <name>)", seat=name, field="source")
        held_by[source] = name
    run = dataclasses.replace(base, **caps)
    for name, definition in seats.items():
        try:
            run.start(definition, instance=name)
        except SpawnRefused as exc:
            raise SeatError(f"seat {name}: {exc}", seat=name) from exc
    return seats


def _launch_problems(seats: Mapping[str, UnitDefinition], classes: Mapping[str, Any],
                     members: Mapping[str, Any], children: Mapping[str, Any]) -> None:
    """The launch's checks of the templates, run over the seats (a seat's edit must pass what its
    template passed): every toolkit a seat names is declared (``toolkit_contract.unit_toolkits``;
    every declared toolkit's checkout is preflight ``toolkit_grants``'s), the reach
    checks (``units.reach``), the runtimes the seats' model roles name
    (``sandbox.coder.harness.check_unit_runtimes``), a report each seat's role class files
    (``report_problem``), and for each seat holding a coding pipeline grant (any seat, row K6): a
    target the seat runs, a definition its grant may spawn runs (its template) or one of its starting
    children (``children``) runs, since a tool it commits serves only the units on its toolkit
    (``units.definitions.pipeline_target_problem``, row 6a D2), and a (coder, co-lead) pair passing the three vendor rules against the seat's own
    member (``sandbox.review.select_pipeline_pair``; ``members``). Raises :class:`SeatError`."""
    from auto_research.models import resolve
    from auto_research.sandbox.coder.harness import check_unit_runtimes
    from auto_research.sandbox.review import PipelineVendorRefused, holder_provider, select_pipeline_pair
    from auto_research.toolkit_contract import unit_toolkits
    from auto_research.units.reach import check_reach_excludes_repo

    problems: list[str] = []
    first: list[tuple[str | None, str | None]] = []  # (seat, field) of each problem, in order

    def refuse(seat: str | None, field: str | None, text: str) -> None:
        problems.append(text)
        first.append((seat, field))

    templates: dict[str, UnitDefinition] = {}
    for instance, definition in seats.items():
        cls = classes.get(instance)
        if cls is not None and (problem := cls.report_problem(definition)):
            refuse(instance, "report", f"seat {instance}: report: {problem}")
        member = members.get(instance) or resolve(definition.model).handles[0].config
        if definition.execution:
            try:
                unit_toolkits(definition)
            except ValueError as exc:
                refuse(instance, "toolkits", f"seat {instance}: {exc}")
        target = definition.author_toolkit
        if target is None:
            continue
        if not templates:
            templates.update(load_definitions())  # what a spawn instantiates, read once
        mine = [seats[child] for child in children.get(instance, ()) if child in seats]
        if (problem := pipeline_target_problem(definition, children=mine, templates=templates)) is not None:
            refuse(instance, "grant.author_tools", f"seat {instance}: {problem}")
        try:
            select_pipeline_pair(getattr(member, "provider", None) or holder_provider(definition), holder=instance)
        except PipelineVendorRefused as exc:
            refuse(instance, "grant.author_tools", f"seat {instance}: grant.author_tools: {exc}")
    for check in (check_reach_excludes_repo, check_unit_runtimes):
        try:
            check(seats)
        except (ValueError, RuntimeError) as exc:
            refuse(None, None, f"seats: {exc}")
    if problems:
        raise SeatError("; ".join(problems), seat=first[0][0], field=first[0][1])


def _text(definition: UnitDefinition) -> str:
    return yaml.safe_dump(definition.model_dump(mode="json", exclude_none=False), sort_keys=False)


def record_path(run_id: str) -> Path:
    """The run's seat record: each seat file's SHA-256 by instance (``seats.json``), in the run's
    record folder beside its checkpoint (``sandbox.workspace.ledger_dir``): where a resume reads its
    own state, out of every unit's reach, kept whether or not the run writes a ledger (the
    ``unit.seat`` lines mirror it)."""
    from auto_research.sandbox.workspace import ledger_dir

    return ledger_dir(run_id) / "seats.json"


def _write_atomic(path: Path, data: bytes) -> None:
    partial = path.with_name(path.name + ".part")
    partial.write_bytes(data)
    os.replace(partial, path)


def seed(run_id: str, definitions: Mapping[str, UnitDefinition]) -> dict[str, Seat]:
    """Write each seat's file (``<instance>.yaml`` in :func:`seats_dir`, replaced whole), then the
    run's seat record (:func:`record_path`), and return the seats."""
    folder = seats_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    seats: dict[str, Seat] = {}
    for instance, definition in definitions.items():
        data = _text(definition).encode("utf-8")
        path = folder / f"{instance}.yaml"
        _write_atomic(path, data)
        seats[instance] = Seat(instance, path, definition, hashlib.sha256(data).hexdigest())
    record = record_path(run_id)
    record.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(record, json.dumps({i: seat.sha256 for i, seat in seats.items()}, indent=1).encode("utf-8"))
    return seats


def add_seat(run_id: str, instance: str, definition: UnitDefinition) -> Seat:
    """Write the file of a seat the runtime creates during the run (a spawned unit, CLAUDE.md §9.7:
    ``<instance>.yaml`` in :func:`seats_dir`, its instance the name its parent gave it) and add its
    hash to the run's seat record; returns the seat. Refused (:class:`SeatError`) for an instance the
    record already holds: a seat's file is written once, and only by the runtime."""
    record = record_path(run_id)
    try:
        hashes = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}
    except (OSError, ValueError) as exc:
        raise SeatError(f"{record}: the run's seat record cannot be read ({exc})") from exc
    if instance in hashes:
        raise SeatError(f"seat {instance}: the run's seat record holds it already; a seat's file is written once")
    data = _text(definition).encode("utf-8")
    path = seats_dir(run_id) / f"{instance}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, data)
    seat = Seat(instance, path, definition, hashlib.sha256(data).hexdigest())
    record.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(record, json.dumps({**hashes, instance: seat.sha256}, indent=1).encode("utf-8"))
    return seat


def regrant_seat(run_id: str, instance: str, definition: UnitDefinition) -> Seat:
    """Write a new version of seat ``instance``'s file holding ``definition`` (a regrant, CLAUDE.md §9.7 Grants,
    row K6b: "a seat's file is written once" relaxes for the grant only): refused (:class:`SeatError`)
    for a seat the run's record does not hold, a file that differs from its recorded hash, or a
    definition that differs from the current one in any field but ``grant``. The current file's bytes
    are kept as ``.versions/<name>.<n>.yaml`` beside it (``n`` counting from 1), so every hash the
    ledger recorded stays checkable; the record then holds the new file's hash. Returns the new seat."""
    record = record_path(run_id)
    try:
        hashes = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SeatError(f"{record}: the run's seat record cannot be read ({exc})") from exc
    if not isinstance(hashes.get(instance), str):
        raise SeatError(f"seat {instance}: the run's seat record holds no such seat")
    path = seats_dir(run_id) / f"{instance}.yaml"
    current = read_seat(path, sha256=hashes[instance])
    changed = sorted(field for field in UnitDefinition.model_fields
                     if field != "grant" and getattr(current.definition, field) != getattr(definition, field))
    if changed:
        raise SeatError(f"seat {instance}: a regrant changes the grant only, not {', '.join(changed)}")
    versions = path.parent / ".versions"
    versions.mkdir(parents=True, exist_ok=True)
    n = 1
    while (versions / f"{path.stem}.{n}.yaml").exists():
        n += 1
    _write_atomic(versions / f"{path.stem}.{n}.yaml", path.read_bytes())
    data = _text(definition).encode("utf-8")
    _write_atomic(path, data)
    seat = Seat(instance, path, definition, hashlib.sha256(data).hexdigest())
    _write_atomic(record, json.dumps({**hashes, instance: seat.sha256}, indent=1).encode("utf-8"))
    return seat


def read_seats(run_id: str, instances: Any) -> dict[str, Seat]:
    """Read back the seats ``instances`` of a run (a resume): each file against the hash the run's
    seat record holds for it. Raises :class:`SeatError` when the record is missing or unreadable, holds
    no hash for a seat, or a file differs from its hash."""
    record = record_path(run_id)
    try:
        hashes = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SeatError(f"{record}: the run's seat record cannot be read ({exc}); its seat files cannot be "
                        "trusted, so start a new run") from exc
    missing = sorted(i for i in instances if not isinstance(hashes.get(i), str))
    if missing:
        raise SeatError(f"{record}: no recorded hash for seat(s) {', '.join(missing)}; a resume runs only "
                        "the seats its launch wrote, so start a new run")
    return {i: read_seat(seats_dir(run_id) / f"{i}.yaml", sha256=hashes[i]) for i in instances}


def read_seat(path: Path, *, sha256: str | None = None) -> Seat:
    """Read one seat's file. ``sha256``: the hash the runtime recorded for it; a file whose bytes
    differ was changed outside the runtime and is refused. Raises :class:`SeatError` naming the file
    for a missing or unreadable file, a field that does not validate or a name that does not resolve."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise SeatError(f"{path}: the seat's file cannot be read ({exc})") from exc
    digest = hashlib.sha256(data).hexdigest()
    if sha256 is not None and digest != sha256:
        raise SeatError(f"{path}: the seat's file changed outside the runtime (sha256 {digest[:12]}, "
                        f"recorded {sha256[:12]}); a seat's file changes only through the runtime")
    try:
        loaded = load_yaml(data.decode("utf-8"))
        definition = UnitDefinition.model_validate(loaded)
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise SeatError(f"{path}: the seat's file cannot be read ({exc})") from exc
    except ValidationError as exc:
        if _before_allow_list(loaded):
            raise SeatError(f"{path}: the seat's file was written before a unit's grant became its allow-list "
                            "(Phase 3 step 6, row K6: `coding_pipeline` and `grant.children` became "
                            "`grant.author_tools` and `grant.spawn`); this runtime cannot resume that run, "
                            "so start a new run") from exc
        lines = [f"{'.'.join(str(p) for p in e['loc']) or '(seat)'}: {e['msg']}" for e in exc.errors()]
        raise SeatError(f"{path}: " + "; ".join(lines)) from exc
    problems = resolve_problems(definition)
    if problems:
        raise SeatError(f"{path}: " + "; ".join(problems))
    return Seat(path.stem, path, definition, digest)


def _before_allow_list(loaded: Any) -> bool:
    """Whether a seat file's data is the shape written before row K6 (a top-level ``coding_pipeline``
    or a ``grant.children``)."""
    if not isinstance(loaded, dict):
        return False
    grant = loaded.get("grant")
    return "coding_pipeline" in loaded or (isinstance(grant, dict) and "children" in grant)


__all__ = [
    "SEAT_EVENT",
    "Seat",
    "SeatError",
    "add_seat",
    "read_seat",
    "read_seats",
    "record_path",
    "regrant_seat",
    "seat_definitions",
    "seats_dir",
    "seed",
    "topology_definitions",
]
