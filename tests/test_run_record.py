"""The run's own record (``sandbox.workspace.ledger_dir``) lies outside every unit's reach, beside
its workspace (``run_dir``), and its location follows the run directory."""


# ── the run's own record is out of reach ─────────────────────────────────────
#
# A reviewer read 191 KB of its own ledger into the trajectory that then failed its compose
# (2026-09-14); a coder grepped the run record 31 times in one session. The same class is
# documented in openai/codex#27131, where reading its own rollouts — once deliberately, once
# through a `*.json*` glob that matched `.jsonl` — carried a conversation to 1,239,690 tokens.
# The fix is structural: the record lives outside every place a unit's reach names, so no jail
# has to carry a denial rule for it.


def test_the_run_record_is_in_no_units_reach_and_the_workspace_is(monkeypatch):
    """The whole point of splitting `ledger_dir` from `run_dir`, asserted on every unit's reach.

    Both halves matter. If the workspace were out of reach too, an agent could not read back the
    figure it just wrote; if the record were inside, a `grep -r` over the run directory finds the
    ledger, which is exactly how this started. The configured runtime dir is the one under test
    (paths only, nothing written), not the suite's private one (D4).
    """
    from auto_research.env import RUNTIME_DIR_ENV
    from auto_research.sandbox.workspace import ledger_dir, run_dir
    from auto_research.units import resolve_reach
    from auto_research.units.definitions import load_definitions

    monkeypatch.delenv(RUNTIME_DIR_ENV, raising=False)
    run_id = "0123456789abcdef0123456789abcdef"
    for name, definition in load_definitions().items():
        reach = resolve_reach(definition, run_id=run_id, instance=name)
        roots = [p.resolve() for p in (*reach.read, *reach.write)]
        inside = lambda path: any(path.resolve().is_relative_to(root) for root in roots)  # noqa: E731
        for record in ("monitor.jsonl", "monitor.md", "backend.log", "checkpoint.sqlite"):
            assert not inside(ledger_dir(run_id) / record), (
                f"{name}: {record} is reachable — the run's own record must not be readable by its agents")
        if "run" in definition.reach.read or "runs" in definition.reach.read:
            # What the agents legitimately produce stays reachable.
            assert inside(run_dir(run_id) / "analyst_worker_0" / "figures" / "pd_vs_e.png"), name
            assert inside(run_dir(run_id) / "reviewer" / "report" / "report.tex"), name


def test_the_two_directories_do_not_nest():
    """`ledger_dir` must be a SIBLING of `run_dir`, not a child of it. Nested, narrowing the
    allow-list to the workspace would re-admit the record and this fix would be inert."""
    from auto_research.sandbox.workspace import ledger_dir, run_dir

    run, ledger = run_dir("abc"), ledger_dir("abc")
    assert not ledger.is_relative_to(run) and not run.is_relative_to(ledger)


def test_a_records_location_follows_the_run_directory_not_ambient_config(tmp_path, monkeypatch):
    """A trial runs with its OWN runtime dir, so a path helper must not consult global config.

    This failed the first slot-5 relaunch at spawn: the launcher resolved the backend log
    through `runtime_data_dir()` — its own — and tried to open
    `…/test_runtime/ledgers/<id>/backend.log` for a run living under `…/ws/<id>/runtime/`.
    Exit 1, $0, nothing started. The code it replaced took the directory it was handed and
    appended a name, depending on nothing, and that property is what this pins.
    """
    from auto_research.sandbox import workspace

    # Ambient config points somewhere else entirely — as it does for every benchmark trial.
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "launcher_runtime"))
    private = tmp_path / "ws" / "abc123" / "runtime" / "runs" / "abc123"
    private.mkdir(parents=True)

    resolved = workspace.record_beside(private, "backend.log")
    assert resolved == private.parent.parent / "ledgers" / "abc123" / "backend.log"
    assert "launcher_runtime" not in str(resolved), (
        "the record resolved through ambient config instead of the run directory it was given"
    )
    # And it is still outside the workspace, which is the whole point of the split.
    assert not resolved.is_relative_to(private)


def test_the_record_directory_exists_by_the_time_the_path_is_handed_back(tmp_path, monkeypatch):
    """The helper that chooses the location also creates it, so no launcher can forget.

    Two launchers did forget, within an hour: opening `backend.log` for append is a spawned
    backend's first act, so a missing parent is exit 1 with no run and no ledger explaining it.
    Both failures cost $0 and 60 s, which is the only reason this is cheap to have learned.
    """
    from auto_research.sandbox import workspace

    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path / "elsewhere"))
    run_directory = tmp_path / "ws" / "r1" / "runtime" / "runs" / "r1"
    run_directory.mkdir(parents=True)
    path = workspace.record_beside(run_directory, "backend.log")
    assert path.parent.is_dir(), "the record directory must exist before anyone opens the file"
    path.write_text("x", encoding="utf-8")  # the operation a launcher actually performs


def test_a_record_written_under_the_old_layout_is_still_found(tmp_path, monkeypatch):
    """Every batch on disk — including the ones behind published numbers — keeps these files
    inside the run directory, and offline scoring reads them long after the run."""
    monkeypatch.setenv("AUTO_RESEARCH_RUNTIME_DIR", str(tmp_path))
    from auto_research.sandbox import workspace

    legacy = workspace.run_dir("old") / "monitor.jsonl"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("{}\n", encoding="utf-8")
    assert workspace.resolve_record("old", "monitor.jsonl") == legacy
    # A run with no legacy file resolves to the new location, which is where it will be written.
    assert workspace.resolve_record("new", "monitor.jsonl") == (
        workspace.ledger_dir("new") / "monitor.jsonl"
    )
