"""Deterministic tests for the quick channel between seats (E12): no LLM, no network.

``message`` never blocks. A text to a live seat lands in its inbox, to a finished seat it resumes
that seat's normal loop beside the sender, to a seat that has not started it waits in the inbox,
and to the human it is answered later through the sender's inbox as a nudge — never a receipt.

The channel's rules on a seat's turn (the turn_end hold, a resumed turn's refusals, stop cancelling
a resumed seat, list_peers' states) are driven through production seats in
``tests/test_guard_channel.py``; this module drives the router and the channel's executors.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from auto_research.agents.react import ToolOutcome, execute_view_receipt
from auto_research.units.unit import Unit
from auto_research.hitl.router import HUMAN, SeatRouter
from auto_research.models.types import ModelMessage, ModelResponse, ToolCall
from auto_research.provenance.store import ReceiptStore, ScopedLookup
from auto_research.run_control import RunControl
from auto_research.schemas import HumanAttachment, HumanResponse
from tests.channel_surface import SeatSurface


def _run(coro):
    return asyncio.run(coro)


def _call(name: str, **arguments) -> ModelResponse:
    return ModelResponse(tool_calls=[ToolCall(id=f"c-{name}", name=name, arguments=arguments)])


class _ScriptedModel:
    """Returns queued responses; ``gate`` (if set) holds each call until released."""

    def __init__(self, responses=(), gate: asyncio.Event | None = None):
        self.responses = list(responses)
        self.calls: list[list] = []
        self.gate = gate

    async def call(self, messages, **kwargs):
        self.calls.append(list(messages))
        if self.gate is not None:
            await self.gate.wait()
        return self.responses.pop(0) if self.responses else _call("turn_end")


class _SeatTools:
    """A seat's provider: a report it can edit and a turn_end that accepts."""

    def __init__(self):
        self.report = "filed"
        self.edits = 0

    def tool_definitions(self):
        return [
            {"name": "edit_report", "description": "", "input_schema": {"type": "object"}},
            {"name": "turn_end", "description": "", "input_schema": {"type": "object"}},
        ]

    async def execute(self, name, args):
        if name == "edit_report":
            self.edits += 1
            self.report = str(args.get("summary", ""))
            return ToolOutcome(text="saved")
        if name == "turn_end":
            return ToolOutcome(text="accepted")
        return ToolOutcome(text=f"unknown {name}", is_error=True)


def _seat(key: str, model, control: RunControl, router: SeatRouter | None) -> Unit:
    inst = object.__new__(Unit)
    inst.role = "analyst_worker"
    inst.model = model
    inst.monitor = None
    inst.tools = None
    inst.last_response = None
    inst.run_control = control
    inst.agent_key = key
    inst.channel = router
    inst._kept_turn = None
    if router is not None:
        router.register(key, inst)
    return inst


def _seed():
    return [ModelMessage(role="system", content="sys"), ModelMessage(role="user", content="task")]


async def _turn(seat: Unit, tools) -> None:
    await seat._react(
        seed_messages=_seed(), tools=tools, action="analyze", cap=5,
        require_terminal=True, terminal_tools=frozenset({"turn_end"}),
    )


# ── the directory ─────────────────────────────────────────────────────────────


def test_the_directory_is_every_other_seat_then_the_human_only_when_attended():
    control = RunControl()
    unattended = SeatRouter(control)
    for key in ("reviewer", "analyst_lead", "analyst_worker_0"):
        unattended.register(key, SimpleNamespace())
    assert unattended.directory("analyst_lead") == ["reviewer", "analyst_worker_0"]
    attended = SeatRouter(control, human_handler=lambda q: "ok")
    attended.register("analyst_lead", SimpleNamespace())
    attended.register("reviewer", SimpleNamespace())
    assert attended.directory("analyst_lead") == ["reviewer", HUMAN]


def test_an_unknown_or_self_address_is_refused_and_names_who_is_reachable():
    control = RunControl()
    router = SeatRouter(control)
    router.register("reviewer", SimpleNamespace())
    router.register("analyst_lead", SimpleNamespace())
    for to in ("analyst_colead", "analyst_lead", HUMAN):
        text, is_error = _run(router.send("analyst_lead", to, "hi"))
        assert is_error and "reviewer" in text, (to, text)
    assert control.drain_inbox("analyst_lead") == []


# ── routes ────────────────────────────────────────────────────────────────────


def test_a_text_to_a_live_seat_lands_in_its_inbox_and_returns_at_once():
    control = RunControl()
    router = SeatRouter(control)
    router.register("analyst_lead", SimpleNamespace())
    router.register("analyst_worker_0", SimpleNamespace(has_kept_turn=lambda: True))
    control.set_live("analyst_worker_0", True)
    text, is_error = _run(router.send("analyst_lead", "analyst_worker_0", "which band?"))
    assert not is_error and "working now" in text
    [entry] = control.drain_inbox("analyst_worker_0")
    assert entry.sender == "analyst_lead" and entry.kind == "message"
    assert "[Message from analyst_lead] which band?" in entry.render()


def test_a_written_box_delimiter_reaches_the_receiver_as_a_bracket_and_a_reports_box_as_drawn():
    """Value boxes (main's call F2, 2026-11-28): only the runtime draws ⟦ ⟧. A seat's text holding them
    is delivered, not refused, each printed as a bracket; a child's report carries the boxes the
    runtime drew (``agents.roles._for_reader``) and keeps them."""
    control = RunControl()
    router = SeatRouter(control)
    router.register("analyst_lead", SimpleNamespace())
    router.register("analyst_worker_0", SimpleNamespace(has_kept_turn=lambda: True))
    control.set_live("analyst_worker_0", True)
    text, is_error = _run(router.send("analyst_lead", "analyst_worker_0", "kT was ⟦evidence 1.23 a:r1#/kT⟧?"))
    assert not is_error
    control.add_steer("analyst_worker_0", "⟦choice 2 h#/$args/x⟧ please")
    control.add_steer("analyst_worker_0", "kT ⟦evidence 1.23 a:r1#/kT⟧", sender="analyst_worker_1", kind="report")
    message, steer, report = control.drain_inbox("analyst_worker_0")
    assert "[Message from analyst_lead] kT was [evidence 1.23 a:r1#/kT]?" in message.render()
    assert "[Human steer] [choice 2 h#/$args/x] please" in steer.render()
    assert "[Report from analyst_worker_1] kT ⟦evidence 1.23 a:r1#/kT⟧" in report.render()
    assert message.text == "kT was ⟦evidence 1.23 a:r1#/kT⟧?"  # the record keeps what was written


def test_a_text_to_a_seat_that_has_not_started_waits_in_its_inbox():
    control = RunControl()
    router = SeatRouter(control)
    router.register("analyst_worker_0", SimpleNamespace())
    router.register("analyst_lead", SimpleNamespace(has_kept_turn=lambda: False))
    text, is_error = _run(router.send("analyst_worker_0", "analyst_lead", "note the DU3 gap"))
    assert not is_error and "has not started" in text
    assert control.drain_steer("analyst_lead") == ["note the DU3 gap"]
    assert control.resumed_by("analyst_worker_0") == []


def test_a_text_mints_no_receipt_lists_the_handles_it_names_and_widens_no_citable_scope(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    figure = tmp_path / "fig.png"
    figure.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    minted = store.mint(
        source="analyst_worker_0", kind="figure", produced_by="plot", path=figure,
        caption="light curve", mime_type="image/png",
    )
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake paper")
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="A paper")
    recipient_scope = ScopedLookup(store, own_source="analyst_lead")
    before = len(store.receipts())

    control = RunControl()
    router = SeatRouter(control, store=store)
    router.register("analyst_worker_0", SimpleNamespace())
    router.register("analyst_lead", SimpleNamespace(has_kept_turn=lambda: False))
    text, is_error = _run(router.send(
        "analyst_worker_0", "analyst_lead", f"see the dip; the value is in [{paper.handle}]",
        handles=[minted.handle, "analyst_worker_1:f9"],
    ))
    assert not is_error and "analyst_worker_1:f9 is not a receipt of this run" in text
    assert len(store.receipts()) == before, "a text is informal: nothing is minted for it"
    assert not recipient_scope.visible(minted.handle), "a text widens no citable scope"
    (entry,) = control.drain_inbox("analyst_lead")
    assert entry.handles == (minted.handle, paper.handle)  # attached, then named in the prose
    rendered = entry.render()
    assert rendered.startswith("[Message from analyst_worker_0] see the dip")
    assert f"open each with view_receipt): {minted.handle}, {paper.handle}" in rendered
    assert 'message(to="analyst_worker_0")' in rendered


def test_any_seat_opens_any_receipt_of_the_run_and_a_paper_arrives_as_its_pdf(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    figure = tmp_path / "fig.png"
    figure.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    minted = store.mint(source="analyst_worker_0", kind="figure", produced_by="plot", path=figure,
                        caption="light curve", mime_type="image/png")
    pdf = tmp_path / "paper.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake paper")
    paper = store.mint(source="lib", kind="paper", produced_by="read_paper", path=pdf, title="A paper")

    shown = _run(execute_view_receipt(store, {"handle": minted.handle}))  # never sent to anyone
    assert not shown.is_error and shown.figures and shown.figures[0].sha256 == minted.sha256
    opened = _run(execute_view_receipt(store, {"handle": paper.handle}))
    assert not opened.is_error and opened.documents and opened.documents[0].sha256 == paper.sha256
    refused = _run(execute_view_receipt(store, {"handle": "analyst_worker_1:f9"}))
    assert refused.is_error and "not a receipt of this run" in refused.text


def test_a_steer_and_a_reply_name_the_human_as_the_address_and_a_notice_names_none():
    from auto_research.run_control import InboxEntry

    steer = InboxEntry("human", "check the background", kind="steer").render()
    assert steer.startswith("[Human steer] check the background") and 'message(to="human")' in steer
    reply = InboxEntry("human", "use 2-8 keV", kind="reply").render()
    assert reply.startswith("[Reply from the human] use 2-8 keV") and 'message(to="human")' in reply
    assert InboxEntry("runtime", "w0 ended its turn.", kind="notice").render() == "[Notice] w0 ended its turn."


# ── the human ─────────────────────────────────────────────────────────────────


def test_a_text_to_the_human_returns_at_once_and_the_reply_arrives_as_a_nudge(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    release = asyncio.Event()

    async def human(query):
        await release.wait()
        return HumanResponse(query_id=query.id, answer="use 2-8 keV")

    async def scenario():
        control = RunControl()
        router = SeatRouter(control, human_handler=human, store=store)
        router.register("analyst_lead", SimpleNamespace(has_kept_turn=lambda: False))
        control.set_live("analyst_lead", True)
        text, is_error = await router.send("analyst_lead", HUMAN, "which band?")
        assert not is_error and text.startswith("Sent to the human")
        assert router.outstanding("analyst_lead") == ["the human"]
        release.set()
        for _ in range(100):
            if control.has_inbox("analyst_lead"):
                break
            await asyncio.sleep(0.01)
        [entry] = control.drain_inbox("analyst_lead")
        assert entry.kind == "reply" and entry.render().startswith("[Reply from the human] use 2-8 keV")
        assert router.outstanding("analyst_lead") == []

    before = len(store.receipts())
    _run(scenario())
    assert len(store.receipts()) == before, "the human's text is a nudge, never a receipt"


def test_the_files_a_human_sends_become_the_senders_receipts(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    photo = tmp_path / "sketch.png"
    photo.write_bytes(b"\x89PNG\r\n\x1a\nsketch")

    async def human(query):
        return HumanResponse(
            query_id=query.id, answer="like this",
            attachments=[HumanAttachment(path=photo, filename="sketch.png", mime_type="image/png")],
        )

    async def scenario():
        control = RunControl()
        router = SeatRouter(control, human_handler=human, store=store)
        router.register("reviewer", SimpleNamespace(has_kept_turn=lambda: False))
        control.set_live("reviewer", True)
        await router.send("reviewer", HUMAN, "sketch it?", receipt_source="rev")
        for _ in range(100):
            if control.has_inbox("reviewer"):
                break
            await asyncio.sleep(0.01)
        return control.drain_inbox("reviewer")

    [entry] = _run(scenario())
    [handle] = entry.handles
    assert handle.startswith("rev:f") and store.get(handle).kind == "figure"
    assert handle in entry.text and "view_receipt" in entry.text


def test_an_unanswered_human_question_becomes_a_notice_not_an_answer():
    async def human(query):
        raise TimeoutError

    async def scenario():
        control = RunControl()
        router = SeatRouter(control, human_handler=human)
        router.register("analyst_lead", SimpleNamespace(has_kept_turn=lambda: False))
        control.set_live("analyst_lead", True)
        await router.send("analyst_lead", HUMAN, "which band?")
        for _ in range(100):
            if control.has_inbox("analyst_lead"):
                break
            await asyncio.sleep(0.01)
        return control.drain_inbox("analyst_lead")

    [entry] = _run(scenario())
    assert entry.kind == "notice" and "did not reply" in entry.text


# ── resuming a finished seat ──────────────────────────────────────────────────


def test_wait_for_reply_wakes_on_the_inbox_and_says_when_nothing_is_outstanding():
    async def scenario():
        control = RunControl()
        router = SeatRouter(control)
        a = _seat("analyst_lead", _ScriptedModel(), control, router)
        tools = SeatSurface(_SeatTools(), role=a)
        idle = await tools.execute("wait_for_reply", {"timeout_s": 60})
        assert "Nothing is outstanding" in idle.text

        router._open_human["analyst_lead"] = 1  # a question to the human is open
        asyncio.get_running_loop().call_later(
            0.05, lambda: control.add_steer("analyst_lead", "use PI", kind="reply")
        )
        woke = await tools.execute("wait_for_reply", {"timeout_s": 60})
        assert "A message for you has arrived" in woke.text

    _run(scenario())


def test_a_message_to_a_working_seat_is_owed_until_it_texts_back_or_ends_its_turn():
    """S7 run 1b (helper → worker, lead, both mid-call): a text to a seat at work is a reply owed,
    so ``wait_for_reply`` holds until that seat texts back, and owes nothing once its turn ends."""
    async def scenario():
        control = RunControl()
        router = SeatRouter(control)
        helper = _seat("helper", _ScriptedModel(), control, router)
        for key in ("worker", "lead"):
            router.register(key, SimpleNamespace(has_kept_turn=lambda: False))
            control.set_live(key, True)  # mid-call: working now
        control.set_live("helper", True)  # the sender is in its own turn, as in production
        tools = SeatSurface(_SeatTools(), role=helper)
        await router.send("helper", "worker", "which store record?")
        await router.send("helper", "lead", "which store record?")
        assert router.outstanding("helper") == ["worker", "lead"]

        asyncio.get_running_loop().call_later(
            0.05, lambda: asyncio.ensure_future(router.send("worker", "helper", "rec x"))
        )
        woke = await tools.execute("wait_for_reply", {"timeout_s": 60})
        assert "A message for you has arrived" in woke.text
        assert router.outstanding("helper") == ["lead"]  # worker texted back
        assert router.outstanding("worker") == []  # an answer owes its answerer nothing (review F1)

        control.set_live("lead", False)  # lead ends its turn without texting back
        assert router.outstanding("helper") == []
        control.set_live("lead", True)  # a later turn owes nothing for the earlier text
        assert router.outstanding("helper") == []

        await router.send("helper", "lead", "and the band?")
        control.set_live("helper", False)  # the sender's own turn ends: it waits for nothing more
        control.set_live("helper", True)
        assert router.outstanding("helper") == []

    _run(scenario())


def test_a_seat_without_a_router_runs_the_bare_loop():
    """No channel: `_react` is exactly the loop (the co-lead's, on its production provider): no
    channel tool declared, nothing kept."""
    from auto_research.agents.react import CHANNEL_TOOLS, ReadOnlyToolProvider

    seen: list[list[str]] = []

    class _Model(_ScriptedModel):
        async def call(self, messages, **kwargs):
            seen.append([t["name"] for t in kwargs.get("tools") or []])
            return ModelResponse(content="The diff is sound.", stop="end_turn")

    seat = _seat("analyst_colead", _Model(), RunControl(), None)
    seat.role = "analyst_colead"
    _run(asyncio.wait_for(seat._react(
        seed_messages=_seed(), tools=ReadOnlyToolProvider(roots=[], include_text_search=False),
        action="review", cap=3,
    ), 60))
    assert seen and not CHANNEL_TOOLS & set(seen[0])
    assert not seat.has_kept_turn()


def test_a_lead_built_without_a_channel_can_still_reach_its_coder():
    """The coder is a `message` address, so a seat whose loop can author gets a one-seat channel
    from `_react` itself when nothing put it on the team's (a lead wired by units.wiring.wire_unit)."""
    seen: dict = {}

    from auto_research.agents.react import ReadOnlyToolProvider

    # The lead's production provider with a live session; its turn_end runs through the report
    # surface (`guard.report`).
    provider = ReadOnlyToolProvider(roots=[], include_text_search=False, authoring_session=object(),
                                    turn_end_validator=lambda: [])

    class _Model(_ScriptedModel):
        async def call(self, messages, **kwargs):
            seen["tools"] = [t["name"] for t in kwargs.get("tools") or []]
            message = next(t for t in kwargs["tools"] if t["name"] == "message")
            seen["to"] = message["input_schema"]["properties"]["to"]["enum"]
            return _call("turn_end")

    control = RunControl()
    lead = _seat("analyst_lead", _Model(), control, None)
    _run(asyncio.wait_for(_turn(lead, provider), 60))
    assert lead.channel is not None and "message" in seen["tools"]
    assert lead.channel.monitor is lead.monitor, "the one-seat channel ledgers to the role's monitor"
    assert seen["to"] == ["coder"], "no human and no peers on a one-seat channel"


def test_seat_to_seat_texts_are_mirrored_to_the_human_and_human_texts_are_not():
    posted: list[str] = []

    class _Handler:
        async def __call__(self, query):
            return HumanResponse(query_id=query.id, answer="ok")

        async def notify(self, text):
            posted.append(text)

    async def scenario():
        control = RunControl()
        router = SeatRouter(control, human_handler=_Handler())
        router.register("analyst_lead", SimpleNamespace(has_kept_turn=lambda: False))
        router.register("analyst_worker_0", SimpleNamespace(has_kept_turn=lambda: False))
        await router.send("analyst_lead", "analyst_worker_0", "which band?")
        await router.send("analyst_lead", HUMAN, "a question for you")
        for _ in range(50):
            if posted:
                break
            await asyncio.sleep(0.01)
        off = SeatRouter(control, human_handler=_Handler(), mirror=False)
        off.register("a", SimpleNamespace()), off.register("b", SimpleNamespace())
        await off.send("a", "b", "unmirrored")
        await asyncio.sleep(0.05)

    _run(scenario())
    assert posted == ["💬 analyst_lead → analyst_worker_0\n\nwhich band?"]


def test_a_viewed_result_shows_its_call_and_its_full_provenance(tmp_path):
    """User rulings 2026-11-03, 2026-12-01/02: a toolkit result shows its call's arguments as a
    reader takes them (a reference as written, a typed parameter with its reason, a path as its file
    name, a default marked), then the result, then its full provenance, most recent first: one line
    per call it rests on, read as a lineage (what it produced ← its tool ← each input, a product read
    later named on its call's line), down to the store object its data came from. Any other receipt
    is its text."""
    from auto_research.provenance.calls import canonical_args
    from auto_research.schemas.artifacts import InputFile, StoreObject

    store = ReceiptStore(tmp_path / "receipts")
    load, fit, plot = "research_toolkit.tk.load", "research_toolkit.tk.fit", "research_toolkit.tk.plot"
    obj = StoreObject(store="db", bucket="b", key="k/e.fits", version_id="v1", size=3, sha256="2" * 64)

    def mint(produced_by, data, args, **kw):
        receipt = store.mint(source="w", kind="result", produced_by=produced_by, data=data, args=args, **kw)
        store.put_blob(canonical_args(args))  # as the tool boundary stores a call's arguments
        return receipt

    loaded = mint(load, "rows: 3", {"src": {"store": "db", "bucket": "b", "key": "k/e.fits", "version_id": "v1"}},
                  inputs=[InputFile(object=obj, sha256="2" * 64, basis="object")], call_id="c1")
    table = store.mint(source="w", kind="data", produced_by=load, data="E,q", call_id="c1")
    fitted = mint(fit, "slope = 2.5", {"rows": {"$ref": f"{loaded.handle}#/rows"},
                                       "band": {"value": [2, 8], "reason": "the request"},
                                       "table": str(tmp_path / "t.csv"), "iterations": 100},
                  defaulted=["iterations"], call_id="c2",
                  inputs=[InputFile(path=tmp_path / "t.csv", sha256="0" * 64, receipt=table.handle),
                          InputFile(path=tmp_path / "notes.txt", sha256="1" * 64)])
    plotted = mint(plot, "plotted", {"slope": {"$ref": f"{fitted.handle}#/slope"}}, call_id="c3")
    figure = tmp_path / "f.png"
    figure.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    made = store.mint(source="w", kind="figure", produced_by=plot, path=figure, call_id="c3",
                      caption="the plot", mime_type="image/png")
    shell = store.mint(source="w", kind="result", produced_by="mcp.builtin.bash_exec", data="ls")
    view = lambda h: _run(execute_view_receipt(store, {"handle": h})).text
    assert view(plotted.handle).split("\n") == [
        f"{plotted.handle}  plot",
        "Arguments:",
        f"- slope: {fitted.handle}#/slope",
        "Result:", "plotted", "",
        "Full provenance, newest first (outputs ← tool ← inputs):",
        f"{plotted.handle}, {made.handle}  ← plot ← {fitted.handle}#/slope",
        f"{fitted.handle}  ← fit ← {loaded.handle}#/rows",
        " " * len(f"{fitted.handle}  ← fit ") + f"← t.csv ({table.handle})",
        " " * len(f"{fitted.handle}  ← fit ") + "← notes.txt (no receipt)",
        f"{loaded.handle}, {table.handle}  ← load ← db:b/k/e.fits@v1"]
    text = view(fitted.handle)
    assert "- band: [2, 8] (reason: the request)" in text and "- iterations: 100 (the manifest's default)" in text
    assert "- table: t.csv" in text and str(tmp_path) not in text and '"$ref"' not in text
    assert view(shell.handle) == f"{shell.handle} (mcp.builtin.bash_exec):\nls"


def test_a_provenance_names_an_argument_passed_on_and_orders_by_the_store(tmp_path, monkeypatch):
    """A value passed on by ``$args`` from a call that was given it typed is still named as written
    (review C1-2, finding 2); lines follow the store's minting order, never the clock (finding 3)."""
    from datetime import datetime, timezone

    import auto_research.provenance.store as store_module
    from auto_research.provenance.calls import canonical_args

    store = ReceiptStore(tmp_path / "receipts")
    tool = "research_toolkit.tk.fit"

    def mint(args, data):
        receipt = store.mint(source="w", kind="result", produced_by=tool, data=data, args=args)
        store.put_blob(canonical_args(args))
        return receipt

    first = mint({"cl": {"value": 0.9, "reason": "the brief"}}, "one")

    class _SteppedBack(datetime):  # the host's clock stepped back (WSL under load)
        @classmethod
        def now(cls, tz=None):
            return datetime(2020, 1, 1, tzinfo=timezone.utc)

    with monkeypatch.context() as patched:
        patched.setattr(store_module, "datetime", _SteppedBack)
        second = mint({"cl": {"$ref": f"{first.handle}#/$args/cl"}, "x": {"$ref": f"{first.handle}#/x"}}, "two")
    third = mint({"y": {"$ref": f"{second.handle}#/y"}}, "three")
    assert second.created_at < first.created_at < third.created_at
    text = _run(execute_view_receipt(store, {"handle": third.handle})).text
    lines = text.split("Full provenance, newest first (outputs ← tool ← inputs):\n", 1)[1].split("\n")
    assert lines == [f"{third.handle}  ← fit ← {second.handle}#/y",
                     f"{second.handle}  ← fit ← {first.handle}#/$args/cl",
                     " " * len(f"{second.handle}  ← fit ") + f"← {first.handle}#/x",
                     f"{first.handle}  ← fit ← no recorded input"]


def test_a_long_provenance_shows_the_newest_thirty_calls_then_where_it_continues_and_the_origin(tmp_path):
    """User ruling 2026-12-02: past 30 calls the older ones fold into one line naming the receipt whose
    own view continues the chain, then the origins (calls that took no earlier receipt)."""
    from auto_research.env import compaction_config
    from auto_research.provenance.calls import canonical_args
    from auto_research.schemas.artifacts import InputFile, StoreObject

    PROVENANCE_CALLS = compaction_config().provenance_lines  # the shipped setting, 30
    assert PROVENANCE_CALLS == 30
    store = ReceiptStore(tmp_path / "receipts")
    obj = StoreObject(store="db", bucket="b", key="k", version_id="v1", size=1, sha256="3" * 64)
    chain = []
    for i in range(PROVENANCE_CALLS + 5):
        args = {"x": {"$ref": f"{chain[-1].handle}#/x"}} if chain else {"src": {"store": "db", "bucket": "b", "key": "k"}}
        receipt = store.mint(source="w", kind="result", produced_by="research_toolkit.tk.step", data=f"x = {i}",
                             args=args, inputs=[] if chain else [InputFile(object=obj, sha256="3" * 64, basis="object")])
        store.put_blob(canonical_args(args))
        chain.append(receipt)
    text = _run(execute_view_receipt(store, {"handle": chain[-1].handle})).text
    lines = text.split("Full provenance, newest first (outputs ← tool ← inputs):\n", 1)[1].split("\n")
    assert len(lines) == PROVENANCE_CALLS + 2
    assert lines[0] == f"{chain[-1].handle}  ← step ← {chain[-2].handle}#/x"
    oldest_shown = chain[-PROVENANCE_CALLS].handle
    assert lines[PROVENANCE_CALLS - 1].startswith(f"{oldest_shown}  ← step")
    assert lines[PROVENANCE_CALLS] == (f"… 4 earlier calls; view_receipt {chain[-PROVENANCE_CALLS - 1].handle} "
                                       "continues the chain")  # the folded call the oldest shown one took
    assert lines[-1] == f"{chain[0].handle}  ← step ← db:b/k@v1"


def test_the_fold_names_the_calls_a_shown_call_took_never_a_shown_origin(tmp_path, monkeypatch):
    """Review C1-3: a provenance is a graph; the fold line names the folded calls the shown calls took
    (where the walk goes on), not the oldest shown entry, which may be an origin."""
    from auto_research.env import CompactionConfig
    from auto_research.provenance.calls import canonical_args
    from auto_research.schemas.artifacts import InputFile, StoreObject

    monkeypatch.setattr("auto_research.env.compaction_config",
                        lambda: CompactionConfig(enabled=True, provenance_lines=3))
    store = ReceiptStore(tmp_path / "receipts")
    obj = StoreObject(store="db", bucket="b", key="k", version_id="v1", size=1, sha256="3" * 64)

    def mint(args, *, read=False):
        receipt = store.mint(source="w", kind="result", produced_by="research_toolkit.tk.step", data="x",
                             args=args, inputs=[InputFile(object=obj, sha256="3" * 64, basis="object")] if read else [])
        store.put_blob(canonical_args(args))
        return receipt

    a1 = mint({}, read=True)
    a2 = mint({"x": {"$ref": f"{a1.handle}#/x"}})
    a3 = mint({"x": {"$ref": f"{a2.handle}#/x"}})
    origins = [mint({"n": i}, read=True) for i in range(2)]  # newer than the chain, origins themselves
    top = mint({"a": {"$ref": f"{a3.handle}#/x"}, **{f"o{i}": {"$ref": f"{o.handle}#/x"} for i, o in enumerate(origins)}})
    text = _run(execute_view_receipt(store, {"handle": top.handle})).text
    lines = text.split("Full provenance, newest first (outputs ← tool ← inputs):\n", 1)[1].split("\n")
    fold = next(line for line in lines if line.startswith("…"))
    assert fold == f"… 2 earlier calls; view_receipt {a3.handle} continues the chain"
    assert lines[-1] == f"{a1.handle}  ← step ← db:b/k@v1"


def test_a_viewed_result_with_no_arguments_and_written_brackets(tmp_path):
    """A call given no argument says so, a receipt minted before arguments were stored says that, and
    a written ⟦ ⟧ in an argument prints as a bracket."""
    from auto_research.provenance.calls import canonical_args

    store = ReceiptStore(tmp_path / "receipts")
    tool = "research_toolkit.tk.plot"
    typed = store.mint(source="w", kind="result", produced_by=tool, data="plotted",
                       args={"title": {"value": "⟦a⟧", "reason": "r"}})
    store.put_blob(canonical_args({"title": {"value": "⟦a⟧", "reason": "r"}}))
    bare = store.mint(source="w", kind="result", produced_by=tool, data="ok", args={})
    store.put_blob(canonical_args({}))
    old = store.mint(source="w", kind="result", produced_by=tool, data="old")
    view = lambda h: _run(execute_view_receipt(store, {"handle": h})).text
    assert '- title: "[a]" (reason: r)' in view(typed.handle) and "⟦" not in view(typed.handle)
    assert "Arguments: none." in view(bare.handle)
    assert "Arguments: not recorded" in view(old.handle)


def test_a_paged_result_shows_its_call_on_the_first_window_only(tmp_path):
    from auto_research.provenance.calls import canonical_args

    store = ReceiptStore(tmp_path / "receipts")
    long = store.mint(source="analyst_worker_1", kind="result", produced_by="research_toolkit.tk.fit",
                      data="\n".join(f"row {i}" for i in range(50)), args={"n": 50})
    store.put_blob(canonical_args({"n": 50}))
    first = _run(execute_view_receipt(store, {"handle": long.handle, "limit": 10})).text
    later = _run(execute_view_receipt(store, {"handle": long.handle, "offset": 20, "limit": 10})).text
    assert "- n: 50" in first and first.index("Result:") < first.index("row 0") < first.index("Full provenance")
    assert "Arguments" not in later and "Full provenance" not in later and "row 19" in later


def test_view_receipt_hands_every_seat_the_figure_with_its_handle(tmp_path):
    """A3: `view_receipt` hands any medium on, whatever the seat's member takes; the model-input
    sanitiser decides what the model receives (`tests/test_model_inputs.py`). The ref carries its
    receipt handle, which the sanitiser's note names for a text-only member."""
    from auto_research.models.types import ModelHandle, RoleModelConfig

    store = ReceiptStore(tmp_path / "receipts")
    figure = tmp_path / "fig.png"
    figure.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    minted = store.mint(source="analyst_worker_0", kind="figure", produced_by="plot", path=figure,
                        caption="light curve", mime_type="image/png")

    def view(provider: str, model: str) -> ToolOutcome:
        control = RunControl()
        router = SeatRouter(control, store=store)
        handle = ModelHandle(role="analyst",
                             config=RoleModelConfig(name="m", provider=provider, model=model),
                             provider=_ScriptedModel())
        seat = _seat("analyst_worker_1", handle, control, router)
        return _run(SeatSurface(_SeatTools(), role=seat).execute(
            "view_receipt", {"handle": minted.handle}))

    for provider, model in (("deepseek", "deepseek-flash"), ("zai", "glm-5.3"), ("zai", "glm-5.2"),
                            ("zai", "glm-5.3-flash")):
        shown = view(provider, model)
        (ref,) = shown.figures
        assert ref.sha256 == minted.sha256 and ref.receipt == minted.handle, provider
        assert shown.text == f"{minted.handle}: light curve"


def test_a_pdf_the_human_sent_is_handed_on_like_a_paper(tmp_path):
    """A human's file is minted as a `data` receipt; when its bytes are a PDF, `view_receipt`
    hands it on as a document for the sanitiser, and any other data receipt stays named."""
    from auto_research.hitl.attachments import mint_reply_attachments
    from tests.media_files import pdf_bytes

    store = ReceiptStore(tmp_path / "receipts")
    pdf = tmp_path / "draft.pdf"
    pdf.write_bytes(pdf_bytes("a draft"))
    table = tmp_path / "values.csv"
    table.write_text("a,b\n1,2\n", encoding="utf-8")
    response = HumanResponse(query_id="q1", answer="see these", attachments=[
        HumanAttachment(path=pdf, filename="draft.pdf", mime_type="application/pdf"),
        HumanAttachment(path=table, filename="values.csv", mime_type="text/csv"),
    ])
    paper, data = mint_reply_attachments(store, source="input", response=response, parent=None)
    assert paper.kind == data.kind == "data"

    opened = _run(execute_view_receipt(store, {"handle": paper.handle}))
    (doc,) = opened.documents
    assert not opened.is_error and doc.sha256 == paper.sha256
    assert opened.text.startswith(f"[{paper.handle}] ") and opened.text.endswith("the paper follows.")
    named = _run(execute_view_receipt(store, {"handle": data.handle}))
    assert not named.documents and "not text to show here" in named.text


def test_many_origins_list_the_first_n_then_one_count_line(tmp_path, monkeypatch):
    """P1: a result built from many inputs lists the first ``provenance_origins`` origins (newest first,
    the fold's order), then one count line, never one entry per input."""
    from auto_research.env import CompactionConfig
    from auto_research.provenance.calls import canonical_args
    from auto_research.schemas.artifacts import InputFile, StoreObject

    monkeypatch.setattr("auto_research.env.compaction_config",
                        lambda: CompactionConfig(enabled=True, provenance_lines=2, provenance_origins=3))
    store = ReceiptStore(tmp_path / "receipts")
    obj = StoreObject(store="db", bucket="b", key="k", version_id="v1", size=1, sha256="3" * 64)

    def mint(args, *, read=False):
        receipt = store.mint(source="w", kind="result", produced_by="research_toolkit.tk.step", data="x",
                             args=args, inputs=[InputFile(object=obj, sha256="3" * 64, basis="object")] if read else [])
        store.put_blob(canonical_args(args))
        return receipt

    origins = [mint({"n": i}, read=True) for i in range(7)]
    mid = mint({f"o{i}": {"$ref": f"{o.handle}#/x"} for i, o in enumerate(origins)})
    top = mint({"a": {"$ref": f"{mid.handle}#/x"}})
    text = _run(execute_view_receipt(store, {"handle": top.handle})).text
    lines = text.split("Full provenance, newest first (outputs ← tool ← inputs):\n", 1)[1].split("\n")
    assert [line.split("  ←")[0] for line in lines[-4:-1]] == [o.handle for o in origins[:-4:-1]]
    assert lines[-1] == "… 4 more origins (calls that took no earlier receipt)"
