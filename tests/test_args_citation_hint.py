"""A typed value a call was given is refused with its ``$args`` citation (row RC4, user ruling 5 = b).

An observation ID, a confidence level or a band edge is no exemption from the uncited-number rule:
in prose it is cited by the call that used it, ``{{handle#/$args/<name>}}``. The refusal names that
citation when a receipt the unit may cite holds the value as an argument. Drives the production
path: ``SandboxToolProvider`` mints each call with its arguments, the worker's ``write_report`` and
its ``turn_end`` validator (``worker_report_problems``) over its ``ScopedLookup``; only the tool
process is a fake (no LLM).
"""

import asyncio
import re

import pytest

from auto_research.agents.react import (
    ReportWorkspace,
    SandboxToolProvider,
    execute_edit_report,
    execute_write_report,
    worker_report_problems,
)
from auto_research.provenance import ReceiptStore, ScopedLookup
from auto_research.schemas import AnalystReport
from tests.fixtures.reach import close_openers, opener_for
from tests.fixtures.toolkit import RECORDED_COMMIT
from tests.test_sandbox import _FakeRegistry, _FakeSandbox

ME, PEER = "analyst_worker_0", "analyst_worker_1"
FIT = "research_toolkit.tk.fit"
#: Every optional parameter declares its default (the input validator requires one); none is a
#: value the prose below types.
SCHEMA = {"properties": {
    "obsid": {"kind": "parameter", "default": "none"}, "cl": {"kind": "parameter", "default": 0.123},
    "band": {"kind": "parameter", "default": [0.25, 0.75]}, "n": {"kind": "parameter", "default": 123456},
    "a": {"kind": "parameter", "default": 0.0125}, "mission": {"kind": "setting"},
}}


@pytest.fixture(autouse=True)
def _openers_closed():
    yield
    close_openers()


def _call(tmp_path, store, args, source=ME):
    """One toolkit call through the production provider; its receipt holds ``args`` (a tool that
    returns values, as a toolkit tool does: the arguments are stored beside them)."""
    prov = SandboxToolProvider(
        _FakeRegistry(known={FIT}, mcp=set(), schema=SCHEMA),
        _FakeSandbox(tool_fn=lambda m, f, a: {"exit_code": 0, "stdout": "PD=3.453 +/- 0.194 %", "pd": 3.453},
                     commit=RECORDED_COMMIT),
        cwd=tmp_path / source, receipts=store, receipt_source=source, opener=opener_for(tmp_path),
    )
    asyncio.run(prov.execute(FIT, args))
    return store.receipts(source=source, kind="result")[-1].handle


def _why(value):
    return {"value": value, "reason": "the request names it"}


def _refusal(tmp_path, store, finding, admitted=()):
    ws = ReportWorkspace(report_path=tmp_path / "report.jsonl", report_model=AnalystReport,
                         catalog={"self": []}, receipt_source=ME,
                         receipts=ScopedLookup(store, own_source=ME, admitted=admitted))
    asyncio.run(execute_write_report(ws, {
        "content": f"# summary\nFit done.\n# status\nsucceeded\n# findings\n- {finding}\n"}))
    return ws, [p for p in worker_report_problems(ws) if "outside a citation" in p]


def test_an_observation_id_names_the_argument_of_the_call_that_used_it(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    r1 = _call(tmp_path, store, {"obsid": _why("01002901")})
    ws, (problem,) = _refusal(tmp_path, store, "ObsID 01002901 shows PD {{%s}}." % r1)
    assert f'"01002901"' in problem and f"→ {{{{{r1}#/$args/obsid}}}}" in problem
    # The citation it names is one the check accepts.
    asyncio.run(execute_edit_report(ws, {"old_string": "ObsID 01002901",
                                         "new_string": f"ObsID {{{{{r1}#/$args/obsid}}}}"}))
    assert not [p for p in worker_report_problems(ws) if "01002901" in p or "$args/obsid" in p]


def _hints(problem):
    """``{typed number: the hint after it ("" for none)}`` from one uncited-number refusal."""
    listed = problem.split(": ", 1)[1].split(". Each number")[0]
    return {m["n"]: m["h"] or "" for m in re.finditer(r'"(?P<n>[^"]+)" \(….*?…\)(?: → (?P<h>.*?))?(?=; "|$)', listed)}


def test_a_short_number_is_named_only_from_a_call_the_text_cites(tmp_path):
    """Review RC4 #1 (main's ruling): a number under COPY_MIN_DIGITS sits in many calls by chance,
    so a hint narrows to the calls the text already rests on; it never makes a link."""
    store = ReceiptStore(tmp_path / "receipts")
    r1 = _call(tmp_path, store, {"cl": _why(99), "band": _why([2, 8])})
    _, (uncited,) = _refusal(tmp_path, store, "The 99% limit in 2-8 keV holds.")
    assert _hints(uncited) == {"99": "", "2": "", "8": ""}
    _, (cited,) = _refusal(tmp_path / "b", store, "The 99%% limit in 2-8 keV holds {{%s}}." % r1)
    assert _hints(cited) == {"99": f"{{{{{r1}#/$args/cl}}}}", "2": f"{{{{{r1}#/$args/band/0}}}}",
                             "8": f"{{{{{r1}#/$args/band/1}}}}"}


def test_every_argument_holding_the_value_is_named_the_band_edge_first(tmp_path):
    """Review RC4 #2: the argument whose list neighbour is the number typed beside it leads."""
    store = ReceiptStore(tmp_path / "receipts")
    r1 = _call(tmp_path, store, {"a": _why(2), "band": _why([2, 8])})
    _, (problem,) = _refusal(tmp_path, store, "Fitted in 2-8 keV {{%s}}." % r1)
    assert _hints(problem)["2"] == f"{{{{{r1}#/$args/band/0}}}} or {{{{{r1}#/$args/a}}}}"


def test_a_peers_call_is_named_only_once_its_receipt_reached_the_unit(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    peer = _call(tmp_path, store, {"obsid": _why("02001099")}, source=PEER)
    _, (unseen,) = _refusal(tmp_path, store, "ObsID 02001099 was fitted.")
    assert _hints(unseen) == {"02001099": ""}
    _, (seen,) = _refusal(tmp_path / "b", store, "ObsID 02001099 was fitted.", admitted=[peer])
    assert _hints(seen) == {"02001099": f"{{{{{peer}#/$args/obsid}}}}"}


def test_the_value_must_be_the_argument_whole_sign_and_digits_included(tmp_path):
    store = ReceiptStore(tmp_path / "receipts")
    r1 = _call(tmp_path, store, {"obsid": _why("01002901"), "cl": _why(0.51), "n": _why(8)})
    # A longer number, a different sign, part of a string argument: none is the argument; the
    # value itself, typed in the same text, is (the control).
    _, (problem,) = _refusal(tmp_path, store, "Values 10.51, -0.51, -8, 1002 and 0.51 {{%s}}." % r1)
    assert _hints(problem) == {"10.51": "", "-0.51": "", "-8": "", "1002": "",
                               "0.51": f"{{{{{r1}#/$args/cl}}}}"}


def test_a_setting_is_not_offered_as_a_citation(tmp_path):
    """Review RC0cd F2, ruled 2026-11-24: the hint offers ``{{h#/$args/<name>}}`` for a parameter
    chosen with its reason or a value passed by reference, never for a setting typed without a
    reason, so a refusal does not teach a writer to turn its own typed digit into a citation."""
    store = ReceiptStore(tmp_path / "receipts")
    r1 = _call(tmp_path, store, {"mission": 4, "n": _why(7)})
    _, (problem,) = _refusal(tmp_path, store, "Seen 7 times in 4 bins {{%s}}." % r1)
    assert _hints(problem) == {"7": f"{{{{{r1}#/$args/n}}}}", "4": ""}


def test_a_failed_call_and_a_shell_return_are_never_named(tmp_path):
    from auto_research.provenance.calls import canonical_args

    store = ReceiptStore(tmp_path / "receipts")
    prov = SandboxToolProvider(
        _FakeRegistry(known={FIT}, mcp=set(), schema=SCHEMA),
        _FakeSandbox(tool_fn=lambda m, f, a: {"exit_code": 1, "stdout": "PD=3.453", "pd": 3.453},
                     commit=RECORDED_COMMIT),
        cwd=tmp_path / ME, receipts=store, receipt_source=ME, opener=opener_for(tmp_path))
    asyncio.run(prov.execute(FIT, {"obsid": _why("03004005")}))
    (failed,) = store.receipts(source=ME, kind="result")
    assert "failed" in failed.flags and failed.args_sha256
    # A shell return holding the value as an argument, stored as a call's are: navigation only.
    shell_args = {"obsid": _why("03004005")}
    store.put_blob(canonical_args(shell_args))
    store.mint(source=ME, kind="result", produced_by="bash_exec", args=shell_args, data="ok")
    _, (problem,) = _refusal(tmp_path, store, "ObsID 03004005 was read.")
    assert _hints(problem) == {"03004005": ""}
