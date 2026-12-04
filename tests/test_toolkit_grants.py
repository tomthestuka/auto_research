"""Phase 3 step 2: a toolkit grounds only where it is a toolkit, registered, at a recorded commit.

Driven through production's entry points on the fixture toolkit (``tests/fixtures/toolkit.py``),
configured the way a run is (``AUTO_RESEARCH_CONFIG_DIR``): the launch check ``toolkit_grants``
(each toolkit a unit definition names is a git checkout whose commit reads, with a tool), the
receipt's recorded toolkit (``Receipt.toolkit``) and the evidence predicate
(``provenance.store.is_evidence``) over a second fixture toolkit registered for no unit, the resume
check (``toolkit_contract.check_resumed_toolkits``, recorded on the run's ledger) and the REPL that refuses to boot on a toolkit
whose commit does not read (``PersistentSandbox.start``).
"""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path

import pytest

from auto_research import toolkit_contract
from auto_research.config_paths import CONFIG_DIR_ENV
from auto_research.env import RUNTIME_DIR_ENV
from tests.fixtures import toolkit as fixture
from tests.fixtures.reach import own_folder

ANALYSIS_PREFIX = Path(sys.prefix)
OTHER = "other_toolkit"  # the second fixture toolkit's name: registered for no unit


@pytest.fixture
def configure(tmp_path, monkeypatch):
    """``configure(root) -> config dir``: this process configured to run on the toolkit at ``root``."""

    def run_on(root: Path) -> Path:
        config = fixture.write_config(tmp_path / "config", root, analysis_prefix=ANALYSIS_PREFIX)
        monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
        toolkit_contract.reset()
        return config

    yield run_on
    toolkit_contract.reset()


def _grants_check():
    """The launch check production registers as ``toolkit_grants``."""
    from auto_research.preflight import build_default_preflight

    return dict(build_default_preflight()._checks)["toolkit_grants"]


def _toolkit(tmp_path: Path, name: str = fixture.TOOLKIT_NAME, folder: str = "toolkit") -> Path:
    return fixture.build_toolkit(tmp_path / folder, env_base=ANALYSIS_PREFIX.name, toolkit=name)


# ── preflight: each named toolkit is a toolkit ──────────────────────────────────────────────


def test_a_named_toolkit_passes_the_launch_check(tmp_path, configure):
    configure(_toolkit(tmp_path))
    _grants_check()()


def test_a_named_toolkit_that_is_not_a_git_checkout_is_refused(tmp_path, configure):
    plain = tmp_path / "plain"
    shutil.copytree(_toolkit(tmp_path), plain, ignore=shutil.ignore_patterns(".git"))
    configure(plain)
    with pytest.raises(RuntimeError) as refused:
        _grants_check()()
    assert f"unit analyst, librarian_io, reviewer: toolkit {fixture.TOOLKIT_NAME} ({plain}) is not a git checkout" in str(refused.value)


def test_a_named_toolkit_whose_head_does_not_read_is_refused(tmp_path, configure):
    """A checkout with no commit yet (``git init`` only): its receipts could stamp no commit."""
    fresh = tmp_path / "fresh"
    shutil.copytree(_toolkit(tmp_path), fresh, ignore=shutil.ignore_patterns(".git"))
    fixture.git(fresh, "init", "-q")
    configure(fresh)
    with pytest.raises(RuntimeError) as refused:
        _grants_check()()
    assert (f"unit analyst, librarian_io, reviewer: toolkit {fixture.TOOLKIT_NAME} ({fresh}): its HEAD commit does not read"
            in str(refused.value))


def test_a_definition_naming_an_undeclared_toolkit_is_refused_at_launch(tmp_path, configure):
    """The second fixture toolkit, registered for no unit: a definition naming it fails the launch
    check (the definition's own load refuses a name outside the run's contract)."""
    import yaml

    from auto_research.units.definitions import DefinitionError

    config = configure(_toolkit(tmp_path))
    _toolkit(tmp_path, OTHER, "other")
    worker = config / "units" / "analyst.yaml"
    worker.write_text(yaml.safe_dump({**yaml.safe_load(worker.read_text(encoding="utf-8")), "toolkits": [OTHER]}),
                      encoding="utf-8")
    with pytest.raises(DefinitionError, match=rf"toolkits: unknown name '{OTHER}'"):
        _grants_check()()


def test_a_named_toolkit_without_a_tool_is_refused(tmp_path, configure):
    root = _toolkit(tmp_path)
    for manifest in root.glob("*_utils/skills/__init__.py"):
        manifest.write_text("TOOL_MANIFEST = {}\n", encoding="utf-8")
    fixture.git(root, "commit", "-qam", "no tools")
    configure(root)
    with pytest.raises(RuntimeError, match=r"unit analyst, librarian_io, reviewer: toolkit research_toolkit .*: no package "
                                           r"matching '\*_utils' holds a TOOL_MANIFEST with a tool"):
        _grants_check()()


# ── the receipt records its toolkit; only a registered one, at a commit, grounds ────────────


def _mint(store, root: Path, produced_by: str, *, failed: bool = False):
    """A toolkit call's receipts, minted by production's call minting (``capture.receipt_call``)."""
    from auto_research.provenance.capture import receipt_call

    return receipt_call(store, source="analyst_worker_0", produced_by=produced_by, args={},
                        text="ratio: 0.28\n", failed=failed, toolkit_root=root)


def test_a_receipt_records_its_toolkit_and_grounds_only_where_registered(tmp_path, configure):
    """The run's toolkit's result records it and grounds; the same producer without a recorded
    commit grounds nothing (the step-2 rule: this case grounded before it). A second fixture toolkit,
    a real checkout registered for no unit and absent from the run's contract, grounds nothing, with
    or without a recorded name and commit: that pins that recording a name or a commit never makes an
    undeclared toolkit evidence (the producer-name rule refused it before step 2 too)."""
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import is_evidence

    root, other = _toolkit(tmp_path), _toolkit(tmp_path, OTHER, "other")
    configure(root)
    store = ReceiptStore(tmp_path / "receipts")
    ours = _mint(store, root, f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}").result
    assert ours.toolkit == fixture.TOOLKIT_NAME and ours.toolkit_commit and is_evidence(ours)
    uncommitted = store.mint(source="analyst_worker_0", kind="result", produced_by=ours.produced_by,
                             data="ratio: 0.28\n", toolkit=fixture.TOOLKIT_NAME)
    assert not is_evidence(uncommitted)
    theirs = _mint(store, other, f"{OTHER}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}").result
    assert theirs.toolkit is None and not is_evidence(theirs)
    # The same tool, recorded under its own name (as a run that declared it would): still grounds
    # nothing here, since this run's contract does not declare it.
    recorded = store.mint(source="analyst_worker_0", kind="result", produced_by=theirs.produced_by,
                          data="ratio: 0.28\n", toolkit=OTHER, toolkit_commit=ours.toolkit_commit)
    assert not is_evidence(recorded)
    # A receipt minted before the field existed is read by its producer's name, as before.
    legacy = store.mint(source="analyst_worker_0", kind="result", produced_by=ours.produced_by,
                        data="ratio: 0.28\n", toolkit_commit=ours.toolkit_commit)
    assert legacy.toolkit is None and is_evidence(legacy)


def test_a_toolkit_call_whose_commit_does_not_read_is_marked_unverified(tmp_path, configure):
    """The backend fallback (HEAD at mint time) on a root whose commit does not read: the receipt is
    marked, so it and its descendants ground nothing."""
    from auto_research.provenance import ReceiptStore
    from auto_research.provenance.store import is_evidence

    root = _toolkit(tmp_path)
    configure(root)
    store = ReceiptStore(tmp_path / "receipts")
    minted = _mint(store, tmp_path / "not_a_checkout", f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}")
    assert minted.result.toolkit_commit is None and "unverified" in minted.result.flags
    assert not is_evidence(minted.result) and any("commit" in note for note in minted.notes)
    failed = _mint(store, tmp_path / "not_a_checkout", f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}",
                   failed=True)
    assert failed.result.flags == ["failed"]  # a failed call keeps its own mark only


def test_a_sha256_repository_commit_is_read(tmp_path):
    from auto_research.provenance.capture import toolkit_commit

    repo = tmp_path / "sha256"
    repo.mkdir()
    fixture.git(repo, "init", "-q", "--object-format=sha256")
    fixture.git(repo, "-c", "user.name=a", "-c", "user.email=a@localhost", "commit", "-q", "--allow-empty", "-m", "x")
    commit = toolkit_commit(repo)
    assert commit is not None and len(commit) == 64


# ── a resume under a renamed toolkit is refused ─────────────────────────────────────────────


def test_a_resume_under_a_renamed_toolkit_is_refused(tmp_path, configure):
    from auto_research.provenance import ReceiptStore

    root = _toolkit(tmp_path)
    configure(root)
    store = ReceiptStore(tmp_path / "receipts")
    _mint(store, root, f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}")
    toolkit_contract.check_resumed_toolkits(ReceiptStore(tmp_path / "receipts").receipts())  # same contract
    toolkit_contract.bind({"toolkits": [{"name": "renamed", "root": str(root), "package_glob": "*_utils",
                                         "template_package": fixture.PKG_NAME,
                                         "authoring_branch": fixture.BRANCH, "default_env": fixture.ENV_ID}]})
    with pytest.raises(RuntimeError, match=rf"minted by toolkit\(s\) {fixture.TOOLKIT_NAME}, and the "
                                           r"configuration declares renamed"):
        toolkit_contract.check_resumed_toolkits(ReceiptStore(tmp_path / "receipts").receipts())


def test_run_research_refuses_a_renamed_resume_before_its_preflight(tmp_path, configure, monkeypatch):
    """Through ``run_research``: the refusal comes before the launch checklist runs."""
    from auto_research.graph import runtime
    from auto_research.provenance import ReceiptStore

    root = _toolkit(tmp_path)
    configure(root)
    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    run_id = "resume-renamed"
    store = ReceiptStore.for_run(runtime.run_dir(run_id))
    store.mint(source="analyst_worker_0", kind="result", produced_by=f"old_name.{fixture.PKG_NAME}.x",
               data="ratio: 0.28\n", toolkit="old_name", toolkit_commit="0" * 40)
    ran: list[str] = []

    async def preflight(**_):
        ran.append("preflight")

    monkeypatch.setattr(runtime, "run_preflight", preflight)
    monkeypatch.setattr(runtime, "start_run_stores", lambda *a, **k: asyncio.sleep(0))
    from auto_research.preflight import PreflightError

    with pytest.raises(PreflightError, match=r"Resume refused: this run's receipts were minted by toolkit\(s\) "
                                             rf"old_name, and the configuration declares {fixture.TOOLKIT_NAME}"):
        asyncio.run(runtime.run_research("q", run_id=run_id, resume=True, human_channel="none",
                                         monitor_jsonl=tmp_path / "monitor.jsonl"))
    assert not ran
    # On the run's own ledger, as a failed preflight check is (a detached run keeps why it refused).
    import json

    events = [json.loads(line) for line in (tmp_path / "monitor.jsonl").read_text().splitlines()]
    (refused,) = [e for e in events if e["event"] == "run.resume.refused"]
    assert refused["level"] == 1 and "old_name" in refused["data"]["error"]


def test_a_resume_check_leaves_an_unreadable_contract_to_the_preflight(tmp_path, configure, monkeypatch):
    """An invalid ``toolkits:`` block is the preflight's ``toolkit_contract`` refusal (recorded), so the
    resume check passes over it rather than raising the contract's own error first."""
    config = configure(_toolkit(tmp_path))
    fixture.write_config(config, tmp_path / "toolkit", analysis_prefix=ANALYSIS_PREFIX, toolkits=[])
    toolkit_contract.reset()
    with pytest.raises(ValueError):
        toolkit_contract.toolkits()
    toolkit_contract.check_resumed_toolkits([])


# ── a REPL whose toolkit commit does not read does not boot ─────────────────────────────────


def test_a_repl_on_a_toolkit_whose_commit_does_not_read_does_not_boot(tmp_path):
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.sandbox.persistent import PersistentSandbox

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    ini = tmp_path / "activate.sh"
    ini.write_text("export AR_TEST_ACTIVE=1\n")
    plain = tmp_path / "plain"
    plain.mkdir()
    box = PersistentSandbox(plain, tmp_path / "worker", environment=Environment(
        name="host", prefix=ANALYSIS_PREFIX, activate=ini), reach=own_folder(tmp_path / "worker"))

    async def go():
        try:
            with pytest.raises(RuntimeError, match="does not read"):
                await box.start()
            assert not box.is_alive
            return await box.call_tool("demo_utils", "summarize", {})
        finally:
            await box.shutdown()

    out = asyncio.run(go())
    assert out["exit_code"] == 1 and "sandbox start failed" in out["stderr"] and "does not read" in out["stderr"]


# ── a table stands only on a toolkit result at a recorded commit ────────────────────────────


def test_a_table_stands_on_a_toolkit_result_only_at_a_recorded_commit(tmp_path, configure):
    """The renderer's table check (``report.render.check_table``) asks the same question as the
    evidence rule's toolkit half: a receipt minted without a commit (before step 2) backs no table."""
    from auto_research.provenance import ReceiptStore
    from auto_research.report.render import check_table
    from auto_research.schemas.review import ReviewerTable

    configure(_toolkit(tmp_path))
    store = ReceiptStore(tmp_path / "receipts")
    producer = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"
    stamped = store.mint(source="analyst_worker_0", kind="result", produced_by=producer, data="E,PD\n2,4.0\n",
                         toolkit_commit=fixture.RECORDED_COMMIT)
    legacy = store.mint(source="analyst_worker_0", kind="result", produced_by=producer, data="E,PD\n2,4.0\n")
    assert check_table(ReviewerTable(caption="Fit", receipt=stamped.handle), 1, store)[2] == []
    (problem,) = check_table(ReviewerTable(caption="Fit", receipt=legacy.handle), 1, store)[2]
    assert f"cites {legacy.handle}" in problem and "comes from a toolkit result" in problem
