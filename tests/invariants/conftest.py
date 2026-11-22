"""Fixtures every freeze test takes; ``tests/conftest.py``'s isolation fixtures apply as well."""

from __future__ import annotations

import asyncio

import pytest

from tests.invariants import drivers


@pytest.fixture(autouse=True)
def _no_tracing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Model calls are traced to no service: the scripted provider network is the only one."""
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")


@pytest.fixture(autouse=True, params=drivers.LEGS)
def leg(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Every clause runs on both legs (Phase 3 step 3, rulings R5, R7): our own loop
    (``auto_research``) and the scripted agent runtime driven by production's ``SessionDriver``
    through the real door (``scripted``). The test bodies are the same; a :class:`drivers.Run`
    opens on the leg (``drivers.LEG``) unless it names one. On the session leg a role on our own loop
    there too (the lead) is skipped, and so is a run with the coding pipeline (``drivers.Run``): the
    ``auto_research`` leg runs them. A clause that is genuinely the leg's own is a strict xfail
    there (:data:`LEG_SPECIFIC`)."""
    monkeypatch.setattr(drivers, "LEG", request.param)
    reason = LEG_SPECIFIC.get(request.param, {}).get(request.node.originalname)
    role = getattr(getattr(request.node, "callspec", None), "params", {}).get("role")
    if request.param == drivers.SESSION_LEG and role is not None and drivers.on_own_loop(role):
        pytest.skip(drivers.DUPLICATE_ON_SESSION)
    if reason:
        request.applymarker(pytest.mark.xfail(strict=True, reason=reason))
    return request.param


#: Per leg, the clauses whose test states our loop's own behaviour, which the leg cannot show, and
#: why (test name → reason).
LEG_SPECIFIC: dict[str, dict[str, str]] = {
    drivers.SESSION_LEG: {
        "test_a_call_to_a_tool_the_unit_does_not_declare_is_rejected_and_mints_no_receipt": (
            "a name the door does not serve never reaches the door on a session: the runtime "
            "answers it in its own words (tests.runtimes.NO_SUCH_NATIVE), logged as its own tool "
            "(R3), not with the harness's 'no such tool found'"),
    },
}


@pytest.fixture(scope="session")
def _shared_chains() -> dict:
    return {}


@pytest.fixture
def approved_chain(_shared_chains: dict, tmp_path_factory: pytest.TempPathFactory, leg: str) -> drivers.Chain:
    """One approved coding link (:func:`drivers.run_chain` with its defaults: the gate passes, the
    co-lead approves, one commit), run once per session by the first test that takes it, under that
    test's isolation fixtures, and shared read-only. Take it as a test argument, so it is built
    before any patch of the test's own is active; read it and never change it (its run, receipts and
    actors' records are live objects). A test that varies the chain runs its own (``run_chain``).
    One chain per leg (its worker's turn runs on the leg)."""
    if leg not in _shared_chains:
        try:
            _shared_chains[leg] = asyncio.run(drivers.run_chain(tmp_path_factory.mktemp(f"approved_chain_{leg}")))
        except (Exception, drivers.ScriptError) as exc:
            _shared_chains[leg] = exc
            raise
    chain = _shared_chains[leg]
    if isinstance(chain, BaseException):
        raise RuntimeError("the shared approved chain failed in an earlier test") from chain
    return chain
