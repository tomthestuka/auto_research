"""Opt-in LIVE probe: can each demonstration seat actually hold its seat?

    pytest tests/test_live_seat_probe.py --live -s

**Why this exists.** The demonstration seats three members no configuration names — a
``gpt-5.6-terra`` lead, a ``qwen3.8-max`` reviewer and a ``qwen3.7-plus`` worker — and each is one
tier below the incumbent on every independent index. Two things could go wrong, and only one of
them is worth measuring. A model that reasons worse is *the point*: the demonstration exists to
show what the harness does when its models are weaker. A model that cannot receive a figure, or
cannot receive a paper, or cannot drive a tool loop at all, is **broken plumbing wearing the
costume of a weak model**, and it would corrupt three trials before anyone noticed. This separates
those before the batch spends anything.

The 2026-08-20 lesson binds the design: a probe passed while the coder could not execute a single
command, because every *stage* was reachable while one *actor* was hobbled. So each cell names the
capability that seat uses and checks that seat did it — reviewer reads a paper and its figures,
worker calls a tool and opens a figure (the coordinator's seat is `test_live_lead_providers.py`'s, the reviewer's
filing `test_live_blue_reviewer.py`'s reviewer-only cell with `--seats`, since step 6a row LV2).

**Seats arrive through the configuration pointer, not by hand-built handles.** ``tests.seats``
writes a whole configuration directory with ``models.yaml`` overridden and every other file copied
byte for byte, so each role resolves its member through the ordinary production path with the media
guard, key rotation, retry and prompt loading all in front of it. The pinned reasoning effort comes
from the sweep's own roster, so this probes the batch's request rather than a vendor default.

**Assertions stay on our side of the boundary** (CLAUDE.md §10): what the request carried, that a
loop terminated, that a form validates, that a discriminator only the real channel could supply
came back. Answer *quality* is never asserted — every cell lands under ``logs/dev/seat-probe/``
for a human to read.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv
from pydantic import BaseModel

from tests.dev_logs import dev_log_path
from tests.seats import from_seat, seated

pytestmark = pytest.mark.live

load_dotenv()

#: The paper the reviewer must read: the reference the sweep reproduces, with vector figures.
PAPER = Path(
    "/data/fzhou/ar_runtime/ws/fbb93f2600d620b26baa9c71dc5e53d7/runtime/runs/"
    "fbb93f2600d620b26baa9c71dc5e53d7/reviewer/report/papers/nasa_ads_2022Sci...378..650K.pdf"
)

#: Real tool output, 2683 px wide — above Anthropic's many-image dimension threshold, so the media
#: guard is genuinely exercised rather than merely passed by.
FIGURE_SOURCE = Path("/data/fzhou/ar_runtime/test_runtime/runs/8c75990e862ca45993bea6076a92115c")


def _record(cell: str, payload: dict[str, Any]) -> Path:
    path = dev_log_path("seat-probe", cell, ".json")
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(f"\n[seat-probe] {cell} -> {path}")
    return path


def _figures(limit: int = 2) -> list:
    from auto_research.schemas import FigureRef

    paths = sorted(FIGURE_SOURCE.glob("analyst_worker_*/figures/*.png"))[:limit]
    if not paths:
        pytest.skip(f"no real figures under {FIGURE_SOURCE}")
    return [
        FigureRef(
            path=str(path),
            caption=f"{path.stem} (real tool output)",
            mime_type="image/png",
            produced_by="xspec_utils.lib.qu_lag_dcf_plot.qu_lag_dcf_plot",
            created_at=datetime.now(UTC),
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in paths
    ]


def _document():
    from auto_research.schemas import DocumentRef

    if not PAPER.is_file():
        pytest.skip(f"reference paper not on this host: {PAPER}")
    return DocumentRef(
        path=PAPER,
        title="Krawczynski et al. 2022",
        mime_type="application/pdf",
        sha256=hashlib.sha256(PAPER.read_bytes()).hexdigest(),
        created_at=datetime.now(UTC),
    )


def _demo_seats():
    """The demonstration's contrast tree, straight off the sweep roster."""
    from benchmarks.science_bench import arms

    lead, reviewer, workers, _ = arms.DEMO_TREES[1]
    return (
        arms.BY_LEAD[lead],
        arms.BY_REVIEWER[reviewer],
        arms.BY_WORKER_PAIR[workers],
    )


class _Recording:
    """Forwards to a real handle and records what each request carried.

    The attachment checks have to be about the **request**: a test reading only the response cannot
    see a parameter silently dropped. The guard runs below here, so a call that returns at all is
    one the guard accepted.
    """

    def __init__(self, handle: Any) -> None:
        self._handle = handle
        self.config = getattr(handle, "config", None)
        self.role = getattr(handle, "role", "")
        self.requests: list[dict] = []

    async def call(self, messages, **kwargs):
        self.requests.append(
            {
                "images": len(kwargs.get("images") or ()),
                "documents": len(kwargs.get("documents") or ()),
                "messages": len(messages),
                "tools": [t["name"] for t in (kwargs.get("tools") or [])],
                "schema": getattr(kwargs.get("schema"), "__name__", None),
            }
        )
        return await self._handle.call(messages, **kwargs)


# ── cell 1: the reviewer reads a paper and sees its figures ─────────────────────────────


class PaperRead(BaseModel):
    """What a reviewer must be able to recover from a paper it was handed."""

    received_text: bool
    received_images: bool
    image_count: int
    published_polarization_degree: str
    """Exists only in the extracted text."""
    first_figure_chart_type: str
    first_figure_colors: str
    """Exists only in the pixels: the captions never name the colours, and the figure is a vector
    polar plot that yields no embedded raster, so an answer here requires a rendered crop."""
    scientific_critique: str
    """Free text. Recorded for a human, never asserted — this is the ability the seat is chosen
    for and the one thing a test must not grade."""


def test_the_reviewer_seat_receives_a_paper_as_text_and_figures():
    """Alibaba publishes no document channel this project can use, so the reviewer's paper is
    assembled locally into the two channels Anthropic and OpenAI build internally. If that glue is
    broken, four trials review a paper they never read — and it would look like a weak reviewer.
    """
    from auto_research.models import load_registry

    _, reviewer, _ = _demo_seats()
    document = _document()

    with seated(reviewer=from_seat(reviewer)):
        handle = load_registry().resolve("reviewer").handles[0]
        assert handle.config.model == reviewer.model
        recording = _Recording(handle)
        ask = (
            "You are handed one scientific paper. Set received_images true ONLY if actual images "
            "reached you, and received_text true ONLY if extracted prose reached you. Report "
            "image_count. For the FIRST figure give its chart type and the colours of its data "
            "series. Separately quote the published 2-8 keV polarization degree with its "
            "uncertainty exactly as the text gives it. Then give a short scientific critique of "
            "the paper's central measurement. Ground every field in what you actually received, "
            "and say so plainly where something is absent."
        )
        from auto_research.models.types import ModelMessage

        response = asyncio.run(
            recording.call(
                [ModelMessage(role="user", content=ask)],
                schema=PaperRead,
                documents=[document],
            )
        )

    read = PaperRead.model_validate(response.parsed)
    _record(
        "reviewer_paper",
        {"member": reviewer.model, "requests": recording.requests, "read": read.model_dump()},
    )

    assert recording.requests[0]["documents"] == 1, "the document never reached the request"
    # The text channel: a number that exists only in the extracted prose.
    assert "4.0" in read.published_polarization_degree, (
        f"the paper's headline value did not survive into the model's view: "
        f"{read.published_polarization_degree!r}"
    )
    # The image channel: colours no caption names, on a vector figure with no embedded raster.
    assert read.received_images, "the model reports receiving no images"
    colours = read.first_figure_colors.lower()
    assert sum(c in colours for c in ("red", "green", "blue", "orange", "black")) >= 2, (
        f"figure colours not recovered, so the crops did not land: {read.first_figure_colors!r}"
    )
    assert read.scientific_critique.strip(), "no critique returned"


# ── cell 3: the worker calls a real tool and sees a figure ──────────────────────────────
#
# Cells 2 (the lead sustains a cycle from a frozen pair of worker reports with their figures attached)
# and 4 (the reviewer files a rendered report on a handed analysis report) were retired at step 6a row
# LV2 (main's rulings): a coordinator is handed no reports or figure attachments, and the reviewer
# reaches its analysis through its children. Their per-seat questions are asked by
# ``tests/test_live_lead_providers.py`` cell 2 (any member on the coordinator seat) and
# ``tests/test_live_blue_reviewer.py``'s reviewer-only cell run with ``--seats reviewer=<member>``.


def _request_images(messages: Any, kwargs: dict) -> int:
    """How many images a request carried: attached to the call, on a message, or on a tool result (a
    figure ``view_receipt`` opened)."""
    count = len(kwargs.get("images") or ())
    for message in messages:
        count += len(getattr(message, "figures", None) or ())
        count += sum(len(getattr(part, "figures", None) or ()) for part in getattr(message, "results", None) or ())
    return count


def test_the_worker_seat_drives_a_tool_loop_and_sees_a_figure(tmp_path, monkeypatch):
    """The smallest member of the tree, in the seat that does the reduction and reads the plots.

    ``qwen3.7-plus`` has no current independent agentic benchmark, so whether it sustains a ReAct
    loop with the real toolkit catalogue resident is unmeasured — and that is exactly the failure
    that would read as a weak worker rather than as an unusable one. Alibaba has no provider-side
    tool search, so its whole catalogue is resident, which is a stated difference from the
    incumbent pair rather than a defect.

    Production's own wiring (step 6a row LV2): a working analyst seat under the configured coordinator
    on production's run path (``tests/live_team.py``: the launch with the real store, ``wire_seats``,
    the run's teardown), over a fresh clone of the configured toolkit, the ``analyst`` role seated on
    the demonstration's worker (``live_team.toolkit_run(seats=)``), its turn its parent's brief
    (``live_team.child_turn``, the coordinator held in its turn, never called). A previous round's plot
    reaches it the way a figure reaches any unit since step 6a: a receipt its brief names, which it opens
    with ``view_receipt``.
    """
    from auto_research.agents.react import EDIT_REPORT_TOOL, TURN_END_TOOL
    from auto_research.models.types import ModelHandle
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import CURRENT_INSTANCE
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import run_dir
    from tests import live_team

    _, _, pair = _demo_seats()
    worker_seat = next(m for m in pair.members if m.provider == "dashscope")
    (figure,) = _figures(limit=1)
    worker = "analyst_worker_0"
    run, _toolkit = live_team.toolkit_run(monkeypatch, "seat_probe_worker", seats={"analyst": from_seat(worker_seat)})
    run.ledger = dev_log_path("seat-probe", "worker_ledger", ".jsonl")
    monitor = RunMonitor(chatter=10, jsonl_path=run.ledger, run_id=run.run_id)
    requests: list[dict] = []
    real_call = ModelHandle.call

    async def recorded(self, messages, **kwargs):
        # What each of the worker's requests carried: the attachment checks are about the request, and
        # a test reading only the response cannot see a parameter silently dropped.
        if CURRENT_INSTANCE.get() == worker:
            requests.append({"images": _request_images(messages, kwargs), "model": self.config.model,
                             "tools": [t["name"] for t in (kwargs.get("tools") or [])],
                             "schema": getattr(kwargs.get("schema"), "__name__", None)})
        return await real_call(self, messages, **kwargs)

    monkeypatch.setattr(ModelHandle, "call", recorded)

    async def step(team):
        store = ReceiptStore.for_run(run_dir(run.run_id))
        plot = store.mint(source=live_team.COORDINATOR, kind="figure", produced_by=figure.produced_by,
                          path=Path(figure.path), caption=figure.caption, mime_type=figure.mime_type)
        brief = (
            "Before any reduction, inventory what is available: list the IXPE observations the data store "
            "holds, and state which tool you would call to produce a 2-8 keV polarization cube and what "
            f"arguments it takes. Then open the figure {plot.handle} from a previous round with view_receipt "
            "and say what it plots. Use your tools to answer from what the store and the toolkit hold, and "
            "report honestly if a capability is missing."
        )
        return await live_team.child_turn(team, live_team.COORDINATOR, worker, brief)

    report = live_team.drive(run, monitor, live_team.coordinator_team(
        run, name="seat_probe_worker", workers=(live_team.analyst_seat(worker, live_team.COORDINATOR),)), step)

    _record(
        "worker_loop",
        {
            "member": worker_seat.model,
            "requests": requests,
            "status": report.status,
            "summary": report.summary,
            "findings": report.findings,
            "tools_declared": requests[0]["tools"] if requests else [],
            "cost_usd": live_team.cost_usd(monitor),
        },
    )

    assert requests and {r["model"] for r in requests} == {worker_seat.model}, (
        f"the worker did not run on the seated member {worker_seat.model}: {requests[:1]}")
    # Per-actor capability, not stage coverage: this seat must have called a tool.
    assert len(requests) >= 2, "the worker answered from the seed turn without calling a single tool"
    assert requests[0]["tools"], "no tools were declared to the worker"
    assert any(request["images"] for request in requests), (
        "no request carried the previous round's figure, so this seat would judge plots blind"
    )
    assert report.status in ("succeeded", "failed")  # F9: agent-declared, two values
    assert report.summary.strip(), "the worker produced no report body"

    # ── F5c/F5d/F9, added 2026-09-09 ────────────────────────────────────────
    #
    # `turn_end` must be OFFERED (F5c): it is how a worker's loop ends now, and a loop with no
    # terminal tool has no way to finish except by falling silent.
    assert TURN_END_TOOL in requests[0]["tools"], (
        f"turn_end was not declared to the worker; it had {requests[0]['tools']}"
    )
    assert EDIT_REPORT_TOOL in requests[0]["tools"]

    # **NO REQUEST CARRIED AN OUTPUT SCHEMA** — the F5d assertion. The deleted fallback compose was a
    # structured call, so a schema on any request means the harness composed a report on the model's
    # behalf (the path that killed slot 5 with four invented `placeholder_*` digests).
    schemas = [r["schema"] for r in requests if r["schema"]]
    assert not schemas, f"a report was composed on the model's behalf via schema(s) {schemas}"

    # `child_turn` returns only a report filed through an accepted `turn_end` (nothing writes one for
    # the model); whether the work succeeded is recorded, and an honest failure still says why.
    _record("worker_turn_end", {
        "member": worker_seat.model,
        "turn_end_declared": TURN_END_TOOL in requests[0]["tools"],
        "status": report.status,
        "summary_chars": len(report.summary or ""),
        "figures_cited": len(report.figures or []),
        "requests": len(requests),
    })
    if report.status == "failed" and not (report.figures or []):
        assert report.summary.strip(), "an honest failure must still say what blocked it"
