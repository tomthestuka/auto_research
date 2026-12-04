"""Put any model in any seat, for the length of one test, without editing the configuration.

**Why this exists.** Every live test that drives a real role resolves its model the way production
does — ``load_registry().resolve("analyst")`` — so it measures whatever the machine-local
configuration happens to name. That is right for a regression test and useless for a *probe*: the
science sweep runs members no configuration names, and the question "can this model hold this
seat" cannot be asked by a test whose seats are fixed. The alternative each test reached for
instead was to build a ``ModelHandle`` by hand, which skips the role layer — the 2026-08-06
lesson, where live tests calling ``provider.call`` directly never executed ``roles.py`` and a
defect above the adapter stayed invisible for a week.

**The mechanism is the configuration pointer, not an injection seam.** ``AUTO_RESEARCH_CONFIG_DIR``
already exists (``auto_research.config_paths``) and every reader of every configured fact goes
through it. So a seat override here is a *whole configuration directory*: the repository's other
files copied byte for byte, a ``models.yaml`` with the named roles replaced, and a
``topology.yaml`` (the configured team) whose seats pinned to an overridden role run the override. Code
under test then resolves the overridden seat through its ordinary path, knowing nothing about this
module, and the media guard, key rotation, retry and prompt loading are all still in front of it.

Three properties make it safe to point a *running* process at a new directory:

* ``load_registry()`` holds no cache and resolves ``models_yaml()`` on every call.
* The four cached configuration readers key on the **resolved path**, so they are not served the
  previous directory's answer.
* The caches that hold a *value* rather than a path (the ReAct loop caps, the structured-retry
  cap, the jail flags) are unaffected **because orchestration is copied unchanged** — an override
  never varies a cap, only which model sits where. Keep it that way: a helper that also edited
  ``orchestration.yaml`` would be silently ineffective for anything already read once.

Two ways in, and they compose:

``seated(...)``
    A context manager, for a test that knows which member it wants::

        with seated(analyst=seat("openai", "gpt-5.6-terra")):
            analyst = AnalystAgent(model=load_registry().resolve("analyst").handles[0], ...)

``AUTO_RESEARCH_SEATS`` / ``--seats``
    A whole-session override applied by ``tests/conftest.py``, so **any** existing live test runs
    against any seat assignment with no edit to that test::

        AUTO_RESEARCH_SEATS='analyst=openai:gpt-5.6-terra,reviewer=dashscope:qwen3.8-max' \
            pytest tests/test_live_figure_vision.py --live -s

Parameters travel with the seat, and by default they are the **sweep's pinned settings** rather
than a vendor default, because a probe of a batch's condition has to send the batch's request: the
effort level is what the campaign pins, and intra-model effort spread dwarfs every between-model
gap. ``benchmarks.science_bench.arms`` owns those constants; this module reads them so there is
one definition and not a second one that drifts.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

import yaml

from auto_research.config_paths import CONFIG_DIR_ENV, repo_config_dir
from auto_research.config_paths import config_dir as current_config_dir
from tests.doubles import NoCallModel

#: Environment variable holding a whole-session seat assignment, read by ``tests/conftest.py``.
SEATS_ENV = "AUTO_RESEARCH_SEATS"

#: The configuration files a directory must hold to configure a process. ``models.yaml`` is the
#: one an override rewrites; the rest are copied so nothing else about the run differs.
_CONFIG_FILES = (
    "orchestration.yaml", "models.yaml", "code_gate.yaml", "model_capabilities.yaml",
)
#: The configuration folders copied whole: the unit definitions (``config/units/``).
_CONFIG_FOLDERS = ("units",)
#: The run's default team (``config/topology.yaml``): copied with each overridden seat re-pinned
#: (:func:`topology_config`).
TOPOLOGY_FILE = "topology.yaml"


@dataclass(frozen=True)
class SeatOverride:
    """One model — a ``models.yaml`` member waiting to be written. What it may be sent is its
    adapter's declaration (A1), never a flag here."""

    provider: str
    model: str
    parameters: dict[str, Any] = field(default_factory=dict)
    harness: str | None = None
    base_url: str | None = None
    key_env: str | None = None
    context_tokens: int | None = None

    def member(self) -> dict[str, Any]:
        """This override as one ``models.yaml`` member entry.

        Named for its model, as both the live configuration and the sweep's own roster do: a model
        knowing which model it is leaks nothing, and it keeps a failure legible in a log.
        """
        name = "".join(c if c.isalnum() else "_" for c in self.model.lower()).strip("_")
        entry: dict[str, Any] = {
            "name": name or "probe",
            "provider": self.provider,
            "model": self.model,
        }
        if self.parameters:
            entry["parameters"] = dict(self.parameters)
        for key in ("harness", "base_url", "key_env", "context_tokens"):
            value = getattr(self, key)
            if value is not None:
                entry[key] = value
        return entry


def pinned_parameters(provider: str) -> dict[str, Any]:
    """The campaign's pinned per-vendor call settings for ``provider``.

    Read from ``benchmarks.science_bench.arms`` rather than restated, so a probe cannot drift from
    the batch it is probing. Falls back to empty when the benchmark package is not importable,
    which keeps this module usable on its own.
    """
    try:
        from benchmarks.science_bench import arms
    except Exception:  # noqa: BLE001 — a probe must not depend on the benchmark being importable
        return {}
    return dict(arms.pinned_parameters(provider))


def seat(
    provider: str,
    model: str,
    *,
    parameters: Mapping[str, Any] | None = None,
    **extra: Any,
) -> SeatOverride:
    """One seat override, carrying the campaign's pinned settings unless told otherwise."""
    return SeatOverride(
        provider=provider,
        model=model,
        parameters=dict(parameters) if parameters is not None else pinned_parameters(provider),
        **extra,
    )


def from_seat(sweep_seat: Any) -> SeatOverride:
    """A :class:`benchmarks.science_bench.arms.Seat` as an override."""
    return SeatOverride(
        provider=sweep_seat.provider,
        model=sweep_seat.model,
        parameters=sweep_seat.parameters(),
    )


def configured_seat(role: str, index: int = 0) -> SeatOverride:
    """The ``index``-th member the configuration seats in ``role``, as an override for another role.

    For a cell whose ruling picks a cheaper tier than its own seat: it names the configured role
    that holds that tier, never a model, so the member follows the configuration (and ``--seats``).
    Read through the configuration pointer, with every field of the member; a field an override
    cannot carry is refused rather than dropped.
    """
    from auto_research.config_paths import models_yaml

    with models_yaml().open("r", encoding="utf-8") as stream:
        members = ((yaml.safe_load(stream) or {}).get("roles") or {})[role]["members"]
    entry = dict(members[index])
    entry.pop("name", None)  # an override is named for its model (`SeatOverride.member`)
    carried = {f for f in SeatOverride.__dataclass_fields__}
    unknown = sorted(set(entry) - carried)
    if unknown:
        raise ValueError(f"configured member {role}[{index}] has fields a seat override cannot carry: {unknown}")
    return SeatOverride(**{**entry, "parameters": dict(entry.get("parameters") or {})})


def env_seat(variable: str) -> SeatOverride | None:
    """The seat ``provider:model`` named by environment variable ``variable``, or ``None`` when unset.

    Parsed strictly, as ``--seats`` is: a value that is not ``provider:model`` raises.
    """
    value = os.environ.get(variable)
    if value is None or not value.strip():
        return None
    if any(mark in value for mark in ",=|"):
        raise ValueError(f"{variable} names one seat, provider:model; got {value!r}")
    try:
        [member] = parse_seats(f"seat={value.strip()}")["seat"]
    except ValueError as exc:
        raise ValueError(f"{variable} must be provider:model, got {value!r}: {exc}") from None
    return member


def parse_seats(spec: str) -> dict[str, list[SeatOverride]]:
    """Parse ``role=provider:model[+role2=...]`` into overrides, for the env var and the CLI flag.

    Grammar, kept deliberately small::

        analyst=openai:gpt-5.6-terra,reviewer=dashscope:qwen3.8-max
        analyst=anthropic:claude-sonnet-5|dashscope:qwen3.7-plus

    Commas separate roles; ``|`` separates the members of one role, so a two-member group such as
    the analyst-worker pair is expressible. What a member may be sent is its adapter's
    declaration (A1), so a member carries no capability flag.
    """
    overrides: dict[str, list[SeatOverride]] = {}
    for clause in (part.strip() for part in spec.split(",")):
        if not clause:
            continue
        if "=" not in clause:
            raise ValueError(f"seat spec needs role=provider:model, got {clause!r}")
        role, members = clause.split("=", 1)
        role = role.strip()
        if not role:
            raise ValueError(f"seat spec has an empty role: {clause!r}")
        parsed: list[SeatOverride] = []
        for member in (m.strip() for m in members.split("|")):
            if not member:
                raise ValueError(f"seat spec has an empty member: {clause!r}")
            if "!" in member:
                raise ValueError(
                    f"seat flags are retired (a member's adapter declares what it takes): {member!r}"
                )
            if ":" not in member:
                raise ValueError(f"seat member needs provider:model, got {member!r}")
            provider, model = (piece.strip() for piece in member.split(":", 1))
            if not provider or not model:
                raise ValueError(f"seat member needs provider:model, got {member!r}")
            parsed.append(seat(provider, model))
        overrides[role] = parsed
    if not overrides:
        raise ValueError(f"seat spec named no roles: {spec!r}")
    return overrides


def models_config(
    overrides: Mapping[str, list[SeatOverride]], source: Mapping[str, Any], *, new_roles: Iterable[str] = ()
) -> dict[str, Any]:
    """``source``'s roles with the overridden ones replaced. Every other role is left alone.

    Untouched roles are copied rather than dropped because the registry refuses a configuration
    missing any required role, and because a role nobody is probing must stay what production
    runs. An override naming a role the registry does not hold (``models.registry.REQUIRED_ROLES``) is
    refused, naming the roles: nothing would read it, so the session would measure the configured
    members (a retired ``analyst_worker=`` or ``analyst_lead=``, step 6a). ``new_roles``: the roles a
    test adds for a model of its own (an auditor's seat), named on purpose.
    """
    from auto_research.models.registry import REQUIRED_ROLES

    unknown = sorted(set(overrides) - set(REQUIRED_ROLES) - set(new_roles))
    if unknown:
        raise ValueError(f"seat override names {', '.join(unknown)}, which no unit reads; the roles are "
                         f"{', '.join(sorted(REQUIRED_ROLES))} (one analyst role since step 6a: analyst=)")
    roles = {name: dict(group) for name, group in (source.get("roles") or {}).items()}
    for role, members in overrides.items():
        roles[role] = {"members": [member.member() for member in members]}
    return {"roles": roles}


def write_config_dir(
    destination: Path, overrides: Mapping[str, list[SeatOverride]], *, source: Path | None = None,
    new_roles: Iterable[str] = (),
) -> Path:
    """Build a configuration directory at ``destination`` with the seats overridden.

    The files that are not ``models.yaml`` or ``topology.yaml`` are copied byte for byte: an
    override varies who sits in a seat and nothing else, which is also what keeps the value-caching
    configuration readers correct in a process that has already read them. ``topology.yaml`` (the
    configured team) is copied with each seat pinned to an overridden role's member re-pinned to the
    override (:func:`topology_config`), so a launch runs the configured team on the override.
    """
    origin = source or repo_config_dir()
    destination.mkdir(parents=True, exist_ok=True)
    for name in _CONFIG_FILES:
        candidate = origin / name
        if candidate.is_file():
            shutil.copyfile(candidate, destination / name)
    for name in _CONFIG_FOLDERS:
        if (origin / name).is_dir():
            shutil.copytree(origin / name, destination / name, dirs_exist_ok=True)
    with (origin / "models.yaml").open("r", encoding="utf-8") as stream:
        base = yaml.safe_load(stream) or {}
    with (destination / "models.yaml").open("w", encoding="utf-8") as stream:
        yaml.safe_dump(models_config(overrides, base, new_roles=new_roles), stream, sort_keys=False)
    if (origin / TOPOLOGY_FILE).is_file():
        topology = yaml.safe_load((origin / TOPOLOGY_FILE).read_text(encoding="utf-8")) or {}
        with (destination / TOPOLOGY_FILE).open("w", encoding="utf-8") as stream:
            yaml.safe_dump(topology_config(overrides, topology), stream, sort_keys=False)
    return destination


def topology_config(overrides: Mapping[str, list[SeatOverride]], topology: Mapping[str, Any]) -> dict[str, Any]:
    """``topology`` (``config/topology.yaml``'s data) with each seat pinned to a member of an overridden
    role (``edits.model: <role>/<member>``) re-pinned to the override's first member, the one its role
    runs unless a member is named. A seat naming its role alone, or a member of a role nobody
    overrides, is left as configured: a seat override applies to the configured team, never to the
    config-free default topology."""
    out = dict(topology)
    seats = []
    for spec in topology.get("seats") or []:
        spec = dict(spec)
        edits = dict(spec.get("edits") or {})
        model = edits.get("model")
        role = model.split("/", 1)[0] if isinstance(model, str) and "/" in model else None
        if role in overrides:
            spec["edits"] = {**edits, "model": f"{role}/{overrides[role][0].member()['name']}"}
        seats.append(spec)
    out["seats"] = seats
    return out


@contextmanager
def seated(
    _overrides: Mapping[str, SeatOverride | list[SeatOverride]] | None = None,
    /,
    *,
    config_dir: Path | None = None,
    new_roles: Iterable[str] = (),
    **kwargs: SeatOverride | list[SeatOverride],
) -> Iterator[Path]:
    """Run the block with the named seats overridden, then restore the previous configuration.

    Accepts roles as keyword arguments (``seated(analyst=seat(...))``) or as one mapping, for
    role names that are not identifiers. Yields the configuration directory in use, so a test can
    read back exactly what it configured — the artifact, not the intention.
    """
    requested: dict[str, SeatOverride | list[SeatOverride]] = dict(_overrides or {})
    requested.update(kwargs)
    normalised = {
        role: (list(value) if isinstance(value, list) else [value])
        for role, value in requested.items()
    }
    if not normalised:
        raise ValueError("seated() needs at least one seat override")

    temporary = config_dir is None
    target = Path(config_dir) if config_dir is not None else Path(mkdtemp(prefix="seats-"))
    previous = os.environ.get(CONFIG_DIR_ENV)
    try:
        # Composed with the configuration in force (a session's `--seats`, an enclosing block), so
        # an override replaces only the roles it names.
        write_config_dir(target, normalised, source=current_config_dir(), new_roles=new_roles)
        os.environ[CONFIG_DIR_ENV] = str(target)
        yield target
    finally:
        if previous is None:
            os.environ.pop(CONFIG_DIR_ENV, None)
        else:
            os.environ[CONFIG_DIR_ENV] = previous
        if temporary:
            shutil.rmtree(target, ignore_errors=True)



def coordinator_definition() -> Any:
    """The default topology's coordinating analyst as its seat runs it (step 6a row S): the ``analyst``
    template loaded from the configuration, with the coordinator's seat edits
    (``schemas.topology.COORDINATOR_EDITS``: its summary and the coding pipeline grant), validated as a
    seat edit is."""
    from auto_research.schemas.topology import COORDINATOR_EDITS
    from auto_research.schemas.unit import UnitDefinition
    from auto_research.units.definitions import definition_of

    template = definition_of("analyst").model_dump(mode="json")
    return UnitDefinition.model_validate({**template, **COORDINATOR_EDITS, "model": template["model"]})


def worker_topology(workers: int = 1, *, name: str = "with_workers", keep_models: bool = False) -> Any:
    """The default topology (``schemas.topology.default_topology``) with ``workers`` working analyst seats
    (``analyst_worker_<i>``, the ``analyst`` template) under the coordinator: what a test launches when
    the run needs an executing seat from its start. ``keep_models``: each seat names its definition's
    own model role (the coordinator's the template's), so a unit a test stood in keeps the model it was
    built on (``units.wiring.run_on_seat`` swaps it only for a seat naming another)."""
    from auto_research.schemas.topology import SeatSpec, Topology, default_topology
    from auto_research.units.definitions import definition_of

    base = default_topology()
    seats = (*base.seats, *(SeatSpec(name=f"analyst_worker_{i}", definition="analyst", parent="analyst_lead")
                            for i in range(workers)))
    if keep_models:
        seats = tuple(s.model_copy(update={"edits": {**s.edits, "model": definition_of(s.definition).model}})
                      for s in seats)
    return Topology(name=name, seats=seats)


def stand_in(monkeypatch: Any, **units: Any) -> None:
    """Stand seats of the run in with the given units, by instance name (a duck-typed fake, or a unit a
    test built): ``graph.runtime._seat_unit``, the one place a seat's unit is made, hands them back; every
    other seat is built as the run builds it. A fake that is no unit runs no seat file and is no child of
    the spawn registry."""
    from auto_research.graph import runtime

    real = runtime._seat_unit

    def build(name: str, cls: Any, **kwargs: Any) -> Any:
        return units[name] if name in units else real(name, cls, **kwargs)

    monkeypatch.setattr(runtime, "_seat_unit", build)


def no_call_lead() -> Any:
    """A real coordinating analyst (``AnalystAgent`` on :func:`coordinator_definition`) on a
    :class:`NoCallModel`: a holder of the coding pipeline whose model is never reached."""
    from auto_research.agents.roles import AnalystAgent

    unit = AnalystAgent(model=NoCallModel())
    unit.definition = coordinator_definition()
    unit.prompt = unit._default_prompt()  # as a seat's wiring rebuilds it (``units.wiring.run_on_seat``)
    return unit


__all__ = [
    "NoCallModel",
    "give_backend",
    "no_call_lead",
    "coordinator_definition",
    "stand_in",
    "worker_topology",
    "SEATS_ENV",
    "SeatOverride",
    "configured_seat",
    "env_seat",
    "from_seat",
    "models_config",
    "parse_seats",
    "pinned_parameters",
    "seat",
    "seated",
    "topology_config",
    "write_config_dir",
]


def give_backend(unit: Any, *read: Any) -> Any:
    """``unit`` (a role built by hand, outside ``units.wiring.wire_unit``) given an execution backend whose
    toolkit is not under test, as every team unit holds one (row E1, user ruling 2026-12-04 1): a sandbox
    that runs nothing (``FakeSandbox``), a registry declaring no tool (``DefinitionsOnlyRegistry``), and,
    with ``read``, its opener over those folders (``tests.fixtures.reach.opener_for``: a unit that mints
    hashes its calls' inputs through it). A backend already wired stays. Returns ``unit``."""
    from tests.doubles import DefinitionsOnlyRegistry, FakeSandbox

    if getattr(unit, "sandbox", None) is None:
        unit.sandbox = FakeSandbox()
    if getattr(unit, "registry", None) is None:
        unit.registry = DefinitionsOnlyRegistry()
    if read and getattr(unit, "opener", None) is None:
        from tests.fixtures.reach import opener_for

        unit.opener = opener_for(*read)
    return unit


def holder_source(*, authoring: bool = True, author_budget: int = 3, report_workspace: Any = None,
                  lead: Any = None, wired: bool = False, source: Any = None) -> tuple[Any, Any]:
    """A holder's turn source with its coding pipeline, built as every holder's turn builds it (step 6a
    row S: ``Unit._seat_react`` → ``Pipeline.open_turn``): its execution source (``Unit.execution_source``,
    every team unit's one provider) with the pipeline's tools, the report workspace sharing the chain's
    briefs. A holder wired without a toolkit registry gets one declaring no tool (its toolkit's tools are
    not under test here). ``source``: another provider to hold the pipeline on (a loop test whose
    ``turn_end`` reads a provider's own validator). Returns ``(provider, chain)``. ``authoring=False``: the chain begun disabled
    (no drive tool acts). ``author_budget``: the credits its outcome starts with.

    ``wired=False`` (the default) unsets the chain's ``advance_chain``, so filing ``author_chain``
    only files briefs and opens no link (no coder is built); ``wired=True`` keeps it as production does.
    """
    from auto_research.units.pipeline import TurnChainOutcome

    lead = give_backend(lead if lead is not None else no_call_lead())
    provider = source if source is not None else lead.execution_source(report_workspace=report_workspace)
    chain = lead.pipeline.open_turn(provider, report_workspace, [])
    chain.authoring_enabled = authoring
    chain.outcome = TurnChainOutcome(author_budget=author_budget)
    if not wired:
        chain.advance_chain = None
    return provider, chain
