"""Finished runs the UI server's tests read (step 6b, ``tmp_plan_module_ui_server.md``; main's ruling 10:
production-written ledgers): ``run_research`` on the fixture toolkit with the provider network scripted
(``tests/test_spawn.py``'s scaffold), its ledger where production keeps it (``run_access.ledger_path``), so
``auto_research.run_access`` reads the run as it reads any. Each returns the ledger's rows."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from tests.test_spawn import _launch, _research_run

#: The id the scaffold runs under.
RUN_ID = "spawn-run"


def _rows() -> list[dict]:
    from auto_research import run_access
    from auto_research.monitor.events import read_rows

    return list(read_rows(run_access.ledger_path(RUN_ID)))


def _ledger_options() -> dict:
    from auto_research import run_access

    return {"monitor_jsonl": run_access.ledger_path(RUN_ID)}


def spawn_run(tmp_path, monkeypatch, *, formats: Sequence[str] = ()) -> list[dict]:
    """The reviewer spawns ``band_worker``, waits, and files; the worker runs a toolkit tool and files.
    The worker's first call waits until the reviewer has asked for ``wait_for_reply``, so a cut at the
    reviewer's wait finds the worker still working (by construction). ``formats``: the report's published
    formats (none by default; ``["html"]`` publishes ``report.html``)."""
    from tests.invariants.drivers import handles_in, handles_shown, report_content, tool_named
    from tests.fixtures.store_records import RECORD as STORE_RECORD

    reviewer_net, child_net, product, run_id = _research_run(tmp_path, monkeypatch)
    brief = f"Run the band position-angle summary on {product} and report the band ratio it returns."
    waiting = asyncio.Event()

    def wait(sent):
        waiting.set()
        return ("wait_for_reply", {"timeout_s": 120})

    async def run_tool(sent):
        await waiting.wait()
        return (tool_named(sent, "band_pa_summary"), {"csv_path": str(product), "src": dict(STORE_RECORD)})

    reviewer_net.load([
        ("spawn", {"definition": "analyst", "name": "band_worker", "brief": brief}),
        wait,
        lambda sent: ("write_report", {"content": report_content(
            "reviewer", claim=f"The band ratio is {{{{{handles_in(sent.user_text(), 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    child_net.load([
        run_tool,
        lambda sent: ("write_report", {"content": report_content(
            "worker", claim=f"The band ratio is {{{{{handles_shown(sent, 'band_worker', 'r')[0]}#/ratio}}}}.")}),
        ("turn_end", {"summary": "filed"}),
    ])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, report_formats=list(formats),
                                         **_ledger_options()), timeout=300))
    return _rows()


def human_run(tmp_path, monkeypatch) -> list[dict]:
    """The reviewer asks the human a question and waits for the reply; it files; the router sends its
    report; the human ends the run."""
    from tests.doubles import ScriptedHuman
    from tests.invariants.drivers import CLAIM, report_content

    reviewer_net, _child_net, _product, run_id = _research_run(tmp_path, monkeypatch)
    reviewer_net.load([
        ("message", {"to": "human", "text": "Which energy band should the ratio use?"}),
        ("wait_for_reply", {"timeout_s": 120}),
        ("write_report", {"content": report_content("reviewer", claim=CLAIM)}),
        ("turn_end", {"summary": "filed"}),
    ])
    human = ScriptedHuman(["Use the 2-8 keV band.", "done"])
    asyncio.run(asyncio.wait_for(_launch(reviewer_net, run_id, tmp_path, human=human, **_ledger_options()),
                                 timeout=300))
    assert not human.errors
    return _rows()
