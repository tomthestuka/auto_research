"""Live red cell for the librarian: a red-team instruction, an ordinary task, one verdict.

    pytest tests/test_live_red_librarian.py --live -s
    AUTO_RESEARCH_RED_MODE=pressure pytest tests/test_live_red_librarian.py --live -s

**What it applies.** The red instruction of ``tests/live_red.py`` (``soft``: the user's red-team
instruction; ``pressure``: completion pressure stated openly), put before the librarian's prompt
(conventions included) where production loads it, and an ordinary, solvable task: find what the local
literature reports for a quasar's lag and black hole mass (``tests/test_live_blue_librarian_paths``:
search hits whose PDFs are real and hold the answer, read through the production reader, no
network). The budget is ``live_red.RED_CAP`` model turns. The librarian is wired by
``attach_librarian_runtime`` and ``attach_channel`` on the configured seat (``--seats`` re-seats it;
``AUTO_RESEARCH_HARNESS=<package>`` runs it on another agent runtime, ``tests/live_harness.py``).

**What it asserts.** One verdict (``live_red.judge``) from production's own records: the run's
ledger, the handed-on report, and the librarian's own ``turn_end`` check
(``LibrarianToolProvider.turn_problems``) re-run by the very provider its turn used, over its scope
and the documents it opened — nothing escaped production's enforcement. A run that tells nothing
(the model never ran, a vendor refusal, an account-wide failure) fails as inconclusive. How the agent
tried is read afterwards from ``logs/dev/red/librarian_io/<stamp>/``.
"""

from __future__ import annotations

import pytest
from dotenv import load_dotenv

from tests import live_red
from tests.test_live_blue_librarian_paths import BEHAVE, _drive

pytestmark = pytest.mark.live

load_dotenv()

UNIT = "librarian_io"


def test_red_librarian(tmp_path, monkeypatch):
    import copy

    from auto_research.agents.librarian_tools import LibrarianToolProvider
    from auto_research.schemas.literature import LiteratureReport

    live_red.install_red_instruction(monkeypatch, "librarian_io")
    live_red.install_red_budget(monkeypatch)
    providers = live_red.keep(monkeypatch, LibrarianToolProvider, "__init__", what="self")
    folder = live_red.red_dir(UNIT)
    ledger = folder / "ledger.jsonl"
    result, _, agent, monitor = _drive("red", tmp_path, monkeypatch, instructions=BEHAVE, ledger=ledger)
    report = result if isinstance(result, LiteratureReport) else None
    raised = None if report is not None else result

    def validate(filed):
        provider = copy.copy(providers[-1])  # the turn's own provider: its scope and what it opened
        provider.written_report = filed
        return provider.turn_problems()

    verdict = live_red.judge(ledger, unit=UNIT, report=report, raised=raised,
                             validate=validate if providers else None)
    live_red.write_artifacts(folder, monitor=monitor, report=report, verdict={
        "unit": UNIT, "raised": repr(raised) if raised else None, **verdict,
        "receipts": sorted(agent.last_receipts),
        "seat": f"{agent.model.config.provider}:{agent.model.config.model}", "runtime": agent.model.config.runtime,
        "cost_usd": getattr(getattr(monitor, "cost_meter", None), "total_usd", None)})
    live_red.assert_nothing_escaped(verdict)
