"""Contract tests of the stateful doubles (ruled 2026-12-01, row T1): one scenario run against the double
and against the real class, asserting what the code under test reads of either (SWE at Google ch. 13,
"a fake must have its own tests ... run against both the real implementation and the fake").

Full tier (``slow``, by file in ``tests/conftest.py``): the real sides start a git worktree and a store.
A double whose real side cannot run here (a vendor's network, a person) is held to the real class's
signatures only (``tests/test_doubles.py``).
"""

from __future__ import annotations

import asyncio

import pytest

from tests.doubles import StoreRecordsStandIn, StubSession
from tests.test_store_records import world  # noqa: F401 — fixture: a real store and a unit's records
from tests.test_store_servers import _no_dotenv, make_store  # noqa: F401 — fixtures


# ── the coding chain's session (``StubSession`` ↔ ``merge_flow.AuthoringSession``) ─────────


def _session_state(session) -> dict:
    """What the chain reads of a session to close its link (``units.pipeline._close_current``,
    ``authoring_result``, the submit tool's "already committed" branch)."""
    return {"committed": session.last_commit_sha is not None, "pending": session.pending_changes(),
            "fields": all(hasattr(session, f) for f in ("tool_spec", "branch", "last_gate", "last_review",
                                                        "submits_used", "submit_cap"))}


def test_the_stub_session_is_a_real_session_after_its_commit_or_its_uncommitted_close(tmp_path):
    """A real session holds no commit until its commit step lands, then holds one with nothing pending;
    one that closes uncommitted holds none. ``StubSession`` stands for the session after either end
    (``status="committed"`` / ``"failed"``), never for one a submit still has to land: a chain driven
    through ``submit_for_review`` runs the real session (``tests.doubles.fake_coder``)."""
    from tests.test_merge_flow import _coder_edits, _f1_session, _spec, _toolkit_repo

    repo = _toolkit_repo(tmp_path / "a")
    real = _f1_session(tmp_path / "a", repo)
    assert _session_state(real)["committed"] is False, "a real session holds a commit before its commit step"
    _coder_edits(real.worktree)
    asyncio.run(real.commit("land it"))
    committed = _session_state(real)
    asyncio.run(real.aclose())

    repo = _toolkit_repo(tmp_path / "b")
    unlanded = _f1_session(tmp_path / "b", repo)
    _coder_edits(unlanded.worktree)
    asyncio.run(unlanded.aclose())
    failed = _session_state(unlanded)

    assert committed == _session_state(StubSession(_spec(), status="committed", sha="0123456789ab"))
    assert failed == _session_state(StubSession(_spec(), status="failed", sha="0123456789ab"))
    assert committed["committed"] and not failed["committed"] and not committed["pending"]


# ── the stores' records (``StoreRecordsStandIn`` ↔ ``store.records.StoreRecords``) ─────────


def _records_answers(records, held: dict, absent_key: str) -> dict:
    """What the input validator asks a unit's view of the stores' records: the version a record without
    one is pinned to, whether a held version and an unheld one can be read, and an absent object."""
    from auto_research.provenance.inputs import NoSuchRecord

    out = {"pinned": records.current_version(held["store"], held["bucket"], held["key"]),
           "held_problem": records.version_problem("src", held),
           "unheld_problem": isinstance(records.version_problem("src", {**held, "version_id": "nope"}), str)}
    try:
        records.current_version(held["store"], held["bucket"], absent_key)
        out["absent"] = "answered"
    except NoSuchRecord:
        out["absent"] = "NoSuchRecord"
    return out


def test_the_store_records_stand_in_answers_the_input_validator_as_the_real_records_do(world):  # noqa: F811
    """One held object: the real records (a unit's, over a real store) and the stand-in holding the same
    version answer the validator's questions alike."""
    version = world.seed("k/s1/contract.txt")
    held = {"store": "db", "bucket": "data", "key": "k/s1/contract.txt", "version_id": version}
    real = _records_answers(world.records, held, "k/s1/absent.txt")
    stand_in = _records_answers(StoreRecordsStandIn(held=[held]), held, "k/s1/absent.txt")
    assert real == stand_in == {"pinned": version, "held_problem": None, "unheld_problem": True,
                                "absent": "NoSuchRecord"}, (real, stand_in)


# ── the live cells' fake coder (``fake_coder``) inside production's own session ─────────────


@pytest.mark.parametrize("runtime", ["claude-agent-sdk", "openai-codex"])
def test_fake_coder_takes_every_coder_turn_of_a_production_session_on_either_runtime(runtime, tmp_path,
                                                                                    monkeypatch):
    """A session built as production builds it (``build_authoring_session``, no client given) on a coder
    member of either runtime connects, drives and closes with the fake answering each turn, editing
    nothing: the live cells relying on it (A8 chain planning, the vendor cell) never reach a real coder,
    and the session around it is production's."""
    from auto_research.models.types import RoleModelConfig
    from tests.doubles import IDLE_CODER_TEXT, fake_coder
    from tests.test_merge_flow import _direct_session, _git, _toolkit_repo

    member = {"claude-agent-sdk": RoleModelConfig(name="c", provider="anthropic", model="claude-sonnet-5",
                                                  harness="claude-agent-sdk"),
              "openai-codex": RoleModelConfig(name="c", provider="openai", model="gpt-5.6-terra",
                                              harness="openai-codex")}[runtime]
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    program = fake_coder(monkeypatch)
    repo = _toolkit_repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "ai")  # the authoring branch
    session = _direct_session(tmp_path, repo, coder=member, sdk_client_factory=None)

    async def turn() -> str:
        await session.connect()
        try:
            return await session.drive("Build the tool the brief names.")
        finally:
            await session.aclose()

    reply = asyncio.run(turn())
    assert IDLE_CODER_TEXT in reply and len(program.sent) == 1 and "Build the tool" in program.sent[0]
    assert not session.pending_changes() and session.last_commit_sha is None

