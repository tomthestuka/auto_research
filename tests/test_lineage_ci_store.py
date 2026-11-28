"""The lineage job on a real store's records (value boxes row 6; slow tier, user ruling Q6 2026-11-28).

The quick tier stands in for the store's records (``tests.fixtures.store_records``); here the CI
pipeline's real throwaway store (``store.ci.throwaway``: versitygw and Postgres) records what each
call read, its bracket reading the store's own access log and version listing. Receipts are minted
through production's one toolkit call path (``guard.receipts.guard_toolkit_call``) and a lead's
``turn_end`` judges a report citing them (``citations_lineage`` among its class's jobs). The same
script then runs on the stand-in, and both views must give the same judgment, so the stand-in the
quick tier rests on cannot drift from the store's records unnoticed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_report_jobs import _lead
from tests.test_value_boxes import MIRROR, UNIT, _Unit

pytestmark = pytest.mark.slow  # a store server per test


#: The roles the run's handles are named by when two runs' refusals are compared.
ROLES = ("<read>", "<wrote>", "<derived>", "<typed>", "<loose>", "<handed>")


def _judged(tmp_path: Path, unit: _Unit, record: dict, get, put, handed) -> tuple[list[str], str]:
    """A unit reads ``record`` through its tool (``get`` the tool's body), stores an object (``put``),
    takes the first result by ``$ref``, runs a tool given only a typed parameter (a choice, user
    ruling 6), one on a file the store did not hand out, and one handed the record that never reads it
    (``handed``); its lead-class report cites all six, ``turn_end`` judges it, and the citations of the
    last two are dropped for a second ``turn_end``. Returns the handles (in :data:`ROLES` order) and the
    refusal text."""
    from auto_research.agents.report_edit import WRITE_REPORT_TOOL

    unit.backend.answers.update(read=get, write=put, derive=lambda sent: {"value": 11.5},
                                typed=lambda sent: {"value": 7.25}, handed=handed)
    read = unit.call("read", {"src": record}).handle
    wrote = unit.call("write", {}).handle
    derived = unit.call("derive", {"ratios": {"$ref": f"{read}#/value"}}).handle
    typed = unit.call("typed", {"threshold": {"value": 2.0, "reason": "the brief's cut"}}).handle
    loose_file = unit.cwd / "loose.csv"
    loose_file.write_text("a,b\n1,2\n", encoding="utf-8")
    loose = unit.call("typed", {"csv_path": str(loose_file)}).handle
    unopened = unit.call("handed", {"src": record}).handle
    provider, _, _ = _lead(tmp_path, unit.store, source=UNIT)
    unread = (f"- The call on a loose file gives {{{{{loose}#/value}}}}.\n"
              f"- The call handed the record gives {{{{{unopened}#/value}}}}.\n")
    asyncio.run(provider.execute(WRITE_REPORT_TOOL, {"content": (
        "# summary\nAdjudicated.\n# status\nsucceeded\n# rework\nfalse\n# findings\n"
        f"- The read gives {{{{{read}#/value}}}}, the stored product {{{{{wrote}#/value}}}}; derived, "
        f"{{{{{derived}#/value}}}}; the typed-only call {{{{{typed}#/value}}}}.\n" + unread)}))
    refused = asyncio.run(provider.execute("turn_end", {"summary": "s"}))
    asyncio.run(provider.execute("edit_report", {"old_string": unread, "new_string": ""}))
    accepted = asyncio.run(provider.execute("turn_end", {"summary": "s"}))
    assert refused.is_error and not accepted.is_error, (refused.text, accepted.text)
    return [read, wrote, derived, typed, loose, unopened], refused.text


def _shape(handles: list[str], text: str) -> str:
    """The refusal with the run's handles named by role, so two runs compare."""
    for name, handle in zip(ROLES, handles):
        text = text.replace(handle, name)
    return text


def test_a_lineage_judgment_on_a_real_stores_records_matches_the_stand_in(tmp_path):
    """A value whose tool GET its pinned record (the store's access log), one whose tool PUT an object
    (the version listing), one derived from the first by ``$ref`` and one computed only from a typed
    parameter (a choice, user ruling 6) are accepted; a value of a call that read a file the store did
    not hand out, and one of a call handed the record that never read it, are refused under
    ``result · evidence``. The stand-in for the store's records, told what each tool read, gives
    the very same judgment."""
    import boto3
    from botocore.config import Config

    from auto_research.store import ci
    from auto_research.store.config import RemoteStore
    from tests.fixtures.reach import close_openers
    from tests.fixtures.store_records import StoreRecordsStandIn

    with ci.throwaway(RemoteStore(**MIRROR)) as made:
        env = made.env
        client = boto3.client("s3", endpoint_url=env["AWS_ENDPOINT_URL_S3"], region_name=env["AWS_REGION"],
                              aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                              aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                              config=Config(s3={"addressing_style": "path"}))
        seeded = made.store.admin_client("s3").put_object(Bucket="raw", Key="obs/0100/evt.fits", Body=b"events\n")
        record = {"store": "db", "bucket": "raw", "key": "obs/0100/evt.fits", "version_id": seeded["VersionId"]}

        def get(sent: dict) -> dict:
            src = sent["src"]
            body = client.get_object(Bucket=src["bucket"], Key=src["key"], VersionId=src["version_id"])
            return {"value": float(len(body["Body"].read()))}

        def put(sent: dict) -> dict:
            client.put_object(Bucket="products", Key="spec/0100/ab12/spec.pha", Body=b"spectrum\n")
            return {"value": 9.0}

        try:
            (real := tmp_path / "real").mkdir()
            on_store = _Unit(real, records=made.records)
            handles, text = _judged(real, on_store, record, get, put, lambda sent: {"value": 3.5})
            # The store's own records named what each call did: its access log the read, its version
            # listing the write.
            (read_input,) = [i for i in on_store.store.get(handles[0]).inputs if i.basis == "object"]
            assert (read_input.object.key, read_input.object.version_id) == (record["key"], record["version_id"])
            assert [w.key for w in on_store.store.get(handles[1]).writes] == ["spec/0100/ab12/spec.pha"]
        finally:
            close_openers()

    # The stand-in told what each tool GET, as the local store's access log tells the real view.
    stand_in = StoreRecordsStandIn(held=[record])

    def get_on_stand_in(sent: dict) -> dict:
        stand_in.read = [sent["src"]]
        return {"value": 7.0}

    def handed_on_stand_in(sent: dict) -> dict:
        stand_in.read = []
        return {"value": 3.5}

    def put_on_stand_in(sent: dict) -> dict:
        stand_in.wrote = [{"store": "db", "bucket": "products", "key": "spec/0100/ab12/spec.pha", "version_id": "v1"}]
        return {"value": 9.0}

    try:
        (stand := tmp_path / "stand_in").mkdir()
        stood, stood_text = _judged(stand, _Unit(stand, records=stand_in), record,
                                    get_on_stand_in, put_on_stand_in, handed_on_stand_in)
    finally:
        close_openers()

    read, wrote, derived, typed, loose, unopened = handles
    assert "result · evidence:" in text and "its chain reaches no store object" in text
    assert f"{{{{{loose}#/value}}}} is evidence from typed" in text and typed not in text
    # Handed a record is not reading it: the store's access log shows no GET by that call.
    assert f"{{{{{unopened}#/value}}}} is evidence from handed" in text
    assert read not in text and wrote not in text and derived not in text
    assert _shape(handles, text) == _shape(stood, stood_text)
