"""Toolkit data sets by catalog entry (module data_sets, user ruling 2026-12-08: "we completely rely on our
formal db").

A toolkit declares each data set its ``data("<name>")`` tests read in its own ``ci.yaml`` (``data_sets:``,
``{name: {bucket, kind, subject}}``, one product per name), frozen at the launch with its jobs. The launch
pins each one to the current product of that catalog entry in the run's store (its ``recipe.json``
version) and records the pins on ``run.start``; a data set the store does not hold refuses the launch
(preflight ``toolkit_data_sets``), naming it and how to store it. A CI test run's throwaway store seeds a
pinned product on a test's request (the whole product, or named files of it) and names the provided sets
in ``TOOLKIT_DATA_SETS``; the host's folders (``test_data``, ``TOOLKIT_DATA_<NAME>``) are retired.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from pathlib import Path

import pytest

from auto_research import toolkit_contract
from tests.test_toolkit_ci import _check, _config, _toolkit


_JOBS = "jobs:\n  - name: support\n    tests: [support/tests/]\n    env: archive\n"
_SETS = ("data_sets:\n"
         "  demo_rows: {bucket: alpha, kind: rows, subject: \"0101\"}\n"
         "  demo_other: {bucket: beta, kind: raw, subject: s2}\n")
_DATA_TEST = 'import pytest\n\n\n@pytest.mark.data("demo_rows")\ndef test_rows():\n    assert True\n'


def _pin(name: str = "demo_rows", **record):
    """A pin of ``name`` as the launch makes it (``store.ci.DataPin``)."""
    from auto_research.store.ci import DataPin

    rec = {"store": "db", "bucket": "alpha", "key": "rows/0101/1a2b3c4d/recipe.json", "version_id": "v1", **record}
    return DataPin(bucket=rec["bucket"], kind="rows", subject="0101", recipe_hash="ab" * 32, record=rec)


def test_a_pin_names_its_products_recipe_file_and_no_other_object():
    """Review L7: production pins only a ``recipe.json`` version (``pin_data_sets``), so a pin of any other
    object (a single file of a product) is refused where it is made."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=r"ends in /recipe\.json"):
        _pin(key="rows/0101/1a2b3c4d/rows.csv")
    assert _pin().record["key"].endswith("/recipe.json")


# ── DS1: the declaration ──────────────────────────────────────────────────────────────────────────


def test_ci_yaml_declares_data_sets_by_catalog_entry_read_from_the_launch_commit(tmp_path):
    root = _toolkit(tmp_path, _JOBS + _SETS)
    contract = toolkit_contract.bind(_config(root))[0]
    ci = toolkit_contract.declared_ci(contract)
    assert ci.problem is None and [j.name for j in ci.jobs] == ["support"]
    assert {n: (d.bucket, d.kind, d.subject) for n, d in ci.data_sets.items()} == {
        "demo_rows": ("alpha", "rows", "0101"), "demo_other": ("beta", "raw", "s2")}
    assert ci.sha256 == hashlib.sha256((_JOBS + _SETS).encode()).hexdigest()


@pytest.mark.parametrize("sets, needle", [
    ("data_sets:\n  Demo-Rows: {bucket: a, kind: k, subject: s}\n", "Demo-Rows"),
    ("data_sets:\n  rows: {bucket: a, kind: k}\n", "subject"),
    ("data_sets:\n  rows: {bucket: a, kind: k, subject: s, path: /data}\n", "path"),
    ("data_sets:\n  rows: {bucket: a, kind: k, subject: 30702017002}\n", "subject"),
    ("data_sets:\n  rows: {bucket: a, kind: k/x, subject: s}\n", "kind"),
    ("data_sets: [rows]\n", "data_sets"),
    ("extra: 1\n", "extra"),
], ids=["name", "missing_field", "extra_field", "unquoted_number", "slash", "not_a_mapping", "unknown_key"])
def test_a_data_set_declaration_that_is_not_one_catalog_entry_is_the_files_problem(tmp_path, sets, needle):
    """A name of lowercase letters, digits and '_'; exactly bucket, kind and subject, each a plain string
    (an ObsID left unquoted reads as a number and is refused, not converted); no other top-level key."""
    root = _toolkit(tmp_path, _JOBS + sets)
    ci = toolkit_contract.read_ci(toolkit_contract.toolkits(_config(root))[0])
    assert ci.problem and needle in ci.problem, ci.problem
    assert not ci.data_sets


def test_the_launch_refuses_a_data_mark_its_toolkits_ci_yaml_does_not_declare(tmp_path):
    root = _toolkit(tmp_path, _JOBS + _SETS.replace("demo_rows", "demo_cols"),
                    extra={"demo_utils/tests/test_rows.py": _DATA_TEST})
    toolkit_contract.bind(_config(root))
    toolkit_contract.bind_data_pins({"research_toolkit": {"demo_cols": _pin("demo_cols"),
                                                           "demo_other": _pin("demo_other")}})
    with pytest.raises(RuntimeError, match=r"demo_utils/tests/test_rows\.py names data set 'demo_rows'.*"
                                           r"ci\.yaml.*data_sets"):
        _check("toolkit_data_sets")()


def test_the_launch_refuses_a_declared_data_set_the_store_does_not_hold_naming_how_to_store_it(tmp_path):
    root = _toolkit(tmp_path, _JOBS + _SETS, extra={"demo_utils/tests/test_rows.py": _DATA_TEST})
    toolkit_contract.bind(_config(root))
    toolkit_contract.bind_data_pins({"research_toolkit": {"demo_rows": _pin()}},
                                    missing={"research_toolkit": ["demo_other"]})
    with pytest.raises(RuntimeError) as refused:
        _check("toolkit_data_sets")()
    text = str(refused.value)
    assert "demo_other" in text and "bucket beta, kind raw, subject s2" in text, text
    assert "store produce" in text and "ingest" in text and "demo_rows" not in text, text


def test_the_launch_passes_when_every_mark_is_declared_and_every_set_is_pinned(tmp_path):
    root = _toolkit(tmp_path, _JOBS + _SETS, extra={"demo_utils/tests/test_rows.py": _DATA_TEST})
    toolkit_contract.bind(_config(root))
    pins = {"demo_rows": _pin(), "demo_other": _pin("demo_other", bucket="beta")}
    toolkit_contract.bind_data_pins({"research_toolkit": pins})
    _check("toolkit_data_sets")()
    assert toolkit_contract.declared_data_sets(toolkit_contract.toolkits()[0]) == pins


def test_outside_a_launch_no_data_set_is_bound(tmp_path):
    """A gate run by hand (a test, a benchmark) has no pins, as it has no declared CI."""
    toolkit_contract.reset()
    root = _toolkit(tmp_path, _JOBS + _SETS)
    contract = toolkit_contract.toolkits(_config(root))[0]
    assert toolkit_contract.declared_data_sets(contract) == {}


@pytest.mark.slow
def test_the_launch_pins_each_declared_data_set_to_its_current_product_and_names_the_missing(tmp_path):
    """``store.ci.pin_data_sets`` reads the catalog's current pointer of each (bucket, kind, subject) and
    pins its product's recipe.json version; an entry with no current product is missing. A product made
    current later is not followed by a pin already made (the run keeps its pins)."""
    from auto_research.store import ci
    from auto_research.toolkit_contract import DataSet
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        made = current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"a,b\n1,2\n"})
        declared = {"demo_rows": DataSet(bucket="alpha", kind="rows", subject="0101"),
                    "demo_other": DataSet(bucket="beta", kind="raw", subject="s2")}
        pins, missing = ci.pin_data_sets(real.store, declared)
        assert missing == ["demo_other"]
        pin = pins["demo_rows"]
        assert (pin.bucket, pin.kind, pin.subject, pin.recipe_hash) == ("alpha", "rows", "0101", made["recipe_hash"])
        assert pin.record == made["record"] and pin.record["key"].endswith("/recipe.json")
        later = current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"a,b\n3,4\n"})
        assert later["recipe_hash"] != made["recipe_hash"]
        assert pin.record == made["record"], "a pin is a value: the run keeps it"


def current_product(store, bucket: str, kind: str, subject: str, files: dict[str, bytes]) -> dict:
    """A product of ``files`` in ``store`` (a store standing for the run's: a throwaway CI store's ``.store``,
    or one a test serves), stored as production stores files (``store.ingest``, with the admin login),
    verified and made the current one of (bucket, kind, subject): ``{"recipe_hash", "record"`` (its
    ``recipe.json`` version, what a launch pins) ``, "objects"}``. Pin it as production does:
    ``store.ci.pin_data_sets``."""
    import shutil
    import tempfile

    from auto_research.store import catalog, ingest

    folder = Path(tempfile.mkdtemp(prefix="data-sets-"))
    try:
        for name, body in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(body)
        (planned,) = ingest.plan(store, ingest.IngestMapping(products=[ingest.IngestProduct(
            bucket=bucket, kind=kind, subject=subject, folder=folder, files=tuple(files))]))

        async def store_it() -> dict:
            async with await catalog.aconnect(store.admin_dsn(), autocommit=True) as conn:
                done = await ingest.ingest_one(store, planned, conn=conn, s3=ingest.client(store))
                await conn.execute("SELECT catalog.verify(%s)", (done["recipe_hash"],))
                seq = await (await conn.execute(
                    "SELECT seq FROM catalog.current WHERE bucket = %s AND kind = %s AND subject = %s",
                    (bucket, kind, subject))).fetchone()
                moved = (await (await conn.execute("SELECT catalog.move_current(%s, %s, %s, %s, %s, %s)", (
                    bucket, kind, subject, done["recipe_hash"], seq[0] if seq else 0, "data_sets test"))).fetchone())[0]
                assert moved["status"] == "moved", moved
            return done

        done = asyncio.run(store_it())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return {"recipe_hash": done["recipe_hash"], "record": done["record"], "objects": done["objects"][:-1]}


def pinned(store, name: str, bucket: str, kind: str, subject: str):
    """``name``'s pin as the launch makes it (``store.ci.pin_data_sets`` over ``store``'s catalog)."""
    from auto_research.store.ci import pin_data_sets
    from auto_research.toolkit_contract import DataSet

    pins, missing = pin_data_sets(store, {name: DataSet(bucket=bucket, kind=kind, subject=subject)})
    assert missing == [], missing
    return pins[name]


# ── DS2: the CI store seeds a pinned product ──────────────────────────────────────────────────────


def _seed(store, **request):
    from auto_research.store import ci

    link = socket.socket(socket.AF_UNIX)
    link.connect(store.env[ci.ENV_SEED])
    link.sendall(json.dumps(request).encode() + b"\n")
    return json.loads(link.makefile().readline())


@pytest.mark.slow
def test_the_ci_store_seeds_a_pinned_product_whole_or_named_files_and_names_the_sets(tmp_path):
    """``seed(data=)`` copies the pinned product from the run's store into the CI store: the same keys at
    new versions, its recipe (tool, version, settings) as it is, committed and verified in the CI catalog;
    ``seed(data=, paths=)`` copies only the named files of it as a seeded product. ``TOOLKIT_DATA_SETS``
    names every pinned set; a set nobody pinned, a file the product lacks and another bucket are refused."""
    import psycopg

    from auto_research.store import ci, ingest
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        made = current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"a,b\n1,2\n", "sub/more.csv": b"m\n"})
        pin = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        assert pin.record == made["record"]
        with ci.throwaway(real.store, data_sets={"demo_rows": pin}) as store:
            assert store.env[ci.ENV_DATA_SETS].split() == ["demo_rows"]
            whole = _seed(store, data="demo_rows")
            assert whole["record"]["key"] == made["record"]["key"] and whole["record"]["bucket"] == "alpha"
            assert whole["record"]["version_id"] != made["record"]["version_id"]
            assert sorted(o["key"].rsplit("/", 2)[-1] for o in whole["objects"]) == ["more.csv", "rows.csv"]
            assert _seed(store, data="demo_rows") == whole, "once per run"
            with psycopg.connect(store.store.admin_dsn()) as conn:
                row = conn.execute("SELECT recipe->>'tool', state FROM catalog.product WHERE recipe_hash = %s",
                                   (made["recipe_hash"],)).fetchone()
            assert row == (ingest.TOOL, "verified"), row
            part = _seed(store, data="demo_rows", paths=["sub/more.csv"])
            assert part["record"]["key"].startswith(f"{ci.SEED_KIND}/demo_rows/")
            assert [o["key"].rsplit("/", 2)[-2:] for o in part["objects"]] == [["sub", "more.csv"]]
            assert _seed(store, data="demo_rows", path="rows.csv")["record"]["key"].endswith("/rows.csv")
            for request, needle in (({"data": "other"}, "demo_rows"),
                                    ({"data": "demo_rows", "path": "absent.csv"}, "absent.csv"),
                                    ({"data": "demo_rows", "bucket": "beta"}, "alpha")):
                assert needle in _seed(store, **request).get("error", ""), request
            assert store.sweep() == [], "seeded data sets are no write outside a call"


@pytest.mark.slow
def test_a_pinned_version_the_run_store_no_longer_holds_is_infrastructure_not_the_test(tmp_path):
    """The pin is the run's, not the change's: a seed whose pinned product the run's store no longer holds
    (its recipe.json version deleted since the launch) is answered as an error and recorded on the CI
    store (``infrastructure``), which the gate reads as a fault outside the change; the line names the
    store's own answer (botocore's error code: a HEAD's is its status), never a reading of ours."""
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"x\n"})
        gone = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        real.store.admin_client("s3").delete_object(Bucket="alpha", Key=gone.record["key"],
                                                    VersionId=gone.record["version_id"])
        with ci.throwaway(real.store, data_sets={"demo_rows": gone}) as store:
            assert "error" in _seed(store, data="demo_rows")
            assert len(store.infrastructure) == 1 and "demo_rows" in store.infrastructure[0], store.infrastructure
            # The version is read by its head first (M1's cache keeps heads), and botocore names a HEAD's
            # refusal by its status, the body-less answer's only code.
            assert "the run's store refused the read (404: Not Found)" in store.infrastructure[0], store.infrastructure


@pytest.mark.slow
def test_a_full_disk_while_caching_a_seed_is_infrastructure_in_its_own_words(tmp_path):
    """L1's follow-up: an ``OSError`` of the pipeline's own while it caches the fetched bytes (here a disk
    that is full) is no fault of the change and no store's: answered as an error and recorded on the CI
    store as the pipeline's own copy failure (``copy_failures``), worded as such, never as the run's
    store not answering (botocore's signal decides that, CLAUDE.md §1)."""
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        made = current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"r" * (64 << 10)})
        pin = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        (cache := tmp_path / "cache").mkdir()
        rows = made["objects"][0]
        # The cache's partial file of rows.csv lies on a full disk.
        name = hashlib.sha256(f"alpha\0{rows['key']}\0{rows['version_id']}".encode()).hexdigest()
        (cache / f"{name}.part").symlink_to("/dev/full")
        with ci.throwaway(real.store, data_sets={"demo_rows": pin}, cache=cache) as store:
            answer = _seed(store, data="demo_rows", path="rows.csv")
            assert "No space left on device" in answer.get("error", ""), answer
            assert store.infrastructure == [], store.infrastructure
            (line,) = store.copy_failures
            assert "demo_rows" in line and "No space left on device" in line and "did not answer" not in line, line


@pytest.mark.slow
def test_a_seeded_subset_names_the_pinned_product_it_was_cut_from(tmp_path):
    """Review L2: the recipe of ``seed(data=, paths=)`` names the pin's record in its settings, so the same
    file names cut from two pins never share a recipe (nor its hash, nor its folder)."""
    import psycopg

    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"a\n"})
        first = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"b\n"})
        second = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        cut = []
        for pin in (first, second):
            with ci.throwaway(real.store, data_sets={"demo_rows": pin}) as store:
                part = _seed(store, data="demo_rows", paths=["rows.csv"])
                with psycopg.connect(store.store.admin_dsn()) as conn:
                    (recipe,) = conn.execute("SELECT p.recipe FROM catalog.product p JOIN catalog.object o ON "
                                             "o.recipe_hash = p.recipe_hash WHERE o.key = %s AND o.version_id = %s",
                                             (part["record"]["key"], part["record"]["version_id"])).fetchone()
                assert recipe["settings"]["from"] == pin.record, recipe
                cut.append(part["record"]["key"])
        assert cut[0] != cut[1], cut


@pytest.mark.slow
def test_a_whole_seed_after_a_validation_copy_of_one_of_its_files_reuses_that_copy(tmp_path):
    """Review L3: the brief's validation record names one file of the pinned product, so the run's store
    already holds a copy of it; ``seed(data=)`` of that set reuses it, never storing the key again. A file
    named after its product's recipe.json is the copy the product made."""
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        made = current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"a\n", "more.csv": b"m\n"})
        pin = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        file_record = {k: made["objects"][0][k] for k in ("store", "bucket", "key", "version_id")}
        with ci.throwaway(real.store, data_sets={"demo_rows": pin}, validation=[file_record]) as store:
            (copied,) = json.loads(store.env[ci.ENV_VALIDATION])
            whole = _seed(store, data="demo_rows")
            assert "error" not in whole, whole
            assert copied in [{k: o[k] for k in copied} for o in whole["objects"]], (copied, whole)
            assert store.sweep() == []
        # And the other order: the product's recipe.json first, then one file it lists.
        with ci.throwaway(real.store, validation=[pin.record, file_record]) as store:
            product, single = json.loads(store.env[ci.ENV_VALIDATION])
            assert single["key"] == file_record["key"] and single["version_id"] != file_record["version_id"]
            assert store.sweep() == []


# ── DS3: the host's folders retired ───────────────────────────────────────────────────────────────


def test_a_configuration_still_naming_test_data_is_refused_naming_ci_yaml(monkeypatch):
    from auto_research import preflight

    assert "ci.yaml" in preflight.RETIRED_KEYS["test_data"] and "data_sets" in preflight.RETIRED_KEYS["test_data"]


def test_no_production_code_names_a_data_folder_variable_or_test_data():
    """The folder route is gone from the runtime: no ``TOOLKIT_DATA_<NAME>`` (``TOOLKIT_DATA_SETS``, the CI
    store's list of the sets it seeds, is no folder variable), no ``test_data`` reader."""
    src = Path(toolkit_contract.__file__).parent
    offenders = [f"{p.relative_to(src)}:{i}" for p in sorted(src.rglob("*.py"))
                 for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                 if "TOOLKIT_DATA_" in line.replace("TOOLKIT_DATA_SETS", "") or "test_data(" in line
                 or "DATA_VARIABLE_PREFIX" in line]
    assert offenders == [], offenders
    assert not hasattr(toolkit_contract, "test_data") and not hasattr(toolkit_contract, "data_variable")
    assert not hasattr(toolkit_contract, "check_toolkit_test_data")
    from auto_research.preflight import build_default_preflight

    names = {name for name, _ in build_default_preflight()._checks}
    assert "toolkit_data_sets" in names and "toolkit_test_data" not in names


# ── DS2: the gate's test run reads a data set by record ───────────────────────────────────────────

from tests.test_gate_store import (  # noqa: E402,F401 — fixtures and the store-tool repo of the gate tests
    _WRITES, _run, _store_repo, _tool, analysis_env, real_store, store_config)

_SEEDING_TEST = ("import json\nimport os\nimport socket\n\nimport pytest\n\n"
                 "from demo_utils.lib.demo_help import my_tool\n\n\n"
                 '@pytest.mark.data("demo_rows")\n'
                 "def test_my_tool():\n"
                 "    assert os.environ['TOOLKIT_DATA_SETS'].split() == ['demo_rows']\n"
                 "    assert not [k for k in os.environ if k.startswith('TOOLKIT_DATA_') and k != 'TOOLKIT_DATA_SETS']\n"
                 "    link = socket.socket(socket.AF_UNIX)\n"
                 "    link.connect(os.environ['TOOLKIT_STORE_SEED'])\n"
                 "    link.sendall(json.dumps({'data': 'demo_rows', 'path': 'one.txt'}).encode() + b'\\n')\n"
                 "    answer = json.loads(link.makefile().readline())\n"
                 "    assert answer['record']['bucket'] == 'data', answer\n"
                 "    assert my_tool(answer['record'], 's1')['stdout'] == 'rows=1'\n")


def _bind_demo_rows(real_store) -> None:
    """The launch's pins, bound as production binds them, for the gate's target toolkit: ``demo_rows`` the
    real store's product (a recipe.json listing two objects)."""
    from auto_research.store.ci import DataPin

    product = real_store["product"]
    toolkit_contract.bind_data_pins({toolkit_contract.pipeline_toolkit().name: {"demo_rows": DataPin(
        bucket="data", kind="k", subject="s", recipe_hash="cd" * 32, record=product)}})


@pytest.mark.slow
def test_a_data_test_reads_its_pinned_data_set_through_the_seed_channel_in_the_gate(
        tmp_path, store_config, real_store, monkeypatch):
    """No folder is bound into the gate's jail and no TOOLKIT_DATA_<NAME> is set: the data test asks the
    run's CI store for the pinned product's file and hands its record to the tool."""
    from tests.fixtures.toolkit import ROOT_CONFTEST

    monkeypatch.setattr(toolkit_contract, "_PINS", None, raising=False)
    _bind_demo_rows(real_store)
    (tmp_path / "t").mkdir()
    repo = _store_repo(tmp_path / "t", _tool(), "    res = 1\n", _WRITES, base_files={"conftest.py": ROOT_CONFTEST},
                       extra_files={"demo_utils/tests/test_my_tool.py": _SEEDING_TEST})
    report = _run(repo, [real_store["plain"]])
    assert report.passed, [(c.name, c.detail) for c in (*report.layer_a, *report.layer_b) if not c.passed]
    assert next(c for c in report.layer_b if c.name == "layer_b.data").detail == "1 data tests ran"


@pytest.mark.slow
def test_a_package_whose_tests_name_a_data_set_gets_a_store_without_a_store_tool(
        tmp_path, store_config, real_store, monkeypatch):
    """Main's ruling Q6: data sets live in the store, so a package naming one gets a throwaway store even
    when no tool of it reads or writes a store."""
    from tests.fixtures.toolkit import ROOT_CONFTEST
    from tests.test_gate_returns import _repo

    monkeypatch.setattr(toolkit_contract, "_PINS", None, raising=False)
    _bind_demo_rows(real_store)
    tool = "def my_tool(src, subject):\n    return {'stdout': 'done'}\n"
    test = ("import json\nimport os\nimport socket\n\nimport pytest\n\n\n"
            '@pytest.mark.data("demo_rows")\n'
            "def test_reads_the_set():\n"
            "    link = socket.socket(socket.AF_UNIX)\n"
            "    link.connect(os.environ['TOOLKIT_STORE_SEED'])\n"
            "    link.sendall(json.dumps({'data': 'demo_rows'}).encode() + b'\\n')\n"
            "    assert json.loads(link.makefile().readline())['record']['key'].endswith('/recipe.json')\n")
    from tests.test_gate_store import _MANIFEST

    manifest = _MANIFEST.replace('"kind": "record"', '"kind": "setting"') % ""
    repo = _repo(tmp_path, tool, "    res = my_tool({}, 's1')\n", base_files={"conftest.py": ROOT_CONFTEST},
                 extra_files={"demo_utils/skills/__init__.py": manifest, "demo_utils/tests/test_set.py": test})
    report = _run(repo, [real_store["plain"]])  # a brief names one record at least (ToolSpec)
    assert report.passed, [(c.name, c.detail) for c in (*report.layer_a, *report.layer_b) if not c.passed]


def test_the_text_a_coder_reads_when_a_data_test_skipped_names_the_seed_channel_never_a_folder_variable():
    from auto_research.sandbox import gate

    detail = gate._data_skip_detail(["x (data demo_rows) was skipped: absent"])
    assert "TOOLKIT_DATA_" not in detail and "seed" in detail and "data=" in detail, detail


def test_no_production_code_keeps_the_lead_facing_test_rules():
    """``gate.ci_test_rules`` had no production reader (the lead never read it): deleted, main's ruling
    2026-12-15."""
    from auto_research.sandbox import gate

    assert not hasattr(gate, "ci_test_rules")


# ── main's rulings 2026-12-15: M2, the declared jobs' data tests; M1, the prefetch; L1's follow-up ──


def test_the_launch_refuses_an_undeclared_data_mark_in_a_declared_jobs_tests(tmp_path):
    """M2: ``data_needs`` reads the test paths of the toolkit's declared ``ci.yaml`` jobs beside its
    packages, so a mark there naming a set the file does not declare refuses the launch too."""
    marked = _DATA_TEST.replace("demo_rows", "demo_cols")
    root = _toolkit(tmp_path, _JOBS + _SETS, extra={"support/tests/test_cols.py": marked})
    contract = toolkit_contract.bind(_config(root))[0]
    assert toolkit_contract.data_needs(contract)[0] == {"demo_cols": ["support/tests/test_cols.py"]}
    toolkit_contract.bind_data_pins({"research_toolkit": {"demo_rows": _pin(),
                                                           "demo_other": _pin("demo_other", bucket="beta")}})
    with pytest.raises(RuntimeError, match=r"support/tests/test_cols\.py names data set 'demo_cols'"):
        _check("toolkit_data_sets")()


_JOB_DATA_TEST = ('import json\nimport os\nimport socket\n\nimport pytest\n\n\n@pytest.mark.data("demo_rows")\n'
                  'def test_the_job_reads_the_set():\n'
                  '    link = socket.socket(socket.AF_UNIX)\n'
                  '    link.connect(os.environ["TOOLKIT_STORE_SEED"])\n'
                  '    link.sendall(json.dumps({"data": "demo_rows"}).encode() + b"\\n")\n'
                  '    answer = json.loads(link.makefile().readline())\n'
                  '    assert answer["record"]["key"].endswith("/recipe.json"), answer\n')


def _job_repo(tmp_path, env: str | None = None, job_files: dict[str, str] | None = None, package_data: bool = True):
    """A toolkit whose package has a data test on ``demo_rows`` (unless ``package_data`` is false) and whose
    declared job ``support`` (in ``env``, default the contract's) runs ``job_files`` (default one data test
    on ``demo_rows``); bound as a launch binds it."""
    from tests.fixtures.toolkit import ROOT_CONFTEST
    from tests.test_gate_returns import _CLEAN_TOOL, _DATA_TEST as PACKAGE_DATA_TEST, _bind_repo, _repo

    job = "jobs:\n  - name: support\n    tests: [support/tests/]\n" + (f"    env: {env}\n" if env else "")
    files = job_files if job_files is not None else {"support/tests/test_job_set.py": _JOB_DATA_TEST}
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={
        "conftest.py": ROOT_CONFTEST, "ci.yaml": job, "support/__init__.py": "", "support/tests/__init__.py": "",
        **files}, extra_files={"demo_utils/tests/test_rows.py": PACKAGE_DATA_TEST} if package_data else None)
    _bind_repo(repo)
    return repo


@pytest.mark.slow
def test_a_declared_jobs_data_test_gets_a_store_and_its_pinned_set(tmp_path, store_config, real_store):
    """M2: a declared job whose tests name a data set runs with a throwaway store seeding the pinned
    sets, as a package's tests do, so its data test runs and the job passes."""
    from auto_research.sandbox import gate
    from tests.test_gate_returns import _gate

    repo = _job_repo(tmp_path)
    _bind_demo_rows(real_store)
    report = _gate(repo)
    job = next(c for c in report.layer_b if c.name == "toolkit.support")
    assert job.passed and report.passed, (job.detail, report.reason)
    assert {j.name: j.status for j in report.jobs}["toolkit.support"] == "pass"
    assert gate.INFRA_REAL_STORE not in {c.name for c in report.layer_b}


class _Runner:
    """The pytest runs of a CI test run, as the coder's ``run_ci`` hands its stoppable runner in:
    run as they are, counted, with whether one is going on now (``running``)."""

    stopped = False

    def __init__(self) -> None:
        self.calls, self.running = 0, False

    def __call__(self, argv, **kwargs):
        import subprocess

        self.calls += 1
        self.running = True
        try:
            return subprocess.run(argv, **kwargs)
        finally:
            self.running = False


def _watch_run_store(monkeypatch, real_store, runner: _Runner | None = None) -> list[tuple[str, bool, tuple]]:
    """Every request this process sends the run's store (the configured one) through an S3 client of
    its (``store.config.s3_client``, which every client of a store is built by): ``(method, a pytest run
    was going on, its positional arguments)``."""
    from auto_research.store import config

    root, made, seen = Path(real_store["entry"]["root"]), config.s3_client, []

    class Watched:
        def __init__(self, client) -> None:
            self._client = client

        def __getattr__(self, name):
            attr = getattr(self._client, name)
            if not callable(attr):
                return attr

            def call(*args, **kwargs):
                seen.append((name, bool(runner and runner.running), args))
                return attr(*args, **kwargs)
            return call

    def s3_client(store, service: str = "s3", **kwargs):
        client = made(store, service, **kwargs)
        return Watched(client) if service == "s3" and Path(getattr(store, "root", "")) == root else client

    monkeypatch.setattr(config, "s3_client", s3_client)
    return seen


@pytest.mark.slow
def test_a_data_tests_seed_reads_no_run_store_while_its_pytest_runs(tmp_path, store_config, real_store, monkeypatch):
    """M1: the pinned products of the data sets the tree's tests name are fetched before pytest starts,
    outside its timeout, so a test's seed is a local copy into its throwaway store: no request reaches
    the run's store while a pytest run goes on."""
    from auto_research.sandbox import gate
    from tests.fixtures.toolkit import ROOT_CONFTEST
    from tests.test_gate import _spec
    from tests.test_gate_returns import _CLEAN_TOOL, _DATA_TEST as PACKAGE_DATA_TEST, _repo

    _bind_demo_rows(real_store)
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={"conftest.py": ROOT_CONFTEST},
                 extra_files={"demo_utils/tests/test_rows.py": PACKAGE_DATA_TEST})
    runner = _Runner()
    seen = _watch_run_store(monkeypatch, real_store, runner)
    run = asyncio.run(gate.run_tests_job(repo, _spec(), runner=runner))
    assert run.passed, [(c.name, c.detail) for c in run.checks if not c.passed]
    assert runner.calls and [s[0] for s in seen if not s[1]], "the product was fetched, before pytest ran"
    assert [s[0] for s in seen if s[1]] == [], "a seed read the run's store while pytest ran"


@pytest.mark.slow
def test_one_cache_per_gate_run_reads_each_pinned_object_from_the_run_store_once(
        tmp_path, store_config, real_store, monkeypatch):
    """M1: one cache for the whole gate run, not one per environment group: the package's data test (the
    default environment) and the declared job's (another environment) seed the same set, and each of its
    objects is read from the run's store once."""
    from collections import Counter

    from auto_research.sandbox import gate
    from auto_research.sandbox.envs import Environment
    from tests.test_gate_returns import _gate

    host = Environment(name="host", prefix=Path(__import__("sys").prefix), owner="human")

    async def every_env_is_host(export, env_id):  # two groups, one interpreter: no conda build here
        return host, ""

    monkeypatch.setattr(gate, "_gate_environment", every_env_is_host)
    repo = _job_repo(tmp_path, env="archive")
    _bind_demo_rows(real_store)
    seen = _watch_run_store(monkeypatch, real_store)
    report = _gate(repo)
    assert report.passed, [(c.name, c.detail) for c in report.layer_b if not c.passed]
    downloads = Counter(args[1] for name, _running, args in seen if name == "download_fileobj")
    assert set(downloads) == {"k/s/abcd1234/recipe.json", "k/s/abcd1234/one.txt", "k/s/abcd1234/two.txt"}, downloads
    assert set(downloads.values()) == {1}, downloads


def _jailed_runs(monkeypatch) -> list[int]:
    """Counts the pytest runs the gate starts (each is jailed through ``gate._jailed_pytest``)."""
    from auto_research.sandbox import gate

    runs, jailed = [], gate._jailed_pytest

    def counted(*args, **kwargs):
        runs.append(1)
        return jailed(*args, **kwargs)

    monkeypatch.setattr(gate, "_jailed_pytest", counted)
    return runs


@pytest.mark.slow
def test_a_prefetch_past_its_bound_is_infrastructure_and_no_test_runs(tmp_path, store_config, real_store, monkeypatch):
    """M1: the prefetch is bounded by the gate's test timeout (its own budget, outside pytest's); past it
    the run's store did not serve the set in time: infrastructure, stopping before any test runs."""
    from auto_research.sandbox import gate
    from tests.fixtures.toolkit import ROOT_CONFTEST
    from tests.test_gate_returns import _CLEAN_TOOL, _DATA_TEST as PACKAGE_DATA_TEST, _gate, _repo

    monkeypatch.setattr(gate, "_gate_test_timeout", lambda worktree, targets, target=None: 0)
    _bind_demo_rows(real_store)
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={"conftest.py": ROOT_CONFTEST},
                 extra_files={"demo_utils/tests/test_rows.py": PACKAGE_DATA_TEST})
    runs = _jailed_runs(monkeypatch)
    report = _gate(repo)
    assert not report.passed and report.infrastructure == "recurring", report.reason
    (check,) = report.layer_b
    assert check.name == gate.INFRA_REAL_STORE and "demo_rows" in check.detail and "within 0 s" in check.detail, check
    assert runs == [], "no test runs once the prefetch failed"


_FULL_DISK_SEED = ("import json\nimport os\nimport socket\n\n"
                   "def test_seeds_the_set_unmarked():\n"
                   "    link = socket.socket(socket.AF_UNIX)\n"
                   "    link.connect(os.environ['TOOLKIT_STORE_SEED'])\n"
                   "    link.sendall(json.dumps({'data': 'demo_rows'}).encode() + b'\\n')\n"
                   "    assert 'record' in json.loads(link.makefile().readline())\n")


@pytest.mark.slow
@pytest.mark.parametrize("route", ["prefetch", "seed", "validation"])
def test_a_full_disk_while_caching_is_the_pipelines_infrastructure_never_the_change(
        tmp_path, store_config, real_store, monkeypatch, route):
    """L1's follow-up: an ``OSError`` of the pipeline's own while it caches a pinned product (a full disk)
    is a fault outside the change, recorded as infrastructure in its own words (never "did not answer"),
    whether it struck the prefetch (a data test names the set), a seed no data mark announced or the
    copy of the brief's validation data."""
    import tempfile

    from auto_research.sandbox import gate
    from tests.fixtures.toolkit import ROOT_CONFTEST
    from tests.test_gate_returns import _CLEAN_TOOL, _DATA_TEST as PACKAGE_DATA_TEST, _repo
    from tests.test_gate_store import _run as gate_run

    product = real_store["product"] if route != "validation" else real_store["plain"]
    made = tempfile.mkdtemp

    def full_cache(*args, **kwargs):  # the gate's cache folder lies on a full disk
        folder = made(*args, **kwargs)
        if kwargs.get("prefix") == "ar-ci-copies-":
            name = hashlib.sha256(f"data\0{product['key']}\0{product['version_id']}".encode()).hexdigest()
            (Path(folder) / f"{name}.part").symlink_to("/dev/full")
        return folder

    monkeypatch.setattr(tempfile, "mkdtemp", full_cache)
    _bind_demo_rows(real_store)
    if route == "prefetch":
        repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={"conftest.py": ROOT_CONFTEST},
                     extra_files={"demo_utils/tests/test_rows.py": PACKAGE_DATA_TEST})
    else:  # a package with a store tool gets a store; its test seeds the set without naming it in a mark
        (tmp_path / "t").mkdir()
        repo = _store_repo(tmp_path / "t", _tool(), "    res = 1\n", _WRITES, base_files={"conftest.py": ROOT_CONFTEST},
                           extra_files={"demo_utils/tests/test_seed.py": _FULL_DISK_SEED})
    named = "k/s/a.dat" if route == "validation" else "demo_rows"
    runs = _jailed_runs(monkeypatch)
    report = gate_run(repo, [real_store["plain"]])
    assert not report.passed and report.infrastructure == "recurring", report.reason
    check = next(c for c in report.layer_b if not c.passed)
    assert check.name == gate.INFRA_CI_COPY, check
    assert "No space left on device" in check.detail and named in check.detail, check.detail
    assert "did not answer" not in check.detail and "lies outside it" in check.detail, check.detail
    assert (runs == []) is (route != "seed"), runs


# ── R8-8 (main's ruling 2026-12-15): a declared job's store tests get a throwaway store ──────────


_STORE_FIXTURE = ("import os\n\nimport pytest\n\n\n@pytest.fixture\ndef store():\n"
                  "    if not os.environ.get('TOOLKIT_STORE'):\n        pytest.skip('store: TOOLKIT_STORE is unset')\n"
                  "    return {'store': os.environ['TOOLKIT_STORE']}\n")


@pytest.mark.parametrize("test, named", [
    ("def test_x(store):\n    pass\n", True),
    ("def test_x(tmp_path, *, seed):\n    pass\n", True),
    ("import pytest\n\n\n@pytest.mark.usefixtures('store')\ndef test_x():\n    pass\n", True),
    ("def test_x(tmp_path):\n    store = 1\n", False),
], ids=["store", "seed", "usefixtures", "a_local_name"])
def test_a_declared_jobs_test_taking_the_store_fixture_is_found_statically(tmp_path, test, named):
    """R8-8: ``store_needs`` names each file under a declared job's test paths whose tests take the
    throwaway store (the toolkit conftest's ``store`` or ``seed`` fixture), read as ``data_needs`` reads
    its marks; a package's tests are not its (a package gets a store from its store tools)."""
    root = _toolkit(tmp_path, _JOBS, extra={"support/tests/test_store.py": test,
                                            "demo_utils/tests/test_pkg.py": "def test_p(store):\n    pass\n"})
    contract = toolkit_contract.bind(_config(root))[0]
    assert toolkit_contract.store_needs(contract) == (["support/tests/test_store.py"] if named else [])


_JOB_STORE_TEST = ("import os\n\n\ndef test_the_job_has_the_store(store):\n"
                   "    assert store['store'] == os.environ['TOOLKIT_STORE']\n"
                   "    assert os.environ.get('AWS_ACCESS_KEY_ID') and os.environ.get('PGUSER')\n")


@pytest.mark.slow
def test_a_declared_jobs_store_test_runs_against_a_throwaway_store_and_never_skips(
        tmp_path, store_config, monkeypatch):
    """R8-8: a declared job whose tests take the store fixture gets a throwaway CI store, as a package
    declaring a store tool does, so its store test runs (it skipped before, and the job then passed no
    test)."""
    from auto_research.sandbox import gate
    from tests.test_gate_returns import _gate

    outcomes, parse = [], gate._parse_junit_outcomes
    monkeypatch.setattr(gate, "_parse_junit_outcomes", lambda path: outcomes.append(parse(path)) or outcomes[-1])
    repo = _job_repo(tmp_path, package_data=False, job_files={
        "support/tests/conftest.py": _STORE_FIXTURE, "support/tests/test_job_store.py": _JOB_STORE_TEST})
    report = _gate(repo)
    job = next(c for c in report.layer_b if c.name == "toolkit.support")
    assert job.passed and report.passed, (job.detail, report.reason)
    ran = {t: o for run in outcomes for t, o in run.items() if "test_the_job_has_the_store" in t}
    assert ran and set(ran.values()) == {"PASSED"}, ran


_JOB_WRITES = ("import boto3\n\n\ndef test_the_helper_writes_the_store_itself(store):\n"
               "    boto3.client('s3').put_object(Bucket='alpha', Key='helper/x.txt', Body=b'x')\n")


@pytest.mark.slow
def test_a_declared_jobs_own_writes_are_not_swept_while_the_changes_tests_still_are(tmp_path, store_config,
                                                                                      real_store):
    """R8-8, main's ruling A: a declared job's runs get no final sweep (the toolkit's own frozen checks;
    storelib's tests write through produce by design), so a write its test makes outside every tool call
    fails nothing. The change's own tests keep the sweep (``test_a_version_written_outside_every_call_fails_the_run``)."""
    from tests.test_gate_returns import _gate

    repo = _job_repo(tmp_path, package_data=False, job_files={
        "support/tests/conftest.py": _STORE_FIXTURE, "support/tests/test_job_writes.py": _JOB_WRITES})
    report = _gate(repo)
    assert report.passed, [(c.name, c.detail) for c in report.layer_b if not c.passed]
    assert "layer_b.returns.store" not in {c.name for c in report.layer_b}
    # The change's own test writing the same way still fails the change.
    (tmp_path / "own").mkdir()
    own = _store_repo(tmp_path / "own", _tool(), "    res = 1\n", _WRITES, extra_files={
        "demo_utils/tests/test_own_writes.py": "import boto3\n\n\ndef test_own_writes():\n"
        "    boto3.client('s3').put_object(Bucket='alpha', Key='helper/y.txt', Body=b'y')\n"})
    from tests.test_gate_store import _run as gate_run

    swept = gate_run(own, [real_store["plain"]])
    check = next(c for c in swept.layer_b if c.name == "layer_b.returns.store")
    assert not check.passed and "alpha/helper/y.txt" in check.detail and not swept.passed, check


# ── re-review H1, M2, L2 (2026-12-15) ─────────────────────────────────────────────────────────────


_SLOW_DATA = ('import pytest\n\n\n@pytest.mark.slow\n@pytest.mark.data("demo_rows")\ndef test_slow_rows():\n'
              '    assert True\n')
_FAST_DATA = 'import pytest\n\n\n@pytest.mark.data("demo_other")\ndef test_fast_other():\n    assert True\n'
_MODULE_SLOW = ('import pytest\n\npytestmark = [pytest.mark.slow, pytest.mark.data("demo_mod")]\n\n\n'
                'def test_mod():\n    assert True\n')
_PARAM_DATA = ('import pytest\n\n\n@pytest.mark.parametrize("x", [pytest.param(1, marks=pytest.mark.data("demo_param"))])\n'
               'def test_param(x):\n    assert x\n')


def test_the_data_sets_a_run_executes_are_read_from_its_own_files_and_selection(tmp_path):
    """H1: ``data_needs(paths=, marks=)`` names the sets of the files a run executes, only on tests its
    ``-m`` selection keeps (a slow data test is not the fast regression run's; a module's ``pytestmark``
    counts); a mark it cannot place on a test (a ``pytest.param``'s) is kept."""
    root = _toolkit(tmp_path, _JOBS, extra={"demo_utils/tests/test_slow.py": _SLOW_DATA,
                                            "demo_utils/tests/test_fast.py": _FAST_DATA,
                                            "demo_utils/tests/test_mod.py": _MODULE_SLOW,
                                            "demo_utils/tests/test_param.py": _PARAM_DATA,
                                            "support/tests/test_job.py": _DATA_TEST})
    contract = toolkit_contract.bind(_config(root))[0]
    every = toolkit_contract.data_needs(contract)[0]
    assert set(every) == {"demo_rows", "demo_other", "demo_mod", "demo_param"}, every
    fast = toolkit_contract.data_needs(contract, paths=["demo_utils/tests"], marks="not slow and not live")[0]
    assert set(fast) == {"demo_other", "demo_param"}, fast
    change = toolkit_contract.data_needs(contract, paths=["demo_utils/tests/test_slow.py"], marks="not (live)")[0]
    assert change == {"demo_rows": ["demo_utils/tests/test_slow.py"]}, change
    assert toolkit_contract.data_needs(contract, paths=["support/tests/"], marks="not slow and not live")[0] == {
        "demo_rows": ["support/tests/test_job.py"]}
    assert toolkit_contract.data_needs(contract, paths=[], marks="not (live)")[0] == {}


@pytest.mark.slow
def test_a_change_with_no_data_test_fetches_no_data_set_and_is_judged(
        tmp_path, store_config, real_store, monkeypatch):
    """H1: a gate run prefetches only the sets the files each run executes name, so a change with no data
    test, beside a slow data test of the toolkit and a store-fixture declared job, sends the run's store
    nothing and is judged on its own, even with a pin the store cannot serve; so is the launch's base check
    of the declared job."""
    from auto_research.sandbox import gate
    from auto_research.store.ci import DataPin

    repo = _job_repo(tmp_path, package_data=False, job_files={
        "demo_utils/tests/test_rows_slow.py": _SLOW_DATA.replace("demo_rows", "demo_rows"),
        "support/tests/conftest.py": _STORE_FIXTURE, "support/tests/test_job_store.py": _JOB_STORE_TEST})
    toolkit_contract.bind_data_pins({toolkit_contract.pipeline_toolkit().name: {"demo_rows": DataPin(
        bucket="data", kind="k", subject="s", recipe_hash="cd" * 32,
        record={**real_store["product"], "version_id": "no-such-version"})}})
    seen = _watch_run_store(monkeypatch, real_store)
    from tests.test_gate_returns import _gate

    report = _gate(repo)
    assert report.passed and report.infrastructure == "", [(c.name, c.detail) for c in report.layer_b if not c.passed]
    assert seen == [], "no request reached the run's store"
    contract = toolkit_contract.pipeline_toolkit()
    (job,) = asyncio.run(gate._declared_jobs_on_base(contract, toolkit_contract.declared_ci(contract).jobs))
    assert job.passed, job.detail
    assert seen == [], "the base check fetched nothing either"


def _stalled_clock(monkeypatch, partial: Path):
    """The prefetch's clock (``store.ci``'s ``time``) jumps an hour on once ``partial`` holds bytes: a
    download whose stream is still flowing when its bound passes."""
    import time
    import types

    from auto_research.store import ci

    def monotonic():
        return time.monotonic() + (3600 if partial.exists() and partial.stat().st_size else 0)

    kept = {n: getattr(time, n) for n in dir(time) if not n.startswith("_") and n != "monotonic"}
    monkeypatch.setattr(ci, "time", types.SimpleNamespace(**kept, monotonic=monotonic))


@pytest.mark.slow
def test_a_write_after_the_prefetchs_bound_stops_the_copy(tmp_path, monkeypatch):
    """M2 (review L1): the bound holds inside a download: a write after it raises, the copy stops, its
    partial file never becomes the cached object, and the failure names the bound."""
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        made = current_product(real.store, "alpha", "rows", "0101", {"big.bin": b"\x01" * (48 << 20)})
        pin = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        big = made["objects"][0]
        (cache := tmp_path / "cache").mkdir()
        cached = ci._cache_file(cache, "alpha", big["key"], big["version_id"])
        _stalled_clock(monkeypatch, cached.with_suffix(".part"))
        with pytest.raises(ci.PrefetchFailed, match=r"demo_rows.*within 30 s"):
            ci.prefetch(real.store, {"demo_rows": pin}, cache, timeout_s=30)
        assert not cached.exists(), "a cut copy is never the cached object"
        assert 0 < cached.with_suffix(".part").stat().st_size < (48 << 20), "the copy stopped mid-stream"


def test_the_prefetch_reads_the_run_store_with_one_attempt(monkeypatch):
    """M2: the prefetch's client makes one attempt per request (``store.config.s3_client(attempts=1)``, as
    the ingest's), and its download one attempt (s3transfer's ``num_download_attempts``), so its own bound
    holds; ``ci_run_limit_s`` counts one stalled request past it."""
    from auto_research.env import runtime_timeouts
    from auto_research.sandbox import gate
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    for name in ("UNSET_A", "UNSET_B", "UNSET_C"):
        monkeypatch.setenv(name, "secret-of-a-store-nobody-serves")
    client = ci._prefetch_client(_mirror())
    assert client.meta.config.retries["total_max_attempts"] == 1
    assert ci._transfer_config().num_download_attempts == 1
    from pathlib import Path as P

    over = runtime_timeouts().store_connect_s + ci.PREFETCH_READ_TIMEOUT_S
    import inspect

    from auto_research.sandbox.env_build import build

    import math

    assert gate.ci_run_limit_s(P("/tmp/wt")) == math.ceil(
        int(inspect.signature(build).parameters["timeout_s"].default) + 4 * gate._gate_test_timeout(P("/tmp/wt"), {})
        + over)


@pytest.mark.slow
def test_a_version_the_run_store_no_longer_holds_says_it_is_gone(tmp_path):
    """L2: a refusal whose code says the version is missing (404, NoSuchKey, NoSuchVersion) adds plainly
    that the version is gone."""
    from auto_research.store import ci
    from tests.test_gate_store import _mirror

    with ci.throwaway(_mirror()) as real:
        current_product(real.store, "alpha", "rows", "0101", {"rows.csv": b"x\n"})
        gone = pinned(real.store, "demo_rows", "alpha", "rows", "0101")
        real.store.admin_client("s3").delete_object(Bucket="alpha", Key=gone.record["key"],
                                                    VersionId=gone.record["version_id"])
        with pytest.raises(ci.PrefetchFailed, match=r"refused the read \(404: Not Found\) \(that version is gone\)"):
            ci.prefetch(real.store, {"demo_rows": gone}, tmp_path, timeout_s=60)
