"""Deterministic tests for the launch-time preflight checklist.

The ``Preflight`` mechanics are tested with fake checks (no env/LLM); the real
author↔reviewer decorrelation check is exercised against the project config; the
human-channel ping is exercised with fake handlers.
"""

import asyncio
import re

import pytest

from auto_research.preflight import (
    Preflight,
    PreflightError,
    build_default_preflight,
)
from auto_research.sandbox import jail
from auto_research.sandbox.review import check_author_reviewer_decorrelation
from auto_research.schemas import HumanQuery, HumanResponse


def test_run_checklist_runs_every_check_in_order():
    order = []
    p = Preflight()
    p.register("a", lambda: order.append("a"))
    p.register("b", lambda: order.append("b"))

    asyncio.run(p.run_checklist())

    assert order == ["a", "b"]
    assert p.names() == ["a", "b"]


def test_run_checklist_awaits_async_checks():
    seen = []

    async def async_check():
        seen.append("async")

    p = Preflight()
    p.register("sync", lambda: seen.append("sync"))
    p.register("async", async_check)

    asyncio.run(p.run_checklist())
    assert seen == ["sync", "async"]


def test_run_checklist_aggregates_all_failures():
    p = Preflight()

    def bad_env():
        raise RuntimeError("missing OPENAI_API_KEY")

    async def bad_channel():
        raise RuntimeError("channel did not reply")

    p.register("required_env", bad_env)
    p.register("ok", lambda: None)
    p.register("human_channel", bad_channel)

    with pytest.raises(PreflightError) as excinfo:
        asyncio.run(p.run_checklist())

    msg = str(excinfo.value)
    assert "[required_env] missing OPENAI_API_KEY" in msg
    assert "[human_channel] channel did not reply" in msg


def test_run_checklist_passes_silently_when_all_ok():
    p = Preflight()
    p.register("noop", lambda: None)
    assert asyncio.run(p.run_checklist()) is None


def test_build_default_preflight_registers_known_checks():
    names = build_default_preflight().names()
    assert "required_env" in names
    assert "author_reviewer_decorrelation" in names
    assert "toolkit_contract" in names
    assert "toolkit_git_identity" in names
    assert "toolkit_branch_clean" in names
    assert "toolkit_manifests" in names
    assert "private_variables" in names
    # The toolkit contract must be validated before the git-identity check that assumes its root.
    assert names.index("toolkit_contract") < names.index("toolkit_git_identity")
    # The human-channel ping is only registered when a handler is resolved.
    assert "human_channel" not in names


def test_a_malformed_private_declaration_fails_the_launch(monkeypatch):
    """D19: `env_externals.<name>.private` is checked at launch, before any process starts."""
    from auto_research import env as app_env
    from auto_research.preflight import check_private_variables

    monkeypatch.setattr(app_env, "_orch_config", lambda: {"env_externals": {"tool": {"private": {"1BAD": ";"}}}})
    with pytest.raises(ValueError, match="VARIABLE: separator"):
        check_private_variables()


@pytest.mark.skipif(not jail.jail_available()[0], reason="the OS jail is required and bwrap cannot run here")
def test_a_declaration_the_activation_does_not_match_fails_the_launch(tmp_path, monkeypatch):
    """D19: the default environment's activation (sourced as its processes source it, by the shared
    launcher) must set each declared variable with its separator; a misspelt name or a wrong
    separator would isolate nothing."""
    import sys
    from pathlib import Path

    from auto_research import toolkit_contract
    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.preflight import check_private_variables
    from tests.fixtures import toolkit as fixture

    root = fixture.build_toolkit(tmp_path / "toolkit", env_base=Path(sys.prefix).name)
    (root / "envs" / fixture.ENV_ID / "activate.sh").write_text('export TOOLPARAMS="$HOME/params;/opt/tool/sys"\n')

    def configure(private):
        config = fixture.write_config(tmp_path / "config", root, analysis_prefix=Path(sys.prefix),
                                      env_externals={"tool": {"root": "/opt/tool", "private": private}})
        monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
        toolkit_contract.reset()

    configure({"TOOLPARAMS": ";"})
    check_private_variables()
    for private, says in (({"TOOLPARAM": ";"}, "TOOLPARAM: the default environment's activation leaves it unset"),
                          ({"TOOLPARAMS": "|"}, "without the separator '|'")):
        configure(private)
        with pytest.raises(RuntimeError, match=re.escape(says)):
            check_private_variables()
    toolkit_contract.reset()


def test_check_toolkit_contract(tmp_path, monkeypatch):
    import yaml

    from auto_research.config_paths import CONFIG_DIR_ENV
    from auto_research.toolkit_contract import check_toolkit_contract, reset

    (tmp_path / "toolkit" / "demo_utils").mkdir(parents=True)
    (tmp_path / "toolkit" / "demo_utils" / "__init__.py").write_text("", encoding="utf-8")
    for folder in (tmp_path / "toolkit", tmp_path / "toolkit" / "demo_utils"):  # the roles' briefings
        (folder / "README.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / "toolkit" / "envs" / "demo").mkdir(parents=True)
    (tmp_path / "toolkit" / "envs" / "demo" / "env.yaml").write_text("purpose: demo\n", encoding="utf-8")
    entry = {"name": "research_toolkit", "root": str(tmp_path / "toolkit"),
             "template_package": "demo_utils", "authoring_branch": "ai", "default_env": "demo"}

    def configure(index: int, config: dict) -> None:
        folder = tmp_path / f"config{index}"
        folder.mkdir()
        (folder / "orchestration.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        monkeypatch.setenv(CONFIG_DIR_ENV, str(folder))
        reset()

    # Declared, with its root and template package present → passes.
    configure(0, {"toolkits": [entry]})
    check_toolkit_contract()

    # No block → fails loudly naming it.
    configure(1, {})
    with pytest.raises(ValueError, match="toolkits"):
        check_toolkit_contract()

    # A root that is not a directory → fails.
    configure(2, {"toolkits": [entry | {"root": str(tmp_path / "nope")}]})
    with pytest.raises(RuntimeError, match="not a directory"):
        check_toolkit_contract()


def test_build_default_preflight_registers_channel_check_when_handler_present():
    async def handler(query: HumanQuery) -> HumanResponse:
        return HumanResponse(query_id=query.id, answer="ack")

    names = build_default_preflight(human_handler=handler).names()
    assert "human_channel" in names


def test_human_channel_check_green_only_when_reply_returns():
    from auto_research.hitl import make_human_channel_check

    async def replier(query: HumanQuery) -> HumanResponse:
        return HumanResponse(query_id=query.id, answer="live")

    async def empty(query: HumanQuery) -> HumanResponse:
        return HumanResponse(query_id=query.id, answer="   ")

    # A real reply → green.
    asyncio.run(make_human_channel_check(replier)())
    # An empty reply → fail.
    with pytest.raises(RuntimeError, match="empty reply"):
        asyncio.run(make_human_channel_check(empty)())
    # A timeout → fail.
    async def slow(query: HumanQuery) -> HumanResponse:
        await asyncio.sleep(1)
        return HumanResponse(query_id=query.id, answer="late")

    with pytest.raises(RuntimeError, match="did not reply"):
        asyncio.run(make_human_channel_check(slow, timeout_s=0.05)())


def test_the_ping_window_measures_only_the_humans_reply(monkeypatch):
    """D2 ruling: the connector's start-up (Telegram: getMe, deleteWebhook, setMyCommands, each
    up to the bot's 30 s read timeout) runs before the window; a slow start leaves the window to
    the reply, and a failing start fails with its own message."""
    from auto_research.hitl import TelegramHandler, make_human_channel_check
    from tests.test_hitl import _tg_update
    from tests.doubles import FakeTelegramApp

    class _SlowStart(FakeTelegramApp):
        async def initialize(self):
            await asyncio.sleep(0.3)  # the Bot API answering slowly at start-up

    handler = TelegramHandler(app=_SlowStart(), chat_id="555")

    async def _reply_when_asked():
        for _ in range(500):
            if handler._pending:
                break
            await asyncio.sleep(0.005)
        handler.on_message(_tg_update("live", reply_to_id=next(iter(handler._pending))))

    async def scenario():
        replier = asyncio.create_task(_reply_when_asked())
        await make_human_channel_check(handler, timeout_s=0.2)()  # shorter than the start-up
        await replier

    asyncio.run(scenario())

    class _BrokenStart(FakeTelegramApp):
        async def initialize(self):
            raise TimeoutError("getMe timed out")

    with pytest.raises(RuntimeError, match="did not start: TimeoutError: getMe timed out"):
        asyncio.run(make_human_channel_check(TelegramHandler(app=_BrokenStart(), chat_id="555"),
                                             timeout_s=5)())


def test_author_reviewer_decorrelation_passes_on_project_config():
    # Project config: coder = anthropic, analyst_colead = openai → decorrelated. No LLM call.
    check_author_reviewer_decorrelation()


def test_toolkit_git_identity_passes_when_set(tmp_path, monkeypatch):
    import subprocess

    from auto_research.sandbox import merge_flow

    repo = tmp_path / "research_toolkit"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "auto_research"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "auto-research@localhost"], cwd=repo, check=True)
    monkeypatch.setattr(merge_flow, "_resolve_toolkit_root", lambda: repo)
    merge_flow.check_toolkit_git_identity()  # no raise


def test_toolkit_git_identity_raises_when_unset(tmp_path, monkeypatch):
    import subprocess

    from auto_research.sandbox import merge_flow

    repo = tmp_path / "research_toolkit"
    repo.mkdir()
    # A repo-local config with no identity; global/system config redirected to empty files
    # so an ambient identity on the test host can't satisfy the check.
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty_global"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "empty_system"))
    monkeypatch.setattr(merge_flow, "_resolve_toolkit_root", lambda: repo)
    with pytest.raises(RuntimeError, match="no git commit identity"):
        merge_flow.check_toolkit_git_identity()


class _RecordingMonitor:
    """Minimal RunMonitor stand-in: captures (event, level, data) tuples."""

    def __init__(self, fail_on: str | None = None):
        self.events: list[tuple[str, int, dict]] = []
        self._fail_on = fail_on

    async def record(self, team, event, *, level, summary, actor=None, data=None):
        if self._fail_on and self._fail_on in event:
            raise RuntimeError("monitor is broken")
        self.events.append((event, level, dict(data or {})))


def test_preflight_records_every_check_onto_the_monitor():
    """The launch checklist belongs in the run ledger, not only terminal scrollback ([J1]a)."""
    preflight = Preflight()
    preflight.register("good", lambda: None)
    monitor = _RecordingMonitor()

    asyncio.run(preflight.run_checklist(monitor=monitor))

    names = [e for e, _, _ in monitor.events]
    assert names == ["preflight.good", "preflight.summary"]
    assert monitor.events[0][1] == 5           # a passing check is detail-level
    assert monitor.events[0][2]["ok"] is True
    assert monitor.events[1][2] == {"passed": 1, "total": 1, "failed": [], "warnings": []}


def test_preflight_records_failures_at_level_one_and_still_raises():
    """A failed check kills the launch, so it is recorded at the most significant level."""
    preflight = Preflight()
    preflight.register("good", lambda: None)

    def _bad():
        raise ValueError("nope")

    preflight.register("bad", _bad)
    monitor = _RecordingMonitor()

    with pytest.raises(PreflightError):
        asyncio.run(preflight.run_checklist(monitor=monitor))

    by_name = {e: (lvl, data) for e, lvl, data in monitor.events}
    assert by_name["preflight.good"][0] == 5
    assert by_name["preflight.bad"][0] == 1          # launch-killing
    assert by_name["preflight.bad"][1]["ok"] is False
    assert "nope" in by_name["preflight.bad"][1]["error"]
    # the tally is emitted even on failure, so the record shows how far it got
    assert by_name["preflight.summary"][1] == {
        "passed": 1, "total": 2, "failed": ["bad"], "warnings": []
    }


def test_preflight_monitor_fault_never_blocks_the_launch_decision():
    """Observability must not become the thing that stops a runnable launch ([J2] rationale)."""
    preflight = Preflight()
    preflight.register("good", lambda: None)

    asyncio.run(preflight.run_checklist(monitor=_RecordingMonitor(fail_on="preflight.")))

    # ...and a genuinely failing check still raises, monitor fault or not.
    def _bad():
        raise ValueError("nope")

    preflight.register("bad", _bad)
    with pytest.raises(PreflightError):
        asyncio.run(preflight.run_checklist(monitor=_RecordingMonitor(fail_on="preflight.")))


def test_preflight_without_monitor_is_unchanged():
    """Standalone callers (setup.py's smoke test) keep working with no monitor at all."""
    preflight = Preflight()
    preflight.register("good", lambda: None)
    asyncio.run(preflight.run_checklist())

def test_a_warning_check_does_not_block_the_launch_but_is_recorded():
    """A precondition can be satisfiable and unproven at once — a pairing configured correctly
    that has never run against the real service. Blocking that launch would be wrong; letting it
    pass silently would make a first-time failure look like a defect."""
    from auto_research.preflight import PreflightWarning

    monitor = _RecordingMonitor()
    preflight = Preflight()
    preflight.register("fine", lambda: None)

    def _unproven():
        raise PreflightWarning("never exercised live")

    preflight.register("unproven", _unproven)

    asyncio.run(preflight.run_checklist(monitor=monitor))  # must not raise

    events = {name: data for name, _, data in monitor.events}
    assert events["preflight.unproven"]["ok"] is True
    assert events["preflight.unproven"]["warning"] == "never exercised live"
    assert events["preflight.summary"]["warnings"] == ["[unproven] never exercised live"]
    # A warning is not a failure: the tally still counts every check as passed.
    assert events["preflight.summary"]["passed"] == 2


def test_a_warning_alongside_a_real_failure_still_fails_the_launch():
    from auto_research.preflight import PreflightWarning

    preflight = Preflight()
    preflight.register("unproven", lambda: (_ for _ in ()).throw(PreflightWarning("unproven")))
    preflight.register("broken", lambda: (_ for _ in ()).throw(ValueError("nope")))
    with pytest.raises(PreflightError) as excinfo:
        asyncio.run(preflight.run_checklist())
    assert "broken" in str(excinfo.value)
    assert "unproven" not in str(excinfo.value)


def test_a_retired_config_key_fails_the_launch(monkeypatch):
    """No aliases (D16): each retired `orchestration.yaml` key is named with what to do instead. The
    `agent_fs_allow` key the frozen installer still writes is read by nothing and refuses nothing
    (step 3, L1d: each unit's reach replaced it; `reach_excludes_repo` refuses a root over this
    repository, `/` included)."""
    from auto_research import env as app_env
    from auto_research.preflight import RETIRED_KEYS, build_default_preflight, check_config_keys

    assert "config_keys" in build_default_preflight().names()
    for allow in ([], ["/data"], ["/"]):
        monkeypatch.setattr(app_env, "_orch_config", lambda allow=allow: {"agent_fs_allow": allow})
        check_config_keys()
    monkeypatch.setattr(app_env, "_orch_config", lambda: {key: 1 for key in RETIRED_KEYS})
    with pytest.raises(RuntimeError) as refused:
        check_config_keys()
    for key, instruction in RETIRED_KEYS.items():
        assert f"`{key}` {instruction}" in str(refused.value)
    assert "`agent_os_jail` is retired (every runtime process runs in the jail); delete the key" in str(refused.value)


def test_no_shipped_orchestration_file_holds_a_retired_key():
    """The repository's ``orchestration.yaml`` and the template a person copies
    (``orchestration.yaml.example``) pass preflight ``config_keys``: neither holds a retired key."""
    from pathlib import Path

    import yaml

    from auto_research.preflight import RETIRED_KEYS

    config = Path(__file__).resolve().parents[1] / "config"
    for name in ("orchestration.yaml", "orchestration.yaml.example"):
        keys = set(yaml.safe_load((config / name).read_text(encoding="utf-8")) or {})
        assert not keys & set(RETIRED_KEYS), (name, sorted(keys & set(RETIRED_KEYS)))


def test_the_template_carries_every_key_of_the_shipped_configuration():
    """Row S (main, 12-03): the template a person copies (``orchestration.yaml.example``) names every
    top-level key the repository's ``orchestration.yaml`` sets, so a copied configuration runs with
    the same settings present (it once kept two retired compaction keys and lacked four live ones)."""
    from pathlib import Path

    import yaml

    config = Path(__file__).resolve().parents[1] / "config"
    shipped, template = (set(yaml.safe_load((config / name).read_text(encoding="utf-8")) or {})
                         for name in ("orchestration.yaml", "orchestration.yaml.example"))
    assert not shipped - template, sorted(shipped - template)


@pytest.mark.xfail(strict=True, reason="row LV6b-P (ui_e2e): no launch ping after an earlier check failed (main's #9)")
def test_the_launch_ping_is_not_sent_once_an_earlier_check_failed(tmp_path):
    """Main's ruling #9 (2026-12-08): a launch an earlier check already refused proves nothing by its ping, so
    the person is not asked: the channel receives nothing and the ``human_channel`` line says why, naming the
    checks that failed; the launch fails with those checks' errors."""
    from auto_research.hitl.edge import HumanEdge
    from auto_research.hitl.resolve import make_human_channel_check
    from auto_research.monitor import RunMonitor
    from auto_research.monitor.events import read_rows
    from tests.doubles import ScriptedHuman

    def broken() -> None:
        raise RuntimeError("the store does not answer")

    channel = ScriptedHuman(["here"], optional=True)
    ledger = tmp_path / "monitor.jsonl"
    monitor = RunMonitor(run_id="r9", jsonl_path=ledger, chatter=10)
    preflight = Preflight()
    preflight.register("store_servers", broken)
    preflight.register("human_channel", make_human_channel_check(HumanEdge(channel, monitor=monitor), timeout_s=5))
    with pytest.raises(PreflightError) as refused:
        asyncio.run(preflight.run_checklist(monitor=monitor))
    assert channel.queries == [], "no ping was sent"
    line = [r for r in read_rows(ledger) if r["event"] == "preflight.human_channel"]
    assert len(line) == 1 and "not sent: an earlier check failed (store_servers)" in str(line[0]["data"]), line
    assert "store does not answer" in str(refused.value)
