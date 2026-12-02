"""The image budget (B4 at the turn boundary, rulings B3/B6/B8) and the provider ceilings behind it.
No LLM, no network: driven through the real ``AgentRole._react_loop`` with a recording model."""

from __future__ import annotations

import asyncio
import hashlib
import math
from datetime import UTC, datetime

from auto_research.agents import history, images
from auto_research.agents.react import ToolOutcome
from auto_research.agents.roles import AnalystAgent
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall, ToolResultMessage
from auto_research.monitor import RunMonitor
from auto_research.provenance.store import ReceiptStore
from auto_research.schemas import FigureRef
from tests.vendor_wire import over_the_wire

W, H = 1400, 1000
PER_IMAGE = math.ceil(W / 28) * math.ceil(H / 28)  # 50 x 36 = 1800 tokens


def _png(path, shade):
    from PIL import Image

    Image.new("RGB", (W, H), (shade % 256, 40, 90)).save(path)
    return path


class _Plotter:
    """`plot` returns three new figures per call, each minted as a figure receipt."""

    def __init__(self, tmp_path, store, catalog, per_call=3):
        self.tmp_path, self.store, self.catalog, self.per_call = tmp_path, store, catalog, per_call
        self.n = 0

    def tool_definitions(self):
        return [{"name": n, "description": n, "input_schema": {"type": "object"}}
                for n in ("plot", "turn_end")]

    async def execute(self, name, args):
        if name == "turn_end":
            return ToolOutcome(text="accepted")
        figures = []
        for _ in range(self.per_call):
            self.n += 1
            path = _png(self.tmp_path / f"fig{self.n}.png", self.n * 7)
            receipt = self.store.mint(source="analyst_worker_0", kind="figure",
                                      produced_by="plot", path=path,
                                      caption=f"plot {self.n}", mime_type="image/png")
            figure = FigureRef(path=path, caption=f"plot {self.n}", mime_type="image/png",
                               produced_by="plot", created_at=datetime.now(UTC),
                               sha256=receipt.sha256)
            self.catalog.append(figure)
            figures.append(figure)
        return ToolOutcome(text=f"plotted {len(figures)}", figures=figures)

    def provider(self):
        """A production read-only provider carrying ``plot`` (its turn_end composed by the loop's
        report surface, B1)."""
        from auto_research.agents.react import ReadOnlyToolProvider

        definition = {"name": "plot", "description": "plot",
                      "input_schema": {"type": "object", "properties": {}}}
        return ReadOnlyToolProvider(roots=[self.tmp_path], include_text_search=False,
                                    include_open_paper=False, turn_end_validator=lambda: [],
                                    extra_tools=[(definition, lambda args: self.execute("plot", args))])


class _Recorder:
    def __init__(self, calls):
        self.script = [ModelResponse(tool_calls=[ToolCall(id=f"p{i}", name="plot")])
                       for i in range(calls)]
        self.script.append(ModelResponse(tool_calls=[ToolCall(id="end", name="turn_end")]))
        self.sent: list[tuple[list, list]] = []

    async def call(self, messages, *, images=(), **kwargs):
        self.sent.append((list(messages), list(images)))
        return self.script.pop(0)


def _run(tmp_path, calls, per_call=3, peer=()):
    store = ReceiptStore.for_run(tmp_path / "run")
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    model = _Recorder(calls)
    worker = AnalystAgent(model=model, prompt="w", monitor=monitor)
    worker.agent_key = "analyst_worker_0"
    worker.receipts = store
    tools = _Plotter(tmp_path, store, worker._figure_catalog["self"], per_call).provider()
    asyncio.run(worker._react_loop(
        seed_messages=[ModelMessage(role="user", content="plot")], tools=tools,
        action="analyze", cap=calls + 2, terminal_tools=frozenset({"turn_end"}),
        images=list(peer),
    ))
    return model, monitor, store


def _parts(messages):
    return [p for m in messages if isinstance(m, ToolResultMessage) for p in m.results
            if p.name == "plot"]


def test_within_a_turn_every_figure_rides_every_later_call(tmp_path):
    """Ruling B6: within a turn the conversation only grows at its end, so nothing is evicted
    mid-turn; each call sends every figure set so far, unchanged."""
    model, monitor, store = _run(tmp_path, calls=20)  # 20 sets x 3 = 60 images
    for k, (messages, _) in enumerate(model.sent):
        parts = _parts(messages)
        assert len(parts) == k and all(len(p.figures) == 3 for p in parts)
    rebuilt = list(history.turns_for(monitor.jsonl_path, "analyst_worker_0").values())[0]
    assert len(rebuilt.calls) == len(model.sent)


def test_at_the_boundary_the_newest_sets_within_the_budget_ride_the_transcript(tmp_path):
    """60 images in one turn: the next turn's transcript carries the newest whole sets, at most
    20k image tokens once the 40k budget is passed (ruling B8), the rest named by handle."""
    model, monitor, store = _run(tmp_path, calls=20)
    turn = list(history.turns_for(monitor.jsonl_path, "analyst_worker_0").values())[0]
    sets = history.turn_figure_sets(turn.messages)
    kept = images.keep_newest(sets)
    per_set = 3 * PER_IMAGE
    assert len(kept) % 3 == 0 and len(kept) // 3 * per_set <= images.IMAGE_LOW_WATER_TOKENS
    assert kept == [f for s_ in sets[-len(kept) // 3:] for f in s_], "the newest, whole"
    text = history.transcript(turn.messages, turn.handles.get("figures", {}))
    assert text.count("view_receipt shows each again") == 20, "every set named by handle"


def test_an_image_costs_what_the_provider_processes(tmp_path):
    fig = _png(tmp_path / "a.png", 1)
    assert images.image_tokens(fig) == PER_IMAGE
    assert images.image_tokens(tmp_path / "missing.png") == images.UNREADABLE_IMAGE_TOKENS
    from PIL import Image

    big = tmp_path / "huge.png"
    Image.new("RGB", (8000, 6000)).save(big)
    assert images.image_tokens(big) == images.MAX_IMAGE_TOKENS


def test_the_anthropic_ceilings_follow_the_declared_window():
    """Docs: 600 images per request above a 200k window (100 at 200k), 600 PDF pages at 1M."""
    from auto_research.models.providers.anthropic import _limits_for
    from auto_research.models.types import RoleModelConfig

    def member(window):
        return RoleModelConfig(name="m", provider="anthropic", model="x", context_tokens=window)

    assert (_limits_for(member(1_000_000)).max_images, _limits_for(member(1_000_000)).max_pdf_pages) == (600, 600)
    assert (_limits_for(member(200_000)).max_images, _limits_for(member(200_000)).max_pdf_pages) == (100, 100)
    assert _limits_for(member(None)).max_images == 100


def test_the_provider_count_backstop_withholds_the_oldest_images(tmp_path):
    from auto_research.models.providers._media import MediaItem, MediaLimits, plan_media

    paths = [_png(tmp_path / f"c{i}.png", i) for i in range(5)]
    refs = [FigureRef(path=p, caption=str(i), mime_type="image/png", produced_by="t",
                      created_at=datetime.now(UTC),
                      sha256=hashlib.sha256(p.read_bytes()).hexdigest())
            for i, p in enumerate(paths)]
    items = [MediaItem(r, True, r.path, r.mime_type) for r in refs]
    plan = plan_media(items, MediaLimits(image_mimes=frozenset({"image/png"}), max_images=3))
    kept = [plan.resolve(r).dropped for r in refs]
    assert kept == [True, True, False, False, False], "the two oldest go, the newest three stay"


def test_the_window_comes_from_litellm_unless_overridden():
    from auto_research.models.providers.anthropic import _limits_for
    from auto_research.models.types import RoleModelConfig
    from auto_research.observability.costs import context_window_for

    sonnet = RoleModelConfig(name="w", provider="anthropic", model="claude-sonnet-5")
    assert context_window_for(sonnet) == 1_000_000 and _limits_for(sonnet).max_images == 600
    override = sonnet.model_copy(update={"context_tokens": 150_000})
    assert context_window_for(override) == 150_000 and _limits_for(override).max_images == 100


def _refs(tmp_path, n, prefix, size=(W, H)):
    from PIL import Image

    out = []
    for i in range(n):
        path = tmp_path / f"{prefix}{i}.png"
        Image.new("RGB", size, (i % 256, 9, 9)).save(path)
        out.append(FigureRef(path=path, caption=f"{prefix} {i}", mime_type="image/png",
                             produced_by="peer", created_at=datetime.now(UTC),
                             sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    return out


def test_the_adapter_applies_the_window_dependent_ceiling(monkeypatch):
    """Through `AnthropicProvider.call`, not only `_limits_for`: the plan sees 600 on a 1M member."""
    from types import SimpleNamespace

    from auto_research.models.providers import anthropic as adapter
    from auto_research.models.types import RoleModelConfig

    seen = {}
    real = adapter.plan_for_call

    def spy(messages, images, documents, limits, reserved_bytes=0):
        seen["max_images"] = limits.max_images
        return real(messages, images, documents, limits, reserved_bytes=reserved_bytes)

    class _Client:
        def __init__(self, *a, **k):
            async def create(**request):
                return SimpleNamespace(content=[], usage=None, stop_reason="end_turn")
            self.messages = SimpleNamespace(create=create)
            self.beta = SimpleNamespace(messages=self.messages)

    monkeypatch.setattr(adapter, "plan_for_call", spy)
    monkeypatch.setattr("anthropic.AsyncAnthropic", over_the_wire("anthropic", _Client))
    cfg = RoleModelConfig(name="w", provider="anthropic", model="claude-sonnet-5")
    asyncio.run(adapter.AnthropicProvider().call([ModelMessage(role="user", content="hi")], cfg))
    assert seen["max_images"] == 600


def test_the_next_turns_opening_carries_those_figures(tmp_path):
    """Through `AgentRole._history_seed`, the method every seat opens its next turn with."""
    store = ReceiptStore.for_run(tmp_path / "run")
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=3)
    model = _Recorder(20)
    worker = AnalystAgent(model=model, prompt="w", monitor=monitor)
    worker.agent_key = "analyst_worker_0"
    worker.receipts = store
    tools = _Plotter(tmp_path, store, worker._figure_catalog["self"]).provider()
    asyncio.run(worker._react_loop(
        seed_messages=[ModelMessage(role="user", content="plot")], tools=tools,
        action="analyze", cap=22, terminal_tools=frozenset({"turn_end"}),
    ))
    opening, base = asyncio.run(worker._history_seed())
    turn = list(history.turns_for(monitor.jsonl_path, "analyst_worker_0").values())[0]
    assert opening[1].figures == images.keep_newest(history.turn_figure_sets(turn.messages))
    assert opening[1].figures and base["view"] == "compacted"


# -- R7: a child's delivered report attaches its figures once per session, within the image budget --
# Step 6a row S: a child's placed figures travel with its delivery (``units.spawn``: the inbox entry's
# figures); the seat's inbox hook (``guard.channel.Inbox``) attaches them as images on the message that
# shows the report, each once per session within the image budget (``Unit.attach_figures``).


def _peer_report(tmp_path, store, start, count):
    """A child's report citing ``count`` figures, each minted as the child's figure receipt."""
    from auto_research.schemas import AnalystReport

    figures = []
    for n in range(start, start + count):
        path = _png(tmp_path / f"peer{n}.png", n * 11)
        receipt = store.mint(source="analyst_worker_1", kind="figure", produced_by="plot",
                             path=path, caption=f"peer plot {n}", mime_type="image/png")
        figures.append(FigureRef(path=path, caption=f"peer plot {n}", mime_type="image/png",
                                 produced_by="plot", created_at=datetime.now(UTC),
                                 sha256=receipt.sha256))
    return AnalystReport(summary="peer", findings=["peer finding"], status="succeeded",
                         figures=figures), figures


def _deliver(seat, report, n=1):
    """``report`` delivered to ``seat`` as the spawn registry delivers a child's (``units.spawn``):
    kind ``report``, its placed figures with it."""
    seat.run_control.add_steer(seat.agent_key, f"analyst_worker_1 (analyst) filed its report {n}.",
                               sender="analyst_worker_1", kind="report", figures=tuple(report.figures),
                               msg_id=f"report/analyst_worker_1/brief/{n}")


def _report_message(sent, n=1):
    """The user message showing delivery ``n`` in the turn's first request."""
    return next(m for m in sent if isinstance(m, ModelMessage) and m.role == "user"
                and f"filed its report {n}." in m.content)


def test_a_continued_seat_attaches_only_child_figures_it_has_not_carried(tmp_path):
    from tests.test_session_history import _setup

    worker, model, store, monitor = _setup(tmp_path)
    report1, first = _peer_report(tmp_path, store, 0, 2)
    _deliver(worker, report1, 1)
    asyncio.run(worker.run_brief("one", sender="analyst_lead"))
    assert [f.sha256 for f in _report_message(model.sent[0], 1).figures] == [f.sha256 for f in first]

    report2, second = _peer_report(tmp_path, store, 2, 1)
    report2 = report2.model_copy(update={"figures": [*first, *second]})
    start = len(model.sent)
    _deliver(worker, report2, 2)
    asyncio.run(worker.run_brief("two", sender="analyst_lead"))
    shown = _report_message(model.sent[start], 2)
    assert [f.sha256 for f in shown.figures] == [second[0].sha256], "only the new child figure"
    carried = [f.sha256 for m in model.sent[start] if isinstance(m, ModelMessage)
               for f in m.figures]
    assert carried.count(first[0].sha256) == 1, "an earlier figure rides the record once"
    handles = {r.sha256: r.handle for r in store.receipts(kind="figure")}
    from auto_research.harness import context

    opening = next(m.content for m in model.sent[start] if context.is_compaction_message(m))
    assert all(handles[f.sha256] in opening for f in first), "the compaction record names them"
    # The ledger rebuild attaches them where they were shown.
    turn = list(history.turns_for(monitor.jsonl_path, worker.agent_key).values())[-1]
    rebuilt = next(m for m in turn.messages if isinstance(m, ModelMessage) and "filed its report 2." in m.content)
    assert [f.sha256 for f in rebuilt.figures] == [second[0].sha256]


def test_a_delivered_figure_set_past_the_budget_keeps_the_newest_and_names_the_rest(tmp_path):
    from tests.test_session_history import _setup

    worker, model, store, monitor = _setup(tmp_path)
    count = images.IMAGE_BUDGET_TOKENS // PER_IMAGE + 2           # 24 x 1800 = 43,200 > 40k
    report, figures = _peer_report(tmp_path, store, 0, count)
    _deliver(worker, report)
    asyncio.run(worker.run_brief("one", sender="analyst_lead"))
    shown = _report_message(model.sent[0])
    kept = images.IMAGE_LOW_WATER_TOKENS // PER_IMAGE                # 11 within 20k
    assert [f.sha256 for f in shown.figures] == [f.sha256 for f in figures[-kept:]]
    handles = {r.sha256: r.handle for r in store.receipts(kind="figure")}
    for figure in figures[:-kept]:
        assert handles[figure.sha256] in shown.content, "a figure left out is named by handle"
    assert handles[figures[-1].sha256] not in shown.content.split("not attached;", 1)[-1]


def test_a_fresh_session_attaches_the_whole_set_again(tmp_path):
    """Without a ledger nothing was carried, so each turn attaches every delivered figure."""
    from tests.test_session_history import _worker
    from tests.doubles import FitReportModel

    store = ReceiptStore.for_run(tmp_path / "runs" / "r1")
    model = FitReportModel()
    worker = _worker(tmp_path, model, store, None)
    report, figures = _peer_report(tmp_path, store, 0, 2)
    _deliver(worker, report, 1)
    asyncio.run(worker.run_brief("one", sender="analyst_lead"))
    start = len(model.sent)
    _deliver(worker, report, 2)
    asyncio.run(worker.run_brief("two", sender="analyst_lead"))
    assert len(_report_message(model.sent[start], 2).figures) == 2


def test_a_second_delivery_in_one_turn_attaches_only_its_new_figures(tmp_path):
    """Two children's reports shown in one turn: the second attaches only the figures the first did
    not (each figure once per session)."""
    from tests.test_session_history import _setup

    worker, model, store, monitor = _setup(tmp_path)
    report1, first = _peer_report(tmp_path, store, 0, 2)
    report2, second = _peer_report(tmp_path, store, 2, 1)
    _deliver(worker, report1, 1)
    _deliver(worker, report2.model_copy(update={"figures": [first[0], *second]}), 2)
    asyncio.run(worker.run_brief("one", sender="analyst_lead"))
    assert len(_report_message(model.sent[0], 1).figures) == 2
    assert [f.sha256 for f in _report_message(model.sent[0], 2).figures] == [second[0].sha256]


def test_a_delivery_records_its_figures_and_a_resume_puts_them_back(tmp_path):
    """The put of a delivery carries its figures on the ledger (``inbox.put``), so a resumed run's pending
    inbox (``run_control.inbox_state``) shows the report with them."""
    import json

    from auto_research.run_control import INBOX_PUT, RunControl, inbox_state

    store = ReceiptStore.for_run(tmp_path / "runs" / "r1")
    report, figures = _peer_report(tmp_path, store, 0, 2)
    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "monitor.jsonl", chatter=1)
    control = RunControl(ledger=monitor)
    seat = type("Seat", (), {"run_control": control, "agent_key": "analyst_lead"})()
    _deliver(seat, report)
    rows = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    (put,) = [r for r in rows if r["event"] == INBOX_PUT]
    assert [f["sha256"] for f in put["data"]["figures"]] == [f.sha256 for f in figures]
    (pending,) = inbox_state(rows).pending["analyst_lead"]
    assert [f.sha256 for f in pending.figures] == [f.sha256 for f in figures]
