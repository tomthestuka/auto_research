"""Row T1 (module ui_runtime, step 6b tail; main's rulings 2, 3, 5, 7, 8 of 2026-12-07 and ui_server's (2), (b)).

One table of human channels in ``hitl.resolve`` (name → handler, the variables it reads, whether a detached run
may use it), read by ``build_human_handler``, the CLI's ``--human`` choices, ``run_access`` and the check entry; a
reply's ``source`` is the table's channel name; ``.env`` is loaded before the run builds its handler ([F31]); a
notice the edge only recorded is not a notice the human was told; a failing channel leaves the UI answering.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from auto_research.monitor import RunMonitor
from auto_research.monitor.events import read_rows
from auto_research.schemas import HumanQuery

pytestmark = pytest.mark.xfail(strict=True, reason="row T1: one channel table, sources by name, [F31]")

SRC = Path(__file__).resolve().parents[1] / "src"


def test_one_table_names_every_channel_and_every_reader_reads_it():
    from auto_research import run_access
    from auto_research.cli.main import build_parser
    from auto_research.hitl import resolve

    table = resolve.CHANNELS
    assert {"ui", "none", "cli", "telegram", "slack", "whatsapp"} <= set(table)
    assert table["cli"].detached is False and table["ui"].detached is True
    assert "TELEGRAM_BOT_TOKEN" in table["telegram"].env_vars
    choices = next(a for a in build_parser()._actions if "--human" in a.option_strings).choices
    assert set(choices) == set(table) | {"auto"}
    assert {c.name for c in run_access.channels()} == set(table)
    # The connector's own constructor reads the table's variables: one list of key names.
    from auto_research.hitl.telegram import TelegramHandler

    assert TelegramHandler.ENV_VARS is table["telegram"].env_vars


def test_a_reply_s_source_is_the_channel_s_name_never_a_class():
    from auto_research.hitl import resolve
    from auto_research.hitl.edge import HumanEdge
    from tests.doubles import ScriptedHuman

    edge = HumanEdge(ScriptedHuman(["fine"]))
    response = asyncio.run(edge(HumanQuery(kind="blocked", message="m", asked_by="a")))
    assert response.source in resolve.CHANNELS  # a stand-in channel is named by the connector it stands in for
    assert response.source == "telegram"


def test_a_record_only_notice_does_not_say_the_human_was_told(tmp_path):
    """Ruling 5: on a channel that posts nothing (CLI, a UI-only run) a harness fault's notice is a ledger line,
    and the run records the human untold; the mirror of seat texts writes no hitl.notice."""
    from auto_research.graph.runtime import _tell_human_of_fault
    from auto_research.harness.loop import HarnessFault
    from auto_research.hitl.edge import HumanEdge

    monitor = RunMonitor(run_id="r1", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    fault = HarnessFault(agent="reviewer", action="review", cause=RuntimeError("x"))
    assert asyncio.run(_tell_human_of_fault(fault, HumanEdge(None, monitor=monitor))) is False


def test_a_failing_channel_leaves_the_ui_answering_and_says_so(tmp_path):
    """Ruling 7: the channel's error is recorded, the UI shows a notice, and the UI's answer still arrives."""
    from auto_research.hitl.edge import HumanEdge

    class Broken:
        async def __call__(self, query):
            raise ConnectionError("telegram unreachable")

    monitor = RunMonitor(run_id="r2", jsonl_path=tmp_path / "m.jsonl", chatter=10)
    edge = HumanEdge(Broken(), monitor=monitor)

    async def go():
        query = HumanQuery(kind="blocked", message="m", asked_by="a")
        waiting = asyncio.create_task(edge(query))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if query.id in edge.open_ids():
                break
        await asyncio.sleep(0.05)
        assert not waiting.done()
        assert edge.answer(query.id, "from the UI")[0]
        return await waiting

    response = asyncio.run(go())
    assert response.answer == "from the UI" and response.source == "ui"
    notices = [r["data"]["text"] for r in read_rows(monitor.jsonl_path) if r["event"] == "hitl.notice"]
    assert any("telegram unreachable" in n and "answer here" in n for n in notices)


def test_the_check_refuses_auto_unknown_and_unavailable_channels_at_channel(tmp_path, monkeypatch):
    from auto_research import run_access

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    topology = run_access.default_topology()
    for channel in ("auto", "carrier_pigeon", "cli"):
        found = run_access.check({"question": "q"}, topology, channel)
        assert [p.path for p in found] == ["/channel"], channel
    unset = run_access.check({"question": "q"}, topology, "telegram")
    if "telegram" not in {c.name for c in run_access.channels() if c.available}:
        assert [p.path for p in unset] == ["/channel"] and "TELEGRAM_BOT_TOKEN" in unset[0].message
    assert run_access.check({"question": "q"}, topology, "ui") == []


def test_the_run_loads_dot_env_before_it_builds_its_human_channel(tmp_path):
    """[F31]: a channel configured only in ``.env`` starts; the CLI's handler is built after the file is read."""
    code = (
        "import os, sys, pathlib, auto_research.env as env\n"
        "env._ENV_FILE = pathlib.Path(sys.argv[1])\n"
        "from auto_research.graph import runtime\n"
        "seen = {}\n"
        "def spy(handler, channel):\n"
        "    seen['token'] = os.environ.get('AR_T1_PROBE')\n"
        "    raise SystemExit(0)\n"
        "runtime.resolve_handler = spy\n"
        "import asyncio\n"
        "try:\n"
        "    asyncio.run(runtime.run_research('q', human_channel='none', run_id='t1'))\n"
        "except SystemExit:\n"
        "    pass\n"
        "print(seen.get('token'))\n"
    )
    env_file = tmp_path / ".env"
    env_file.write_text("AR_T1_PROBE=present\n")
    done = subprocess.run([sys.executable, "-c", code, str(env_file)], capture_output=True, text=True, timeout=300,
                          env={**{k: v for k, v in os.environ.items() if k != "AR_T1_PROBE"},
                               "PYTHONPATH": str(SRC),
                               "AUTO_RESEARCH_RUNTIME_DIR": str(tmp_path / "rt")})
    assert done.stdout.strip().splitlines()[-1] == "present", done.stderr[-2000:]


def test_the_oracle_s_human_passes_the_edge(tmp_path):
    """Ruling 6: the oracle's drivers wire the person at the channel as ``run_research`` does, inside the edge."""
    from auto_research.hitl.edge import HumanEdge
    from tests.invariants import drivers

    run = drivers.Run(tmp_path, human=["ok"])
    assert isinstance(run.human_handler, HumanEdge) and run.human_handler.inner is run.human
