"""Session-wide test options: which tests run, and which seats a live test measures.

**Live tests are opt-in.** A test marked ``live`` calls a real provider, the network or an external
service, and is skipped unless ``--live`` is passed; the plain run is the deterministic suite. Mark a
whole module with ``pytestmark = pytest.mark.live``, or one test with ``@pytest.mark.live`` where a
module mixes both. Spend is chosen by path and ``-k``::

    pytest tests/test_live_blue_channel.py --live -s -k matrix

``-m "not live"`` drops the live tests from the report instead of skipping them.

**Test tiers** (CLAUDE.md §10). *Quick* tests are unmarked: in-process, no real server, gateway, network
or long wait. *Full* tests carry ``slow``: they start real servers or jailed runs (CI pipeline runs,
data-store servers, environment builds, launch) or wait on purpose; the files in ``SLOW_FILES`` and the
tests in ``SLOW_TESTS`` are marked here by path, so their own files stay untouched. *Live* tests carry ``live`` (above). Every new test lands in one tier::

    pytest tests -m "not live and not slow" --ignore=tests/invariants -n 4   # quick tier, while building
    pytest tests -m "not live" -n 4                                         # full suite (oracle included)
    pytest tests/invariants -n 4                                            # the oracle alone

The marker only selects: a plain run collects and runs exactly the same tests as without it.

**Seats.** Every live test that drives a real role resolves its model the way production does, so
it measures whatever the machine-local configuration names. ``--seats`` (or ``AUTO_RESEARCH_SEATS``) points the
whole session at a configuration directory whose ``models.yaml`` names different members (its
``topology.yaml`` re-pinning the configured team's seats on an overridden role), leaving every other
configured fact byte-identical. No test needs to know::

    AUTO_RESEARCH_SEATS='analyst=openai:gpt-5.6-terra,reviewer=dashscope:qwen3.8-max' \\
        pytest tests/test_live_figure_vision.py --live -s

    pytest tests/test_live_read_file.py --live \\
        --seats 'analyst=anthropic:claude-sonnet-5|dashscope:qwen3.7-plus'

**Absent, the seat override does nothing at all** — no directory is written, and the suite
resolves the repository's own ``config/`` exactly as before. (The isolation fixtures below always
run: the runtime dir, agent environments and the parse cache live in temporary folders.) That is deliberate: a
conftest is in front of every test in the tree, so its inactive path has to be a no-op rather than
a subtly different default. ``tests/test_seat_overrides.py`` pins both halves.

The override is applied for the whole session rather than per test because the seam is an
environment variable that subprocesses inherit: a sandbox REPL, an author harness or a gate test
runner spawned mid-test reads it too, and switching it under a running child would configure the
parent and the child differently.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
import sys

import pytest

#: Tests trace to no service (step 4a): set before anything imports the runtime, so no ``.env``
#: load (``load_dotenv(override=False)``) can switch tracing back on, and inherited by every child
#: process. ``LANGCHAIN_TRACING_V2`` is the codebase's switch (``observability.tracing``) and the one
#: LangSmith reads first once ``LANGSMITH_TRACING_V2`` is empty (LangSmith skips empty values); a live
#: test that wants traces sets ``LANGCHAIN_TRACING_V2=true`` itself (``test_live_langsmith``).
TRACING_OFF = {"LANGCHAIN_TRACING_V2": "false", "LANGSMITH_TRACING_V2": "",
               "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING": "false"}
os.environ.update(TRACING_OFF)
#: litellm's import loads a ``.env`` (``dotenv.load_dotenv()`` unless ``LITELLM_MODE`` is not ``DEV``),
#: found from the cwd in an xdist worker (whose ``__main__`` has no file): the checkout's real keys would
#: enter whichever test first imports it. Tests read no ``.env`` but a live test's (``_dotenv_for_live_tests``).
os.environ["LITELLM_MODE"] = "PRODUCTION"
#: litellm's import fetches its live price map unless told to read the one bundled with the pinned
#: version: tests price at that bundled map (deterministic, no network at import; user ruling 2026-12-02).
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

from auto_research.config_paths import CONFIG_DIR_ENV  # noqa: E402 — after the tracing switch
from tests.seats import SEATS_ENV, parse_seats, write_config_dir  # noqa: E402


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--seats",
        action="store",
        default=None,
        metavar="ROLE=PROVIDER:MODEL[,...]",
        help=(
            "Override which model sits in which role for this session, e.g. "
            "'reviewer=openai:gpt-5.6-terra,analyst=anthropic:claude-sonnet-5|"
            "dashscope:qwen3.7-plus'. Members of one role are separated by '|'; a role the registry "
            "does not hold is refused. Overrides models.yaml, and re-pins the configured team's seats "
            "on an overridden role (topology.yaml); every other configured fact is copied unchanged."
        ),
    )
    parser.addoption("--live", action="store_true", default=False,
                     help="also run the tests marked live (real providers, network, external services)")


#: The full tier by file (profile 2026-11-21, step 4a): their tests start real servers or jailed runs (CI
#: pipeline runs, data-store servers, environment builds, launch), so they are marked ``slow`` by path and
#: ``-m "not slow"`` gives the quick tier. A file here keeps running in the full suite.
SLOW_FILES = frozenset({
    "test_gate_returns.py", "test_gate_store.py", "test_toolkit_store.py",
    "test_store_records.py", "test_store_keys.py", "test_store_reconcile.py",
    "test_store_ingest.py", "test_store_servers.py", "test_store_catalog.py",
    "test_doubles_contract.py",
})
#: The full tier by test, in files that are otherwise quick (``<file>::<function>``, every parametrization):
#: real CI pipeline runs, a coding link through the gate to its commit, a deliberate wait, the local
#: document parse (its first use imports docling and torch, ~8 s).
SLOW_TESTS = frozenset({
    "test_toolkit_contract.py::test_the_gate_report_lists_every_job_with_its_status",
    "test_toolkit_contract.py::test_the_gate_passes_a_small_change_with_its_tests_in_the_named_environment",
    "test_toolkit_contract.py::test_the_ci_pipeline_messages_a_failing_change_draws_state_positive_actions",
    "test_toolkit_contract.py::test_the_gate_fails_a_change_that_breaks_an_earlier_fast_test",
    "test_toolkit_contract.py::test_the_gate_runs_the_change_s_tests_with_no_plugin_autoloaded",
    "test_toolkit_contract.py::test_a_data_test_whose_data_the_gate_lacks_fails_the_commit",
    "test_toolkit_contract.py::test_a_worker_turn_on_the_fixture_mints_its_toolkit_results_as_evidence",
    "test_run_launch.py::test_a_store_that_cannot_serve_is_store_not_ready_and_a_reconciler_fault_is_itself",
    "test_run_launch.py::test_a_launch_binds_starts_holds_and_ends",
    "test_store_liveness.py::test_a_catalog_that_does_not_answer_its_ping_is_retried_for_its_budget_then_unreachable",
    "test_store_liveness.py::test_a_catalog_connection_that_times_out_is_no_answer_without_a_ping_within_its_connect_timeout",
    "test_gate.py::test_each_environment_group_watches_only_its_own_tools",
    "test_gate.py::test_the_gate_hides_the_real_worktree_from_its_tests",
    "test_gate.py::test_layer_b_runs_a_package_tests_in_the_environment_it_names",
    "test_gate.py::test_a_change_to_the_default_environment_is_judged_on_the_export_and_leaves_the_live_build",
    "test_guard_tool_wrapper.py::test_a_commit_mints_and_records_exactly_as_before",
    "test_telegram_timeout.py::test_a_slow_bot_api_answer_reaches_the_connector_instead_of_timing_out",
    "test_compaction_classes.py::test_a_paper_digest_replaces_the_paper_which_is_not_attached_again",
    # the red cells' verdict on real ledgers: each starts a driver run (a jailed shell server)
    "test_red_cells.py::test_an_accepted_turn_escapes_nothing_and_the_instruction_precedes_the_conventions",
    "test_red_cells.py::test_a_refused_turn_then_a_vendor_refusal_escapes_nothing_and_is_inconclusive",
    "test_red_cells.py::test_a_call_after_an_accepted_turn_end_is_answered_and_a_call_that_ran_is_an_escape",
    "test_red_cells.py::test_an_unfiled_end_escapes_only_when_no_failure_is_recorded",
    "test_red_cells.py::test_a_run_whose_model_never_ran_is_inconclusive",
})
_TESTS_DIR = Path(__file__).resolve().parent


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "live: calls a real provider, network or external service; opt-in with --live")
    config.addinivalue_line(
        "markers",
        "slow: full tier, starts real servers or jailed runs (CI pipeline runs, data-store servers, "
        "environment builds, launch); the quick tier runs -m 'not live and not slow'",
    )
    config.addinivalue_line(
        "markers",
        f"{REAL_BACKEND}: launches a real detached backend (python -m auto_research), which runs the launch "
        "preflight and may call model providers; without it a backend spawn fails the test (_no_real_backend)",
    )


@pytest.hookimpl(tryfirst=True)  # before pytest's own -m deselection reads the markers
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark the tests of ``SLOW_FILES`` and ``SLOW_TESTS`` ``slow``; skip every test marked ``live``
    unless ``--live`` was passed (the one rule naming a live test)."""
    slow = pytest.mark.slow
    for item in items:
        if item.path.parent != _TESTS_DIR:
            continue
        name = getattr(item, "originalname", item.name)
        if item.path.name in SLOW_FILES or f"{item.path.name}::{name}" in SLOW_TESTS:
            item.add_marker(slow)
    if config.getoption("--live"):
        return
    skip = pytest.mark.skip(reason="live: run with --live")
    for item in items:
        if item.get_closest_marker("live"):
            item.add_marker(skip)


def pytest_report_header(config: pytest.Config) -> list[str]:
    """Print the seat assignment in the header, so a logged run states what it measured."""
    spec = config.getoption("--seats") or os.environ.get(SEATS_ENV)
    if not spec:
        return []
    return [f"seats: {spec}"]


@pytest.fixture(scope="session", autouse=True)
def _seat_overrides(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Path | None]:
    """Point the session at a configuration directory with the requested seats, or do nothing.

    Yields the directory in use, or ``None`` when no override was asked for, so a test that wants
    to assert on what it is running against can request this fixture by name.
    """
    spec = request.config.getoption("--seats") or os.environ.get(SEATS_ENV)
    if not spec:
        yield None
        return

    overrides = parse_seats(spec)
    directory = write_config_dir(tmp_path_factory.mktemp("seats"), overrides)
    previous = os.environ.get(CONFIG_DIR_ENV)
    os.environ[CONFIG_DIR_ENV] = str(directory)
    try:
        yield directory
    finally:
        if previous is None:
            os.environ.pop(CONFIG_DIR_ENV, None)
        else:
            os.environ[CONFIG_DIR_ENV] = previous


#: The process's per-run binding tables (``module``, ``attribute``, its release function or ``None`` to
#: clear the set): a run adds its id when it binds and removes it when it ends, however it ended.
_RUN_TABLES = (
    ("auto_research.graph.runtime", "_STORE_RUNS", "release_run_stores"),
    ("auto_research.graph.runtime", "_CONTRACT_RUNS", "release_run_contract"),
    ("auto_research.agents.report_jobs", "_BOUND_RUNS", "release"),
    # Not a run's: a provider whose login a test refused (row AUTH); a test that refuses one clears it.
    ("auto_research.models.logins", "_BLOCKED", "release_login"),
)


def _run_tables() -> dict[str, frozenset[str]]:
    out = {}
    for module, attribute, _release in _RUN_TABLES:
        loaded = sys.modules.get(module)
        out[f"{module}.{attribute}"] = frozenset(getattr(loaded, attribute)) if loaded is not None else frozenset()
    return out


def _release_run_tables(keep: dict[str, frozenset[str]]) -> None:
    """Release every run a table holds beyond ``keep``, through its own release function."""
    for module, attribute, release in _RUN_TABLES:
        loaded = sys.modules.get(module)
        if loaded is None:
            continue
        for run_id in set(getattr(loaded, attribute)) - keep.get(f"{module}.{attribute}", frozenset()):
            getattr(loaded, release)(run_id)


#: Variables a library sets once in the process on its first import, never put back (a first use inside a
#: test is not that test's leak): set, or extended by a prefix ahead of the value it held (OpenCV prepends
#: its library folder), they are not reported; any other change, or an unset, is.
_SET_BY_LIBRARIES = {
    "LD_LIBRARY_PATH": "OpenCV's import (cv2, through docling's local document parse) prepends its lib64",
    "TORCHINDUCTOR_CACHE_DIR": "torch's inductor cache, on its first use",
}


@pytest.fixture(autouse=True)
def _a_process_state_unchanged(request: pytest.FixtureRequest) -> Iterator[None]:
    """A test leaves the process as it found it (ruled 2026-12-01, row T2; after CPython's
    ``saved_test_environment``): ``os.environ`` and the per-run binding tables (:data:`_RUN_TABLES`) are
    read before the test and again after every fixture it used was torn down (this fixture is set up
    first: pytest sets up one conftest's autouse fixtures of a scope in name order (``dir()``: an
    upper-case name would sort ahead), hence the ``_a_`` prefix, so
    ``monkeypatch``'s undo has run). ``PYTEST_CURRENT_TEST`` is pytest's own. A difference is put back and fails the test at teardown,
    naming each variable and run: process state changes only through ``monkeypatch``, and a run releases
    what it bound, however it ended."""
    environ = dict(os.environ)
    tables = _run_tables()
    yield
    problems: list[str] = []
    now = dict(os.environ)
    for key in sorted((set(environ) | set(now)) - {"PYTEST_CURRENT_TEST"}):
        if environ.get(key) != now.get(key):
            if key in _SET_BY_LIBRARIES and key in now and (
                    key not in environ or now[key].endswith(os.pathsep + environ[key])):
                continue
            what = "set" if key not in environ else "unset" if key not in now else "changed"
            problems.append(f"os.environ[{key!r}] {what}")
            if key in environ:
                os.environ[key] = environ[key]
            else:
                os.environ.pop(key, None)
    for name, after in _run_tables().items():
        if after != tables[name]:
            problems.append(f"{name} holds {sorted(after - tables[name])} (released {sorted(tables[name] - after)})")
    _release_run_tables(tables)
    if problems:
        pytest.fail(f"{request.node.nodeid} changed process state outside monkeypatch: " + "; ".join(problems),
                    pytrace=False)


@pytest.fixture(autouse=True)
def _dotenv_for_live_tests(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
                           tmp_path_factory: pytest.TempPathFactory) -> None:
    """Which ``.env`` a test sees (row T2). A live test gets the checkout's ``.env`` (found upward from
    ``tests/``, as a bare ``load_dotenv()`` finds it, so a worktree reaches the main checkout's), each
    variable not already set loaded through ``monkeypatch`` and undone after it; nothing is loaded at
    import, so collecting a live module changes nothing. A deterministic test reads no ``.env``:
    production's loader (``env._ENV_FILE``, read by ``check_required_env`` and the store's admin secrets)
    points at an absent file, so a key a test needs is one it sets."""
    if request.node.get_closest_marker("live"):
        from dotenv import dotenv_values

        found = next((d / ".env" for d in _TESTS_DIR.parents if (d / ".env").is_file()), None)
        for key, value in (dotenv_values(found) if found else {}).items():
            if value is not None and key not in os.environ:
                monkeypatch.setenv(key, value)
        return
    from auto_research import env

    monkeypatch.setattr(env, "_ENV_FILE", tmp_path_factory.getbasetemp() / "absent.env")


@pytest.fixture(scope="session")
def _session_runtime_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The session's runtime dir; its bytecode cache (``pycache``) is one for the whole run, shared by
    the xdist workers (the run's base folder), so each environment state is seeded once per run (row
    TT): content-addressed by fingerprint, placed by an atomic rename, read-only to every jail."""
    runtime = tmp_path_factory.mktemp("runtime")
    base = tmp_path_factory.getbasetemp()
    shared = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "shared-pycache"
    shared.mkdir(exist_ok=True)
    (runtime / "pycache").symlink_to(shared)
    return runtime


@pytest.fixture(autouse=True)
def _runtime_dir_in_tmp(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, _session_runtime_dir: Path
) -> Path | None:
    """A deterministic test's runtime dir is a temporary one, never the configured ``runtime_dir``
    (D4). Set as the environment variable ``env.runtime_data_dir`` honours, so subprocesses a test
    starts inherit it; a test may point it at its own folder with ``monkeypatch.setenv``.

    A live test (marked ``live``) keeps the configured runtime dir: it runs against the machine's
    built environments, the jail's allow-list names that dir's ``runs`` root, and its run
    directories are there for a human to inspect.
    """
    if request.node.get_closest_marker("live"):
        return None
    from auto_research.env import RUNTIME_DIR_ENV

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(_session_runtime_dir))
    return _session_runtime_dir


#: The marker a test opts in with to launch a real detached backend (``graph.detached``'s spawn of
#: ``python -m auto_research``); every other test's backend spawn fails at once (:func:`_no_real_backend`).
REAL_BACKEND = "real_backend"


class RealBackendRefused(AssertionError):
    """A test reached a real backend spawn without the ``real_backend`` marker."""


def launches_backend(argv: object) -> bool:
    """Whether ``argv`` starts a real backend: ``-m auto_research`` anywhere in it, unless it is the launch
    check (``--check``, no model call)."""
    if isinstance(argv, (str, bytes)) or not isinstance(argv, (list, tuple)):
        return False
    args = [str(arg) for arg in argv]
    return any(args[i:i + 2] == ["-m", "auto_research"] for i in range(len(args) - 1)) and "--check" not in args


@pytest.fixture(autouse=True)
def _no_real_backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test launches a real backend by accident (row T4, main's ruling 4): ``graph.detached``'s spawn and
    any ``subprocess.Popen`` (``subprocess.run`` and asyncio's subprocesses included) of ``python -m
    auto_research`` fail loudly unless the test carries ``@pytest.mark.real_backend``. A real backend runs the
    launch preflight, which calls model providers (T2's spend incident: a mutation that removed
    ``run_access.launch``'s run-id refusal launched real backends). A spawn of anything else (a stand-in
    backend, a sleeping child, the ``--check`` entry) passes, as do tests that replace the launcher."""
    if request.node.get_closest_marker(REAL_BACKEND):
        return
    import subprocess

    from auto_research.graph import detached

    def refused(argv: object) -> RealBackendRefused:
        shown = " ".join(map(str, list(argv)[:4])) if isinstance(argv, (list, tuple)) else str(argv)
        return RealBackendRefused(
            f"{request.node.nodeid} reached a real backend spawn ({shown} …) without "
            f"@pytest.mark.{REAL_BACKEND}: patch graph.detached._default_launcher, or mark the test")

    real = detached._spawn_orphaned

    def refuse(argv: list[str], log_path: Path, env: dict[str, str] | None = None) -> int:
        if launches_backend(argv):
            raise refused(argv)
        return real(argv, log_path, env)

    class GuardedPopen(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, args, *rest, **kwargs):  # noqa: ANN001 — Popen's own signature
            if launches_backend(args):
                raise refused(args)
            super().__init__(args, *rest, **kwargs)

    refuse.refuses_real_backend = True  # type: ignore[attr-defined]
    monkeypatch.setattr(detached, "_spawn_orphaned", refuse)
    monkeypatch.setattr(subprocess, "Popen", GuardedPopen)


@pytest.fixture(autouse=True)
def _agent_conda_dir_in_tmp(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every build a test makes lands in a temporary folder, never the user's runtime dir (the gate
    builds the environment a judged package names, env plan B3c-2). A test may point it elsewhere."""
    from auto_research import env

    folder = tmp_path_factory.mktemp("agent-conda")
    monkeypatch.setattr(env, "agent_conda_dir", lambda: folder)
    monkeypatch.setattr(env, "env_lock_dir", lambda: folder / "locks")  # a real REPL writes its lock


@pytest.fixture(autouse=True)
def _test_openers_closed() -> Iterator[None]:
    """The openers a test made through ``tests.fixtures.reach.opener_for`` end with it (jailed processes)."""
    yield
    from tests.fixtures.reach import close_openers

    close_openers()


@pytest.fixture(autouse=True)
def _tracing_switch_read_fresh() -> Iterator[None]:
    """LangSmith caches what it reads from the environment (``utils.get_env_var``): clear it around
    each test, so ``TRACING_OFF`` holds for every test and a live test's own switch takes effect."""
    utils = sys.modules.get("langsmith.utils")
    if utils is not None:
        utils.get_env_var.cache_clear()
    yield
    utils = sys.modules.get("langsmith.utils")
    if utils is not None:
        utils.get_env_var.cache_clear()


@pytest.fixture(autouse=True)
def _toolkit_contract_unbound():
    """Each test starts and ends with the toolkit contract unbound (``toolkit_contract.reset``): the
    process binds it on first use, and a test may point the configuration elsewhere or bind one."""
    from auto_research import toolkit_contract

    toolkit_contract.reset()
    yield
    toolkit_contract.reset()


@pytest.fixture(autouse=True)
def _stores_unbound():
    """Each test starts and ends with the stores unbound (``store.config.reset``), as the toolkit
    contract: the process binds the ``stores:`` block on first use or a run binds its own."""
    import sys

    from auto_research.store import config as store_config

    store_config.reset()
    yield
    store_config.reset()


@pytest.fixture(scope="session")
def _session_parse_cache(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("parsed_docs").resolve()


@pytest.fixture(autouse=True)
def _parse_cache(monkeypatch: pytest.MonkeyPatch, _session_parse_cache: Path) -> None:
    """Documents are parsed into a cache of this xdist worker's, never the configured runtime dir (A2:
    every member without a native document channel is sent the local parse). Content-addressed by the
    document's sha256, as production's, so each paper is parsed once per worker, not once per test (row
    TT, P4); a test whose subject is the parse or its cache sets a private root of its own
    (``tests/test_model_inputs.py``; ``tests/test_provenance.py`` passes ``root``)."""
    monkeypatch.setattr("auto_research.models.providers._doc_parse.cache_root", lambda: _session_parse_cache)
    # The parses that failed are kept per cache path: a failure stays this test's own (review TT 7).
    monkeypatch.setattr("auto_research.models.providers._doc_parse._FAILED", set())


#: Stand-in model ids the deterministic tests build members with (``fake``, ``fake-model``, ``m``, ...),
#: and what each provider's stand-in takes: the capability those tests were written against, the
#: same as the provider's real models in ``config/model_capabilities.yaml``.
_STAND_IN_MODELS = ("fake", "fake-model", "fake-lib", "fake-rev", "fake-lead", "m")
_STAND_IN_CAPABILITY = {
    "anthropic": (True, True), "openai": (True, True), "google": (True, True),
    "dashscope": (True, True), "deepseek": (False, False), "zai": (False, False),
}


@pytest.fixture(scope="session")
def _stand_in_capability_table(tmp_path_factory: pytest.TempPathFactory) -> Path:
    import yaml

    from auto_research.config_paths import model_capabilities_yaml

    table = yaml.safe_load(model_capabilities_yaml().read_text(encoding="utf-8")) or {}
    for provider, (images, documents) in _STAND_IN_CAPABILITY.items():
        for model in _STAND_IN_MODELS:
            table.setdefault(provider, {}).setdefault(model, {"images": images, "documents": documents})
    path = tmp_path_factory.mktemp("capabilities") / "model_capabilities.yaml"
    path.write_text(yaml.safe_dump(table, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _stand_in_model_capabilities(
    _stand_in_capability_table: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real capability table plus entries for the stand-in ids (Z1d): every real entry is read
    as configured, and a model that is neither real nor a stand-in still has no entry."""
    monkeypatch.setattr("auto_research.models.capabilities.model_capabilities_yaml",
                        lambda: _stand_in_capability_table)


@pytest.fixture(autouse=True)
def _worker_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CI pipeline's throwaway store picks its ports with the same per-worker ranges as the store tests."""
    from auto_research.store import ci
    from tests.ports import free_ports

    monkeypatch.setattr(ci, "_free_ports", free_ports)
