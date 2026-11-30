"""The toolkit's own CI jobs (Phase 3 step 6 row K3, CLAUDE.md §9.5).

A toolkit declares extra CI jobs in ``<root>/ci.yaml`` (``jobs: [{name, tests, marks, env}]``, pytest
only). ``toolkit_contract`` reads it from the checkout's HEAD when the launch binds the contract,
``run.start`` records it with its SHA-256, a resume refuses a changed file; the launch's ``toolkit_ci``
item refuses a job a coder could weaken (a test path inside a package or ``envs/``), a name equal to
one of the CI pipeline's own jobs, an unknown environment, and a test folder outside the packages no
job covers; the CI pipeline requires our seven jobs and then every declared one (``jobs_pass``); an
edit to ``ci.yaml`` fails ``change_scope``. The gate runs of a declared job are in
``tests/test_gate_returns.py`` (a real jailed pytest run).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from auto_research import toolkit_contract
from auto_research.schemas import GATE_JOBS, GateJob, GateReport
from auto_research.schemas.merge import jobs_pass

QUESTION = "What is the band ratio of the fixture rows?"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True)


def _toolkit(tmp_path: Path, ci: str | None, *, extra: dict[str, str] | None = None) -> Path:
    """A committed toolkit checkout: a package ``demo_utils`` with its tests, ``envs/demo`` and
    ``envs/archive``, a support folder ``support/tests``, and ``ci`` as its ``ci.yaml`` (none when
    ``None``); ``extra`` adds files before the commit."""
    root = tmp_path / "toolkit"
    files = {
        "demo_utils/__init__.py": "", "demo_utils/skills/__init__.py": "TOOL_MANIFEST = {}\n",
        "demo_utils/tests/test_demo.py": "def test_demo():\n    assert True\n",
        "envs/demo/env.yaml": "purpose: tests\n", "envs/archive/env.yaml": "purpose: tests\n",
        "support/tests/test_support.py": "def test_support():\n    assert True\n",
        **({"ci.yaml": ci} if ci is not None else {}), **(extra or {}),
    }
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8")
    _git(root.parent, "init", "-q", str(root))
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "toolkit")
    return root


def _config(root: Path) -> dict:
    return {"toolkits": [{"name": "research_toolkit", "root": str(root), "package_glob": "*_utils",
                          "template_package": "demo_utils", "authoring_branch": "main", "default_env": "demo"}]}


def _check(name: str):
    """The launch check production registers as ``name``."""
    from auto_research.preflight import build_default_preflight

    return dict(build_default_preflight()._checks)[name]


_GOOD = "jobs:\n  - name: support\n    tests: [support/tests/]\n    env: archive\n"


# ── the declaration, read at the launch from the launch commit ───────────────


def test_the_launch_binds_each_toolkits_declaration_from_its_head_with_defaults_filled(tmp_path):
    root = _toolkit(tmp_path, "jobs:\n  - name: support\n    tests: [./support/tests/]\n")
    contract = toolkit_contract.bind(_config(root))[0]
    ci = toolkit_contract.declared_ci(contract)
    (job,) = ci.jobs
    # Defaults: the contract's fast class and default environment; the path written below the root.
    assert (job.tests, job.marks, job.env, job.report_name) == (
        ("support/tests",), contract.test_classes.fast, "demo", "toolkit.support")
    assert ci.sha256 == hashlib.sha256((root / "ci.yaml").read_bytes()).hexdigest()
    # Read from HEAD, never the working tree: an uncommitted edit changes nothing.
    (root / "ci.yaml").write_text("jobs: []\n", encoding="utf-8")
    assert toolkit_contract.read_ci(contract).jobs == ci.jobs
    # Bound once: a later commit changes nothing for the run that bound it.
    _git(root, "commit", "-qam", "emptied")
    assert toolkit_contract.declared_ci(contract) == ci
    assert toolkit_contract.read_ci(contract).jobs == ()


def test_a_toolkit_without_a_ci_file_declares_no_job_and_outside_a_launch_none_is_bound(tmp_path):
    root = _toolkit(tmp_path, None)
    contract = toolkit_contract.bind(_config(root))[0]
    assert toolkit_contract.declared_ci(contract) == toolkit_contract.ToolkitCi()
    assert toolkit_contract.ci_record(toolkit_contract.bound_ci()) == {"research_toolkit": {"sha256": None, "jobs": []}}
    # Outside a launch (the contract read without a bind): nothing bound, the required jobs only.
    other = _toolkit(tmp_path / "b", _GOOD)
    toolkit_contract.reset()
    assert toolkit_contract.bound_ci() is None
    assert toolkit_contract.declared_ci(toolkit_contract.toolkits(_config(other))[0]).jobs == ()
    # Inside a launch, a contract of the same name at another root is not the bound one: refused, never
    # read as declaring nothing.
    toolkit_contract.bind(_config(root))
    with pytest.raises(ValueError, match="is not one the launch bound"):
        toolkit_contract.declared_ci(toolkit_contract.toolkits(_config(other))[0])


@pytest.mark.parametrize("text,said", [
    ("- name: a\n  tests: [support/tests]\n", "one key, `jobs:`"),
    ("jobs:\n  - name: a\n    tests: [support/tests]\n  - name: a\n    tests: [support/tests]\n", "more than once"),
    ("jobs:\n  - name: a\n    tests: [../outside]\n", "below the toolkit root"),
    ("jobs:\n  - name: a\n    tests: [/abs/tests]\n", "below the toolkit root"),
    ("jobs:\n  - name: a\n    tests: []\n", "at least 1"),
    ("jobs:\n  - name: a\n    tests: [support/tests]\n    run: echo\n", "Extra inputs"),
    ("jobs:\n  - name: Bad Name\n    tests: [support/tests]\n", "pattern"),
    ("jobs: [\n", "while parsing"),
])
def test_a_declaration_that_does_not_read_is_its_problem_and_the_launch_refuses_it(tmp_path, text, said):
    root = _toolkit(tmp_path, text)
    contract = toolkit_contract.bind(_config(root))[0]
    assert said in (toolkit_contract.bound_ci()["research_toolkit"].problem or "")
    with pytest.raises(ValueError, match="ci.yaml"):
        toolkit_contract.declared_ci(contract)
    with pytest.raises(RuntimeError, match="ci.yaml"):
        _check("toolkit_ci")()


# ── the launch's toolkit_ci item ─────────────────────────────────────────────


def test_a_declaration_covering_every_root_check_passes_the_launch(tmp_path):
    toolkit_contract.bind(_config(_toolkit(tmp_path, _GOOD)))
    _check("toolkit_ci")()


def test_the_configured_toolkit_declares_its_store_access_check():
    """research_toolkit's ci.yaml (user-approved, step 6 K3) names storelib/tests in its archive
    environment, as storelib/tool_config.yaml names it, and passes the launch's item."""
    contract = toolkit_contract.toolkit()
    jobs = {job.name: job for job in toolkit_contract.read_ci(contract).jobs}
    assert jobs["storelib"].tests == ("storelib/tests",) and jobs["storelib"].env == "archive"
    _check("toolkit_ci")()


@pytest.mark.parametrize("ci,said", [
    ("jobs:\n  - name: support\n    tests: [support/tests]\n  - name: mine\n    tests: [demo_utils/tests]\n",
     "runs demo_utils/tests, inside the package demo_utils"),
    ("jobs:\n  - name: support\n    tests: [support/tests]\n  - name: mine\n    tests: [envs/demo]\n",
     "runs envs/demo, inside envs/"),
    ("jobs:\n  - name: regression\n    tests: [support/tests]\n", "takes the name of one of the CI pipeline's own jobs"),
    ("jobs:\n  - name: support\n    tests: [support/tests]\n    env: nowhere\n", "runs in env 'nowhere'"),
    ("jobs:\n  - name: support\n    tests: [support/tests]\n    marks: \"not (slow\"\n", "not a pytest -m expression"),
    ("jobs:\n  - name: support\n    tests: [support/tests]\n  - name: gone\n    tests: [missing/tests]\n",
     "runs missing/tests; name a path"),
    ("jobs: []\n", "support/tests holds tests outside every package that no job of its ci.yaml runs"),
    ("jobs:\n  - name: one\n    tests: [support/tests/test_support.py]\n", "support/tests holds tests outside"),
])
def test_the_launch_refuses_a_job_a_coder_could_weaken_or_a_root_check_left_out(tmp_path, ci, said):
    toolkit_contract.bind(_config(_toolkit(tmp_path, ci)))
    with pytest.raises(RuntimeError) as refused:
        _check("toolkit_ci")()
    assert said in str(refused.value), str(refused.value)


def test_a_tests_folder_at_the_root_is_a_root_check_too(tmp_path):
    root = _toolkit(tmp_path, _GOOD, extra={"tests/test_root.py": "def test_root():\n    assert True\n"})
    toolkit_contract.bind(_config(root))
    with pytest.raises(RuntimeError, match="tests holds tests outside every package"):
        _check("toolkit_ci")()


# ── the CI pipeline's verdict and change scope ────────────────────────────────


def test_the_verdict_requires_our_jobs_then_every_declared_one():
    ours = [GateJob(name=job, status="pass") for job in GATE_JOBS]
    declared = [GateJob(name="toolkit.support", status="pass")]
    assert jobs_pass(ours) and jobs_pass([*ours, *declared], ("support",))
    assert not jobs_pass(ours, ("support",))  # a declared job missing from the report
    assert not jobs_pass([*declared, *ours], ("support",))  # ours first
    assert not jobs_pass([*ours, GateJob(name="toolkit.support", status="fail")], ("support",))
    assert jobs_pass([*ours, GateJob(name="toolkit.support", status="skip")], ("support",))
    with pytest.raises(ValueError, match="disagrees with the jobs"):
        GateReport(passed=True, jobs=ours, declared=("support",))
    assert GateReport(passed=True, jobs=[*ours, *declared], declared=("support",)).passed


def test_an_edit_to_the_ci_file_fails_change_scope(tmp_path):
    from auto_research.sandbox.gate import run_gate
    from tests.test_gate import _make_repo, _pass_runner, _spec, _write_pkg

    repo = _make_repo(tmp_path)
    (repo / "ci.yaml").write_text(_GOOD, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "ci")
    _write_pkg(repo)
    (repo / "ci.yaml").write_text("jobs: []\n", encoding="utf-8")
    report = asyncio.run(run_gate(repo, _spec(), test_runner=_pass_runner))
    allowed = next(c for c in report.layer_a if c.name == "structural.changes_allowed")
    assert not allowed.passed and "ci.yaml" in allowed.detail, allowed.detail
    assert {j.name: j.status for j in report.jobs}["change_scope"] == "fail" and not report.passed


# ── a resume runs on the declaration its launch recorded ──────────────────────


def test_a_resume_compares_each_toolkits_file_with_the_one_its_launch_recorded(tmp_path):
    root = _toolkit(tmp_path, _GOOD)
    contracts = toolkit_contract.bind(_config(root))
    recorded = toolkit_contract.ci_record(toolkit_contract.bound_ci())
    assert recorded == {"research_toolkit": {"sha256": hashlib.sha256(_GOOD.encode()).hexdigest(), "jobs": ["support"]}}
    assert toolkit_contract.ci_resume_problem(recorded, contracts) is None
    (root / "ci.yaml").write_text(_GOOD + "  - name: more\n    tests: [support/tests]\n", encoding="utf-8")
    assert toolkit_contract.ci_resume_problem(recorded, contracts) is None  # uncommitted: HEAD unchanged
    _git(root, "commit", "-qam", "a job more")
    assert "ci.yaml of toolkit(s) research_toolkit differs" in toolkit_contract.ci_resume_problem(recorded, contracts)
    assert "recorded no toolkit CI" in toolkit_contract.ci_resume_problem(None, contracts)


def test_a_run_beside_a_running_one_shares_its_declaration_unless_the_file_changed(tmp_path):
    """``graph.runtime.bind_run_contract``: a second run of the process on the same contract keeps the
    declarations the running run bound; once a toolkit's ci.yaml changed at its HEAD, it is refused."""
    from auto_research.graph.runtime import bind_run_contract, release_run_contract

    root = _toolkit(tmp_path, _GOOD)
    orch = _config(root)
    try:
        bind_run_contract(orch, "run-a")
        bound = toolkit_contract.bound_ci()
        bind_run_contract(orch, "run-b")
        assert toolkit_contract.bound_ci() == bound
        (root / "ci.yaml").write_text(_GOOD + "  - name: more\n    tests: [support/tests]\n", encoding="utf-8")
        _git(root, "commit", "-qam", "a job more")
        with pytest.raises(RuntimeError, match="ci.yaml changed since run"):
            bind_run_contract(orch, "run-c")
        assert toolkit_contract.bound_ci() == bound  # the running runs keep theirs
    finally:
        for run in ("run-a", "run-b", "run-c"):
            release_run_contract(run)
    bind_run_contract(orch, "run-d")  # none holds it: the new file binds
    try:
        assert [j.name for j in toolkit_contract.bound_ci()["research_toolkit"].jobs] == ["support", "more"]
    finally:
        release_run_contract("run-d")


def _resume_with(tmp_path, monkeypatch, toolkit_ci):
    from auto_research.cli.main import main
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.monitor.events import LEDGER_FORMAT
    from auto_research.sandbox.workspace import resolve_record
    from tests.fixtures.toolkit import repo_report_jobs

    monkeypatch.setenv(RUNTIME_DIR_ENV, str(tmp_path / "runtime"))
    ledger, result = resolve_record("r1", "monitor.jsonl"), resolve_record("r1", "result.json")
    ledger.parent.mkdir(parents=True)
    start = {"run_id": "r1", "ledger_format": LEDGER_FORMAT, "request": {"question": QUESTION},
             "max_iterations": 3, "report_formats": ["jsonl"], "report_jobs": repo_report_jobs()}
    if toolkit_ci is not None:
        start["toolkit_ci"] = toolkit_ci
    rows = [{"event": "run.start", "data": start}, {"event": "run.interrupted", "data": {"run_id": "r1"}}]
    ledger.write_text("".join(json.dumps({"run_id": "r1", "sequence": i + 1, "team": "run", "level": 1,
                                          "summary": "s", **row}) + "\n" for i, row in enumerate(rows)))
    result.write_text('{"status": "interrupted"}', encoding="utf-8")
    return main, ledger, result


@pytest.mark.parametrize("recorded,said", [
    ({"research_toolkit": {"sha256": "0" * 64, "jobs": ["storelib"]}}, "ci.yaml of toolkit(s) research_toolkit differs"),
    (None, "recorded no toolkit CI declaration"),
])
def test_a_run_whose_toolkit_ci_changed_is_refused_at_resume(tmp_path, monkeypatch, recorded, said):
    """Through the CLI's resume: refused before anything is written, its result.json untouched."""
    from auto_research.graph.runtime import ResumeRefused

    main, ledger, result = _resume_with(tmp_path, monkeypatch, recorded)
    with pytest.raises(ResumeRefused, match=said.replace("(", r"\(").replace(")", r"\)")):
        main(["--run-id", "r1", "--resume", "--human", "none"])
    assert result.read_text(encoding="utf-8") == '{"status": "interrupted"}'
    (refused,) = [json.loads(line) for line in ledger.read_text().splitlines()
                  if json.loads(line)["event"] == "run.resume.refused"]
    assert said in refused["data"]["error"]
