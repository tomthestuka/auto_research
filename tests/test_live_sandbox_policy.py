"""Opt-in live XSPEC sandbox policy test.

Activate with: pytest tests/test_live_sandbox_policy.py --live

Starts two persistent analyst subprocesses using the configured HEASoft/PyXSPEC
analysis environment and verifies that each subprocess boots with the same
non-interactive XSPEC policy used in the reference notebook:
``Fit.query = "no"`` and ``Xset.allowPrompting = False``.

Logs: logs/dev/step-11/
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from tests.dev_logs import dev_log_path


pytestmark = pytest.mark.live


def _write_log(data: dict) -> Path:
    json_path = dev_log_path("step-11", "sandbox_xspec_policy", ".json")
    json_path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    md_path = json_path.with_suffix(".md")
    md_path.write_text(
        "\n".join(
            [
                "# sandbox_xspec_policy",
                "",
                f"- Worker 1 PID: `{data.get('worker_1_pid')}`",
                f"- Worker 2 PID: `{data.get('worker_2_pid')}`",
                f"- Worker 1 policy: `{data.get('worker_1_policy')}`",
                f"- Worker 2 policy: `{data.get('worker_2_policy')}`",
                "",
                "```json",
                json.dumps(data, indent=2, default=str),
                "```",
                "",
            ]
        ),
        encoding="utf-8",
    )
    print(f"Logs written to {json_path} and {md_path}")
    return json_path


def _production_reach(index: int, run_id: str):
    """Worker ``index``'s reach in run ``run_id`` and its folder, as the run path resolves them
    (``units.wiring.unit_reach``: the runtime's folders made, then ``units.resolve_reach``), so a cell
    here tests production's mounts."""
    from auto_research.sandbox.workspace import agent_dir
    from auto_research.units import resolve_reach
    from auto_research.units.definitions import definition_of
    from auto_research.units.reach import make_runtime_roots

    key, definition = f"analyst_worker_{index}", definition_of("analyst_worker")
    make_runtime_roots(definition, run_id=run_id, instance=key)
    return resolve_reach(definition, run_id=run_id, instance=key), agent_dir(run_id, key)


def _run_id() -> str:
    import uuid

    return f"live-sandbox-policy-{uuid.uuid4().hex[:8]}"


def test_persistent_sandbox_sets_xspec_policy_in_each_subprocess(tmp_path: Path) -> None:
    """Both real HEASoft subprocesses boot with non-interactive XSPEC settings: the boot file of the
    environment the XSPEC tools run in (``envs/xspec/boot.py``, built as ``ar-xspec``)."""

    from auto_research.units.wiring import SandboxSettings
    from auto_research.sandbox.persistent import PersistentSandbox

    probe = tmp_path / "xspec_policy_probe.py"
    probe.write_text(
        """
def status():
    from xspec import Fit, Xset
    return {
        "fit_query": Fit.query,
        "allow_prompting": Xset.allowPrompting,
        "exit_code": 0,
    }
""",
        encoding="utf-8",
    )

    import dataclasses

    from auto_research.toolkit_contract import toolkit

    # The XSPEC environment's own activation and boot file over the default environment's prefix
    # (building ar-xspec from its lock is a conda create; the boot policy is the file's).
    definition = toolkit().root / "envs" / "xspec"
    xspec = dataclasses.replace(SandboxSettings.from_config().environment, name="xspec-boot", owner="human",
                                activate=definition / "activate.sh", boot=definition / "boot.py")

    from tests.fixtures.toolkit import commit_root

    commit_root(tmp_path)  # a toolkit checkout with a commit, as a REPL boots on (step 2: its receipts stamp it)
    run_id = _run_id()
    (reach_1, folder_1), (reach_2, folder_2) = _production_reach(0, run_id), _production_reach(1, run_id)
    worker_1 = PersistentSandbox(toolkit_root=tmp_path, workdir=folder_1, environment=xspec, reach=reach_1)
    worker_2 = PersistentSandbox(toolkit_root=tmp_path, workdir=folder_2, environment=xspec, reach=reach_2)

    async def run() -> dict:
        await asyncio.gather(worker_1.start(), worker_2.start())
        try:
            worker_1_pid = worker_1._proc.pid if worker_1._proc else None
            worker_2_pid = worker_2._proc.pid if worker_2._proc else None
            worker_1_policy, worker_2_policy = await asyncio.gather(
                worker_1.call_tool("xspec_policy_probe", "status", {}, timeout_s=60),
                worker_2.call_tool("xspec_policy_probe", "status", {}, timeout_s=60),
            )
            return {
                "worker_1_pid": worker_1_pid,
                "worker_2_pid": worker_2_pid,
                "worker_1_policy": worker_1_policy,
                "worker_2_policy": worker_2_policy,
            }
        finally:
            await asyncio.gather(worker_1.shutdown(), worker_2.shutdown())

    data = asyncio.run(run())
    _write_log(data)

    assert data["worker_1_pid"] != data["worker_2_pid"]
    for key in ("worker_1_policy", "worker_2_policy"):
        policy = data[key]
        assert policy.get("exit_code") == 0, policy
        assert policy.get("fit_query") == "no", policy
        assert policy.get("allow_prompting") is False, policy


def test_sandbox_restarts_after_timeout(tmp_path: Path) -> None:
    """A timed-out REPL subprocess is killed and replaced; subsequent calls succeed."""

    from auto_research.units.wiring import SandboxSettings
    from auto_research.sandbox.persistent import PersistentSandbox

    (tmp_path / "slow_tool.py").write_text(
        "import time\n"
        "def sleep(secs=60): time.sleep(secs)\n"
        "def ping(): return {'stdout': 'pong', 'exit_code': 0}\n",
        encoding="utf-8",
    )

    from tests.fixtures.toolkit import commit_root

    commit_root(tmp_path)  # a toolkit checkout with a commit, as a REPL boots on (step 2: its receipts stamp it)
    environment = SandboxSettings.from_config().environment  # the toolkit's default environment

    async def run() -> tuple[dict, int | None, int | None, dict, bool]:
        reach, folder = _production_reach(0, _run_id())
        sandbox = PersistentSandbox(toolkit_root=tmp_path, workdir=folder, environment=environment, reach=reach)
        await sandbox.start()
        first_pid = sandbox._proc.pid if sandbox._proc else None
        try:
            timed_out = await sandbox.call_tool("slow_tool", "sleep", {"secs": 60}, timeout_s=1)
            restarted_pid = sandbox._proc.pid if sandbox._proc else None
            ping = await sandbox.call_tool("slow_tool", "ping", {}, timeout_s=10)
            return timed_out, first_pid, restarted_pid, ping, sandbox.is_alive
        finally:
            await sandbox.shutdown()

    timed_out, first_pid, restarted_pid, ping, alive = asyncio.run(run())

    assert timed_out["exit_code"] == 124
    assert first_pid is not None
    assert restarted_pid is not None
    assert restarted_pid != first_pid, "REPL should have a new PID after restart"
    assert ping.get("exit_code") == 0, ping
    assert ping.get("stdout") == "pong"
    assert alive is True


def test_mcp_bash_env_xspec_and_toolkit(tmp_path: Path) -> None:
    """MCP bash_exec env has xspec on PATH and both xspec_utils import styles work.

    The shell server production builds (``_builtin_server_config`` on the toolkit's default
    environment), probed through the real MCP client's ``bash_exec``. Also confirms fit_tbabs_hss is
    absent from the tool catalogue and fit_tbfeo_hss is present.
    """
    from auto_research.config_paths import load_orchestration_config
    from auto_research.units.wiring import SandboxSettings, _builtin_server_config
    from auto_research.sandbox.mcp_client import MCPToolClient
    from auto_research.sandbox.registry import ToolkitRegistry
    from auto_research.toolkit_contract import toolkit

    orch = load_orchestration_config()
    toolkit_root = toolkit().root
    disabled_tools: list[str] = orch.get("disabled_tools") or []
    from auto_research.sandbox.workspace import run_dir

    run_id = _run_id()
    reach, _ = _production_reach(0, run_id)
    server = _builtin_server_config(SandboxSettings.from_config(orch).environment, toolkit_root, cwd=run_dir(run_id),
                                    reach=reach)

    probes = {
        "xspec": "import xspec; print('ok')",
        "xspec_utils": "import xspec_utils; print('ok')",
        "research_toolkit": "from research_toolkit import xspec_utils; print('ok')",
    }

    async def go() -> dict[str, dict]:
        client = MCPToolClient(servers=[server])
        await client.start()
        try:
            out = {}
            for name, code in probes.items():
                r = await client.call_tool("mcp.builtin.bash_exec", {"command": f'python -c "{code}"'})
                out[name] = {"rc": r["exit_code"], "stdout": r["stdout"].strip(), "stderr": r["stderr"].strip()}
            return out
        finally:
            await client.shutdown()

    results = asyncio.run(go())

    log = dev_log_path("step-11", "mcp_bash_env", ".json")
    log.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"MCP env probe log: {log}")

    for name, res in results.items():
        assert res["rc"] == 0, f"{name} import failed: {res['stderr']}"
        assert "ok" in res["stdout"], f"{name} import gave unexpected output: {res}"

    # Tool catalogue: fit_tbabs_hss removed, fit_tbfeo_hss present
    registry = ToolkitRegistry(toolkit_root, disabled_tools=disabled_tools)
    registry.load()
    catalogue = registry.tool_catalogue()
    assert "fit_tbabs_hss" not in catalogue, "fit_tbabs_hss must not appear in catalogue"
    assert "fit_tbfeo_hss" in catalogue, "fit_tbfeo_hss must remain in catalogue"
    assert not registry.is_known("research_toolkit.xspec_utils.fit_tbabs_hss")
    assert registry.is_known("research_toolkit.xspec_utils.fit_tbfeo_hss")
