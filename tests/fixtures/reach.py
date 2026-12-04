"""Reaches and openers for a REPL, a shell server or a provider a test starts on its own, outside any unit.

``PersistentSandbox`` and ``units.wiring._builtin_server_config`` take a reach (``units.Reach``) and
have no default, so no caller gets a jail it did not name (step 3, L1c). A test of the process itself
names the smallest one: its own folder written, nothing else read (the toolkit and the environment
are bound by the process whatever the reach)."""

from __future__ import annotations

from pathlib import Path

from auto_research.units import Reach


def own_folder(workdir: str | Path, *, read: tuple[str | Path, ...] = ()) -> Reach:
    """A reach writing ``workdir`` alone and reading ``read``."""
    return Reach(read=tuple(Path(p) for p in read), write=(Path(workdir),))


def own_runtime_dir(monkeypatch, folder: str | Path) -> Path:
    """Point this test's runtime dir at ``folder`` (``env.RUNTIME_DIR_ENV``, through ``monkeypatch``),
    its bytecode cache (``<runtime>/pycache``, ``sandbox.envs.bytecode_cache``) the session's, as a
    configured runtime dir keeps one across runs: seeded once per environment state, not once per test
    (row TT). The cache is content-addressed by environment fingerprint and read-only to every jail, so
    no test changes what another reads; a test of the cache itself keeps a cache of its own. Returns
    ``folder``."""
    import os

    from auto_research.env import RUNTIME_DIR_ENV

    folder = Path(folder)
    shared = os.environ.get(RUNTIME_DIR_ENV)
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(folder))
    if shared and Path(shared).resolve() != folder.resolve():
        (Path(shared) / "pycache").mkdir(parents=True, exist_ok=True)
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder / "pycache").exists():
            (folder / "pycache").symlink_to(Path(shared) / "pycache")
    return folder


#: The openers :func:`opener_for` started, closed by :func:`close_openers`.
_OPENERS: dict[str, "object"] = {}


def opener_for(*read: str | Path):
    """A unit's opener (``sandbox.opener.Opener``, real: a jailed process on the host's python3)
    reading ``read`` alone, with an empty ``/tmp`` of its own; one per set of roots until
    :func:`close_openers`. For a test that builds a provider outside any unit: its reads and its
    calls' input hashing and products go through it, as a unit's do."""
    from auto_research.sandbox.opener import Opener

    key = "\0".join(str(Path(p)) for p in read)
    if key not in _OPENERS:
        _OPENERS[key] = Opener.for_unit(read=tuple(Path(p) for p in read), tmp=None, label="opener-test")
    return _OPENERS[key]


def close_openers() -> None:
    """Close every opener :func:`opener_for` made."""
    while _OPENERS:
        _OPENERS.popitem()[1].close()
