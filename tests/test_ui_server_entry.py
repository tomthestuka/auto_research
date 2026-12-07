"""``python -m ui.server`` (step 6b, row S0): run from the repository root, it serves on 127.0.0.1 only
and prints the one URL that signs the browser in; it takes no host. Slow: a real server process."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.slow, pytest.mark.xfail(strict=True, reason="row S0: python -m ui.server not built")]

REPO = Path(__file__).resolve().parents[1]


def _listening(port: int) -> list[str]:
    """The local addresses listening on ``port`` (``/proc/net/tcp`` and ``tcp6``, state 0A)."""
    found = []
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(table).read_text().splitlines()[1:]:
            local, state = line.split()[1], line.split()[3]
            address, hex_port = local.rsplit(":", 1)
            if state == "0A" and int(hex_port, 16) == port:
                found.append(address)
    return found


def test_the_server_binds_loopback_only_and_prints_its_sign_in_url():
    import httpx

    from tests.ports import free_ports

    (port,) = free_ports(1)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO)])}
    process = subprocess.Popen([sys.executable, "-m", "ui.server", "--port", str(port)], cwd=REPO, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        url = None
        deadline = time.monotonic() + 30
        while url is None and process.poll() is None and time.monotonic() < deadline:
            line = process.stdout.readline()
            if f"http://127.0.0.1:{port}/auth?token=" in line:
                url = line[line.index("http://"):].split()[0]
        assert url, "the sign-in URL was printed"
        while not _listening(port) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert _listening(port) == ["0100007F"], "bound to 127.0.0.1 alone"
        answer = httpx.get(url, follow_redirects=False)
        assert answer.status_code == 303 and "set-cookie" in answer.headers
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_the_entry_takes_no_host():
    answer = subprocess.run([sys.executable, "-m", "ui.server", "--host", "0.0.0.0"], cwd=REPO,
                            env={**os.environ, "PYTHONPATH": os.pathsep.join([str(REPO / "src"), str(REPO)])},
                            capture_output=True, text=True, timeout=60)
    assert answer.returncode == 2 and "unrecognized arguments: --host" in answer.stderr
