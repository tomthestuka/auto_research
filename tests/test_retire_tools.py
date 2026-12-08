"""Module retire (the reviewer may retire a store product): the parts that need no store server: which
runs are unfinished (``agents.retire_tools.unfinished_runs``), the settings (``store.retire.retire_settings``),
the definition that holds the ``retire`` tool set and the prompt that teaches it. The tools themselves,
over a real store, are in ``tests/test_store_records.py``; the catalog's half in ``tests/test_store_catalog.py``."""

from __future__ import annotations

import pytest
import yaml

from auto_research import run_lock
from auto_research.config_paths import CONFIG_DIR_ENV
from tests.fixtures.reach import own_runtime_dir
from tests.fixtures.runs import run_ledger

RT2 = pytest.mark.xfail(strict=True, reason="RT2: the retire settings reader (store.retire)")
RT3 = pytest.mark.xfail(strict=True, reason="RT3: the reviewer's tool set retire (store_space, retire_product)")


@RT3
def test_unfinished_runs_are_the_running_ones_and_those_this_runtime_can_resume(tmp_path, monkeypatch):
    """Main's ruling Q2: unfinished = running (its run lock held), or started, not ended ``finished``, and
    resumable by this runtime (its ledger format current). A run ended ``finished``, one recorded in an
    older ledger format that is not running, and a launch refused before ``run.start`` are not."""
    from auto_research.agents.retire_tools import unfinished_runs

    runtime = own_runtime_dir(monkeypatch, tmp_path / "runtime")
    run_ledger(runtime, "run-finished", end="finished")
    run_ledger(runtime, "run-stopped", end="stopped")
    run_ledger(runtime, "run-failed", end="failed")
    run_ledger(runtime, "run-died")
    run_ledger(runtime, "run-ancient", ledger_format=1)
    run_ledger(runtime, "run-refused", start=False, end="refused")
    run_ledger(runtime, "run-live", ledger_format=1)
    with run_lock.hold("run-live"):
        assert sorted(unfinished_runs()) == ["run-died", "run-failed", "run-live", "run-stopped"]
    assert sorted(unfinished_runs()) == ["run-died", "run-failed", "run-stopped"]


@RT2
def test_the_retire_settings_are_read_at_each_use_and_a_bad_value_takes_its_default(tmp_path, monkeypatch):
    """Main's ruling Q7: ``store_min_free_gib`` (10) and ``store_space_lines`` (50), from
    ``orchestration.yaml`` at each use; a missing, malformed or non-positive value takes its default."""
    from auto_research.store.retire import retire_settings

    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv(CONFIG_DIR_ENV, str(config))
    path = config / "orchestration.yaml"
    path.write_text(yaml.safe_dump({}), encoding="utf-8")
    assert (retire_settings().min_free_gib, retire_settings().space_lines) == (10.0, 50)
    path.write_text(yaml.safe_dump({"store_min_free_gib": 2.5, "store_space_lines": 7}), encoding="utf-8")
    assert (retire_settings().min_free_gib, retire_settings().space_lines) == (2.5, 7)
    path.write_text(yaml.safe_dump({"store_min_free_gib": "lots", "store_space_lines": 0}), encoding="utf-8")
    assert (retire_settings().min_free_gib, retire_settings().space_lines) == (10.0, 50)


@RT3
def test_the_reviewer_template_holds_the_retire_tool_set_and_no_other_template_does():
    """User ruling Q5: every ``reviewer`` instance may retire; the set is ``store_space`` and
    ``retire_product``."""
    from auto_research.units import load_definitions
    from auto_research.units.definitions import TOOL_SETS

    assert TOOL_SETS["retire"] == ("store_space", "retire_product")
    definitions = load_definitions()
    assert [name for name, d in sorted(definitions.items()) if "retire" in d.tool_sets] == ["reviewer"]


@RT3
def test_a_definition_holding_the_retire_set_with_no_store_in_its_reach_is_refused(tmp_path):
    import shutil

    from auto_research.config_paths import repo_config_dir
    from auto_research.units import DefinitionError, load_definitions

    folder = tmp_path / "units"
    shutil.copytree(repo_config_dir() / "units", folder)
    path = folder / "reviewer.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["reach"]["stores"] = {}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(DefinitionError, match="tool_sets: retire needs a store in reach.stores"):
        load_definitions(folder)


@RT3
def test_the_reviewer_reads_how_to_retire_and_a_unit_without_the_set_does_not():
    """The prompt describes ``retire_product`` only for a unit holding the set (span term ``retire``)."""
    from auto_research.agents.prompts import SPAN_TERMS, load_prompt
    from auto_research.agents.roles import AnalystAgent, ReviewerAgent
    from tests.doubles import NoCallModel

    assert "retire" in SPAN_TERMS
    assert "retire_product" in load_prompt("reviewer", retire=True)
    assert "retire_product" not in load_prompt("reviewer")
    assert ReviewerAgent(model=NoCallModel()).prompt == load_prompt("reviewer", retire=True)
    assert "retire_product" not in AnalystAgent(model=NoCallModel()).prompt
