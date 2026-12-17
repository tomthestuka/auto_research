"""Per-run counters, computed from the run's ledger rows alone (and its receipt store, for boxes).

What a team spent and what it delivered, so runs of different team shapes compare (a fixed team, a
team that spawns and asks, a team with an overseer): spawns, jobs, channel texts, waits, tokens and
cost per instance and per subtree, the reports accepted and the citations they hold by box, and the
cost of each accepted evidence citation; the roots' subtrees (``roots``), the overseer's own spend (its
instance line: it reviews the team's spawns and is no root of its tree, row ON) and the spend outside every
unit (``unattributed``) sum to the run's total. A verdict on work (:data:`VERDICT_CLASSES`) is no result
report: it is counted in no report figure (main's ruling D1, row ON). :func:`run_metrics` is a pure function over ledger rows
(``read_rows``); the run records it at its end as one ``run.metrics`` line (``graph.runtime``), ``/status`` shows it, and ``python -m auto_research.monitor
metrics <ledger dir>`` computes it for any past ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

#: The ledger line holding a run's counters (team ``run``, level 1), written once at the run's end.
METRICS_EVENT = "run.metrics"

#: The report classes that judge work and are no work themselves: the overseer's verdict on a spawn and the
#: co-lead's on a submission (``agents.report_jobs``). No report figure counts them (main's ruling D1).
VERDICT_CLASSES = frozenset({"overseer_verdict", "verdict"})
#: The definition of the run's overseer (``units.overseer``): an instance with its own spend, no root.
OVERSEER_DEFINITION = "overseer"

#: The token classes a ``cost.call`` line carries, summed per instance.
TOKEN_CLASSES = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")
#: The boxes a value citation is counted in: the four (``provenance.boxes.Box``), ``none`` (a value or
#: quote given no box: a flagged receipt, a receipt that is no evidence), ``unknown`` (no receipt store
#: to decide by), ``error`` (``box_of`` raised; named in ``citation_errors``); ``whole`` counts
#: whole-receipt citations, which hold no value.
BOXES = ("evidence", "choice", "fixed", "paper", "none", "unknown", "error", "whole")
#: Who a text is from or to.
HUMAN, CODER, UNIT = "human", "coder", "unit"
#: The launch ping's asker (``hitl.router.PREFLIGHT``, spelled here: this module imports no ``hitl``; a test
#: pins them equal): its question and answer count toward no message.
PREFLIGHT = "preflight"
#: The prefix of a ``wait_for_reply`` result that waited (an interrupted call's answer has none).
_WAITED = "[waited "


def _time(value: Any) -> datetime | None:
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _json(value: Any) -> Any:
    import json

    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _tokens() -> dict[str, int]:
    return dict.fromkeys(TOKEN_CLASSES, 0)


def _spend() -> dict[str, Any]:
    return {"cost_usd": 0.0, "calls": 0, "tokens": _tokens(), "by_model_role": {}}


def _add_spend(into: dict[str, Any], role: str, cost: float, tokens: Mapping[str, int]) -> None:
    into["cost_usd"] += cost
    into["calls"] += 1
    into["by_model_role"][role] = into["by_model_role"].get(role, 0.0) + cost
    for name in TOKEN_CLASSES:
        into["tokens"][name] += int(tokens.get(name, 0) or 0)


def _template(definition: str | None) -> tuple[str | None, str | None]:
    """A definition template's report kind and receipt source (``units.definitions``): the fallback
    for a ledger written before ``turn.accepted`` named its class."""
    if not definition:
        return None, None
    try:
        from auto_research.units.definitions import definition_of

        found = definition_of(definition)
    except Exception:  # noqa: BLE001 — a definition no longer configured: its class stays unknown
        return None, None
    return found.report, found.source


def _report_model(class_name: str) -> Any:
    from auto_research.schemas import AnswerReport
    from auto_research.units.definitions import REPORTS

    if class_name == "answer":
        return AnswerReport
    kind = REPORTS.get(class_name)
    return kind.model if kind is not None else None


def _parsed(report: Mapping[str, Any], class_name: str) -> Any:
    """``report`` as its class's model, or ``None`` when it does not read as one."""
    model = _report_model(class_name)
    if model is None:
        return None
    try:  # a field the class no longer holds (a brief a ledger before format 2 kept in it) is no claim
        return model.model_validate({k: v for k, v in report.items() if k in model.model_fields})
    except Exception:  # noqa: BLE001 — a report an older schema wrote: counted, its citations not
        return None


def _citations(parsed: Any, own_source: str | None, receipts: Any,
               errors: list[str]) -> list[tuple[str, tuple[str, str | None, str | None]]]:
    """Each citation in ``parsed``'s claim texts (``agents.roles.claim_texts``, the fields the checks
    read) as ``(box, (handle, pointer, quote))``; a citation ``box_of`` raised on is ``error``, its
    exception kept in ``errors``."""
    from auto_research.agents.roles import claim_texts
    from auto_research.provenance import parse_bindings

    texts, _named = claim_texts(parsed, own_source=own_source)
    return [(_box(binding, receipts, errors), (binding.handle, binding.pointer, binding.quote))
            for text in texts for binding in parse_bindings(text or "", own_source=own_source)]


def _box(binding: Any, receipts: Any, errors: list[str]) -> str:
    if binding.pointer is None and binding.quote is None:
        return "whole"
    if receipts is None:
        return "unknown"
    from auto_research.provenance.boxes import box_of

    try:
        decided = box_of(receipts, binding).box
    except Exception as exc:  # noqa: BLE001 — counted apart and named, never read as a box
        errors.append(f"{binding.handle}: {exc!r}")
        return "error"
    return str(decided) if decided is not None else "none"


def _kind(name: Any) -> str:
    return HUMAN if name == HUMAN else CODER if name == CODER else UNIT


def run_metrics(rows: Iterable[Mapping[str, Any]], *, receipts: Any = None,
                template: Callable[[str | None], tuple[str | None, str | None]] = _template) -> dict[str, Any]:
    """The run's counters from its ledger ``rows`` (dicts, any order; read once). ``receipts``: the run's
    receipt store, which decides each cited value's box (``provenance.boxes.box_of``); without it value
    citations count as ``unknown``. ``template``: a definition's report kind and source, the fallback
    for a ledger whose ``turn.accepted`` lines name no class (counted in ``classes_from_template``)."""
    rows = sorted((dict(r) for r in rows), key=lambda r: r.get("sequence") or 0)

    instances: dict[str, dict[str, Any]] = {}
    sources: dict[str, str] = {}
    calls: dict[str, set[tuple[str, str]]] = {"spawn": set(), "ask": set()}
    spawn = {"refused": {}, "not_started": set(), "started": set(), "outcome": {}}
    rebriefs_refused: dict[str, int] = {}
    jobs = {"asked": set(), "refused": {}, "outcome": {}}
    messages: dict[str, int] = {}
    waits: dict[tuple[str, str], datetime | None] = {}
    idle_s = 0.0
    cost_rows: list[dict[str, Any]] = []
    accepted_class: dict[str, str | None] = {}
    accepted_turns: set[str] = set()
    results: dict[tuple[str, str], dict[str, Any]] = {}
    saved: dict[tuple[str, str], dict[str, Any]] = {}

    def message(sender: str, receiver: str) -> None:
        key = f"{sender}->{receiver}"
        messages[key] = messages.get(key, 0) + 1

    for row in rows:
        event = str(row.get("event") or "")
        data = row.get("data") if isinstance(row.get("data"), Mapping) else {}
        actor = str(row.get("actor") or "")
        if event == "unit.spawn":
            name = actor or str(data.get("instance") or "")
            instances.setdefault(name, {"definition": data.get("definition"), "parent": data.get("parent")})
        elif event.endswith(".tool_call") and data.get("tool") in calls:
            calls[data["tool"]].add((actor, str(data.get("tool_call_id") or row.get("sequence"))))
        elif event.endswith(".tool_call") and data.get("tool") == "wait_for_reply":
            waits.setdefault((actor, str(data.get("tool_call_id"))), _time(row.get("created_at")))
        elif event.endswith(".tool_result") and data.get("tool") == "wait_for_reply":
            started = waits.get((actor, str(data.get("tool_call_id"))))
            ended = _time(row.get("created_at"))
            if started is not None and ended is not None and str(data.get("text") or "").startswith(_WAITED):
                idle_s += max(0.0, (ended - started).total_seconds())
        elif event == "spawn.refused":
            rule = str(data.get("rule") or "?")
            spawn["refused"][rule] = spawn["refused"].get(rule, 0) + 1
        elif event == "rebrief.refused":
            rule = str(data.get("rule") or "?")
            rebriefs_refused[rule] = rebriefs_refused.get(rule, 0) + 1
        elif event == "spawn.failed" and "definition" in data:  # wired, then failed to start
            spawn["not_started"].add(str(data.get("instance") or actor))
        elif event == "spawn.task":
            spawn["started"].add(str(data.get("instance") or actor))
            if data.get("source"):
                sources[str(data.get("instance") or actor)] = str(data["source"])
        elif event == "spawn.report":
            spawn["outcome"][str(data.get("instance") or actor)] = "filed" if data.get("filed") else "failed"
        elif event == "job.task":
            jobs["asked"].add(str(data.get("job")))
        elif event == "job.refused":
            rule = str(data.get("rule") or "?")
            jobs["refused"][rule] = jobs["refused"].get(rule, 0) + 1
        elif event == "job.answer":
            jobs["outcome"][str(data.get("job"))] = "answered" if data.get("filed") else "failed"
        elif event == "channel.message" and data.get("from") != PREFLIGHT:  # the launch ping is no unit's
            receiver = CODER if data.get("route") == "coder" else _kind(data.get("to"))
            message(_kind(data.get("from")), receiver)
        elif event == "channel.reply" and actor != PREFLIGHT:  # the human's answer to a seat or the coder
            message(HUMAN, _kind(actor))
        elif event == "coder.ask_human":
            message(CODER, HUMAN)
        elif (event == "hitl.command.reply" and data.get("command") in ("steer", "announce")
              and data.get("accepted")):
            message(HUMAN, UNIT)
        elif event == "coder.ask_lead":
            message(CODER, UNIT)
        elif event == "cost.call":
            cost_rows.append(data)
        elif event.endswith(".turn.accepted"):
            turn = str(data.get("turn") or "")
            accepted_turns.add(turn)
            if data.get("class") or turn not in accepted_class:
                accepted_class[turn] = data.get("class")
        elif event.endswith(".report.saved"):
            saved[(str(data.get("turn") or ""), str(data.get("target") or ""))] = data
        elif event == "unit.turn.result" and data.get("outcome") == "filed":
            results[(actor, str(data.get("turn") or ""))] = data

    # -- spend, per instance and per subtree --------------------------------------------------------
    total = _spend()
    unattributed: dict[str, dict[str, Any]] = {}
    by_instance: dict[str, dict[str, Any]] = {}
    by_role_alone: dict[str, list[str]] = {}
    for name, entry in instances.items():
        by_role_alone.setdefault(str(entry.get("definition")), []).append(name)
    attributed_by_role = 0
    # A ledger written since cost.call named its instance leaves unstamped spend unattributed; only one
    # from before the stamp gives a role run by one instance to that instance.
    stamped = any(data.get("instance") for data in cost_rows)
    subscription = 0.0  # of the total, what a vendor's login was billed (row AUTH: ``cost.call`` ``billed``)
    for data in cost_rows:
        role = str(data.get("role") or "?")
        cost = float(data.get("total_cost_usd", 0.0) or 0.0)
        _add_spend(total, role, cost, data)
        if data.get("billed") == "subscription":
            subscription += cost
        instance = data.get("instance")
        if not instance and not stamped:  # a role run by one instance is that instance's
            alone = by_role_alone.get(role, [])
            if len(alone) == 1:
                instance, attributed_by_role = alone[0], attributed_by_role + 1
        if instance:
            _add_spend(by_instance.setdefault(str(instance), _spend()), role, cost, data)
        else:
            _add_spend(unattributed.setdefault(role, _spend()), role, cost, data)

    children: dict[str, list[str]] = {}
    for name, entry in instances.items():
        if entry.get("parent"):
            children.setdefault(str(entry["parent"]), []).append(name)
    names = list(dict.fromkeys([*instances, *by_instance]))

    def subtree(name: str, seen: frozenset[str] = frozenset()) -> dict[str, Any]:
        out = _spend()
        own = by_instance.get(name)
        for part in ([own] if own else []) + [subtree(c, seen | {name}) for c in children.get(name, ())
                                               if c not in seen]:
            out["cost_usd"] += part["cost_usd"]
            out["calls"] += part["calls"]
            for role, cost in part["by_model_role"].items():
                out["by_model_role"][role] = out["by_model_role"].get(role, 0.0) + cost
            for token in TOKEN_CLASSES:
                out["tokens"][token] += part["tokens"][token]
        return out

    instance_table = {}
    for name in names:
        entry = instances.get(name, {})
        own = by_instance.get(name, _spend())
        tree = subtree(name)
        instance_table[name] = {
            "definition": entry.get("definition"), "parent": entry.get("parent"),
            "cost_usd": own["cost_usd"], "calls": own["calls"], "tokens": own["tokens"],
            "by_model_role": own["by_model_role"], "subtree_cost_usd": tree["cost_usd"], "subtree_tokens": tree["tokens"],
        }
    # The tree's roots (row 6a A): each starting unit, and an instance whose parent the ledger does not
    # hold, but the overseer (row ON: it reviews the tree, it is not one); their subtrees, the overseer's
    # own spend and the unattributed spend sum to the run's total.
    held = set(names)
    roots = {name: instance_table[name]["subtree_cost_usd"] for name in names
             if (not instance_table[name]["parent"] or instance_table[name]["parent"] not in held)
             and instance_table[name]["definition"] != OVERSEER_DEFINITION}

    # -- accepted reports and their citations --------------------------------------------------------
    reports: dict[str, int] = {}
    report_status: dict[str, dict[str, int]] = {}
    briefs: dict[str, int] = {}
    boxes = dict.fromkeys(BOXES, 0)
    distinct: dict[str, set[tuple[str, str | None, str | None]]] = {box: set() for box in BOXES}
    errors: list[str] = []
    from_template = unreadable = 0
    for (actor, turn), data in results.items():
        class_name = accepted_class.get(turn)
        definition = instances.get(actor, {}).get("definition")
        kind, source = template(definition)
        if not class_name:
            class_name = "answer" if data.get("entry") == "_answer_job" else kind
            from_template += 1
        class_name = class_name or "unknown"
        if class_name in VERDICT_CLASSES:
            continue  # a verdict on work is no result report (main's ruling D1, row ON)
        reports[class_name] = reports.get(class_name, 0) + 1
        result = _json(data.get("result"))
        report = result.get("report") if isinstance(result, Mapping) else None
        own_source = sources.get(actor) or source or actor
        parsed = _parsed(report, class_name) if isinstance(report, Mapping) else None
        status = str(getattr(parsed, "status", None) or (report or {}).get("status") or "?")
        held = report_status.setdefault(class_name, {})
        held[status] = held.get(status, 0) + 1
        if parsed is None:
            unreadable += 1
            continue
        for box, key in _citations(parsed, own_source, receipts, errors):
            boxes[box] += 1
            distinct[box].add(key)
    last: dict[tuple[str, str], dict[str, Any]] = {}
    for (turn, target), data in saved.items():
        if turn in accepted_turns and target != "result":
            last[(turn, target)] = data
    for (_turn, target), data in last.items():
        if data.get("withdrawn"):
            continue
        from auto_research.agents.report_jobs import brief_class

        name = brief_class(target)
        briefs[name] = briefs.get(name, 0) + 1

    started = spawn["started"]
    outcomes = list(spawn["outcome"].values())
    job_outcomes = list(jobs["outcome"].values())
    result_count = sum(reports.values())
    evidence = len(distinct["evidence"])
    return {
        "spawns": {
            "requested": len(calls["spawn"]),
            "refused": dict(sorted(spawn["refused"].items())),
            "not_started": len(spawn["not_started"] - started),
            "started": len(started),
            "filed": outcomes.count("filed"),
            "failed": outcomes.count("failed"),
            "open": len(started - set(spawn["outcome"])),
            # Calls answered before the run's spawn registry recorded anything (an empty brief, a call
            # the door refused): requested, and none of the outcomes above.
            "not_sent": max(0, len(calls["spawn"]) - sum(spawn["refused"].values())
                            - len(spawn["not_started"] - started) - len(started)),
        },
        # Re-briefs a parent's call was refused, by rule (row 6a A); the handed ones are spawn.task lines.
        "rebriefs": {"refused": dict(sorted(rebriefs_refused.items()))},
        "jobs": {
            "requested": len(calls["ask"]),
            "asked": len(jobs["asked"]),
            "refused": dict(sorted(jobs["refused"].items())),
            "answered": job_outcomes.count("answered"),
            "failed": job_outcomes.count("failed"),
            "open": len(jobs["asked"] - set(jobs["outcome"])),
            "not_sent": max(0, len(calls["ask"]) - len(jobs["asked"]) - sum(jobs["refused"].values())),
        },
        "messages": dict(sorted(messages.items())),
        "waits": {"calls": len(waits), "idle_s": round(idle_s, 3)},
        "cost_usd": total["cost_usd"],
        # Of ``cost_usd``, the list-price dollars of requests billed to a subscription (an official
        # harness on its vendor's login, row AUTH; main's ruling R9): not paid per request.
        "subscription_usd": subscription,
        "llm_calls": total["calls"],
        "tokens": total["tokens"],
        "instances": instance_table,
        "roots": roots,
        "unattributed": unattributed,
        "attributed_by_role": attributed_by_role,
        "reports": dict(sorted(reports.items())),
        "report_status": {k: dict(sorted(v.items())) for k, v in sorted(report_status.items())},
        "briefs": dict(sorted(briefs.items())),
        "classes_from_template": from_template,
        "reports_unread": unreadable,
        "citations": boxes,
        "distinct_citations": {box: len(keys) for box, keys in distinct.items()},
        "citation_errors": errors[:5],
        "cost_per_evidence_citation": total["cost_usd"] / evidence if evidence else None,
        "cost_per_result_report": total["cost_usd"] / result_count if result_count else None,
    }


# -- reading a ledger ------------------------------------------------------------------------------

def ledger_file(path: str | Path) -> Path:
    """The ledger a path names: a JSONL file itself, or a ledger folder's ``monitor.jsonl``."""
    path = Path(path)
    return path / "monitor.jsonl" if path.is_dir() else path


def open_receipts(root: str | Path | None) -> Any:
    """The receipt store at ``root`` (a ledger folder's ``receipts``), or ``None`` when absent: the
    run's own store when this process holds it (``ReceiptStore.for_run``), else a read-only one, which
    writes nothing, so a shell reading a live run's ledger never cuts a line the run is writing."""
    if root is None or not (Path(root) / "receipts.jsonl").is_file():
        return None
    from auto_research.provenance import ReceiptStore

    return ReceiptStore.at(Path(root), read_only=True)


def run_receipts(run_id: str | None) -> Any:
    """The receipt store of run ``run_id`` as the run holds it (``ReceiptStore.for_run``), for a reader
    inside the run's process (its end, ``/status``); ``None`` without a run id."""
    if not run_id:
        return None
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir

    return ReceiptStore.for_run(run_dir(run_id))


def ledger_metrics(path: str | Path, *, receipts: str | Path | None = None, store: Any = None) -> dict[str, Any]:
    """:func:`run_metrics` over the ledger ``path`` names (:func:`ledger_file`), boxes decided by
    ``store`` when given, else by the receipt store at ``receipts`` (default: ``receipts`` beside the
    ledger, :func:`open_receipts`)."""
    from auto_research.monitor.events import read_rows

    ledger = ledger_file(path)
    problem = None
    if store is None:
        try:
            store = open_receipts(receipts if receipts is not None else ledger.parent / "receipts")
        except Exception as exc:  # noqa: BLE001 — a store an older schema wrote: boxes unknown, said why
            problem = f"the receipt store did not load ({type(exc).__name__}: {exc})"
    found = run_metrics(read_rows(ledger), receipts=store)
    if problem is not None:
        found["receipts_error"] = problem
    return found


def recorded_metrics(path: str | Path | None) -> dict[str, Any] | None:
    """The last ``run.metrics`` payload the ledger at ``path`` holds, else ``None``."""
    if path is None:
        return None
    from auto_research.monitor.events import read_rows

    found = None
    for row in read_rows(ledger_file(path), needles=(f'"{METRICS_EVENT}"',)):
        if row.get("event") == METRICS_EVENT and isinstance(row.get("data"), Mapping):
            found = dict(row["data"])
    return found


# -- rendering -------------------------------------------------------------------------------------

def _counts(values: Mapping[str, Any]) -> str:
    return ", ".join(f"{k} {v}" for k, v in values.items() if v) or "none"


def _usd(value: Any) -> str:
    return "-" if value is None else f"${float(value):.4f}"


def render_metrics(metrics: Mapping[str, Any]) -> str:
    """The counters as a plain-text block (``/status``, the CLI)."""
    spawns, jobs, waits = metrics.get("spawns", {}), metrics.get("jobs", {}), metrics.get("waits", {})
    tokens = metrics.get("tokens", {})
    lines = [
        "RUN METRICS",
        f"  spawns     requested {spawns.get('requested', 0)} · started {spawns.get('started', 0)} · "
        f"not started {spawns.get('not_started', 0)} · filed {spawns.get('filed', 0)} · failed "
        f"{spawns.get('failed', 0)} · open {spawns.get('open', 0)} · not sent {spawns.get('not_sent', 0)} · "
        f"refused {_counts(spawns.get('refused', {}))}",
        f"  rebriefs   refused {_counts((metrics.get('rebriefs') or {}).get('refused', {}))}",
        f"  jobs      requested {jobs.get('requested', 0)} · asked {jobs.get('asked', 0)} · answered "
        f"{jobs.get('answered', 0)} · failed {jobs.get('failed', 0)} · open {jobs.get('open', 0)} · "
        f"not sent {jobs.get('not_sent', 0)} · refused {_counts(jobs.get('refused', {}))}",
        f"  messages   {_counts(metrics.get('messages', {}))}",
        f"  waits      {waits.get('calls', 0)} wait_for_reply call(s), {waits.get('idle_s', 0):.0f}s idle",
        f"  spend      {_usd(metrics.get('cost_usd'))} over {metrics.get('llm_calls', 0)} call(s), of which billed "
        f"to a subscription {_usd(metrics.get('subscription_usd', 0.0))}; tokens "
        f"in {tokens.get('input_tokens', 0)} · out {tokens.get('output_tokens', 0)} · cache read "
        f"{tokens.get('cache_read_tokens', 0)} · cache write {tokens.get('cache_write_tokens', 0)}",
    ]
    for name, entry in (metrics.get("instances") or {}).items():
        lines.append(f"    {name} ({entry.get('definition') or '?'}): {_usd(entry.get('cost_usd'))}, "
                     f"subtree {_usd(entry.get('subtree_cost_usd'))}")
    for role, entry in (metrics.get("unattributed") or {}).items():
        lines.append(f"    unattributed {role}: {_usd(entry.get('cost_usd'))}")
    if metrics.get("roots"):
        outside = sum(float(e.get("cost_usd", 0.0)) for e in (metrics.get("unattributed") or {}).values())
        lines.append("  subtrees   " + " · ".join(f"{name} {_usd(cost)}" for name, cost in metrics["roots"].items())
                     + f" · outside any unit {_usd(outside)}")
    if metrics.get("attributed_by_role"):
        lines.append(f"    {metrics['attributed_by_role']} call(s) from before the instance stamp, given to "
                     "the one instance running their role")
    template, unread = metrics.get("classes_from_template", 0), metrics.get("reports_unread", 0)
    statuses = "; ".join(f"{name}: {_counts(held)}" for name, held in (metrics.get("report_status") or {}).items())
    lines += [
        f"  reports    {_counts(metrics.get('reports', {}))}"
        + (f" ({template} class(es) from the definition templates)" if template else "")
        + (f" ({unread} not readable, their citations not counted)" if unread else ""),
        f"  status     {statuses or 'none'}",
        f"  briefs     {_counts(metrics.get('briefs', {}))}",
        f"  citations  {_counts(metrics.get('citations', {}))}",
        f"  distinct   {_counts(metrics.get('distinct_citations', {}))}",
        f"  per distinct evidence citation {_usd(metrics.get('cost_per_evidence_citation'))} · per result report "
        f"{_usd(metrics.get('cost_per_result_report'))}",
    ]
    for error in metrics.get("citation_errors") or ():
        lines.append(f"  box error  {error}")
    if metrics.get("receipts_error"):
        lines.append(f"  receipts   {metrics['receipts_error']}; value citations count as unknown")
    return "\n".join(lines) + "\n"


__all__ = ["BOXES", "METRICS_EVENT", "TOKEN_CLASSES", "ledger_file", "ledger_metrics", "open_receipts",
           "recorded_metrics", "render_metrics", "run_metrics", "run_receipts"]
