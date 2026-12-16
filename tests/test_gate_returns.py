"""Deterministic tests for the gate's dynamic return check [G15] (`sandbox/returns.py`).

Each case builds a throwaway toolkit repo, commits a base, adds one tool + manifest entry + test
uncommitted (so the tool is "new" to the diff), and runs the REAL `run_gate` with its REAL default
Layer-B runner — two pytest subprocesses with the recorder plugin. Two things are swapped for the
suite: the analysis interpreter is this one (it has what the tools below import), and the jail's
allow-list is empty (the gate binds what its run needs: the worktree, the environment's prefix).
Everything the check judges with is the runtime's own code; the tests run in the real jail.
"""

from __future__ import annotations

import asyncio
import inspect
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from auto_research.sandbox import gate, returns
from auto_research.sandbox.gate import run_gate
from auto_research.toolkit_contract import pipeline_toolkit
from tests.test_gate import _git, _make_repo, _spec

_MANIFEST = (
    'TOOL_MANIFEST = {\n  "research_toolkit.demo_utils.my_tool": {\n'
    '    "module": "demo_utils.lib.demo_help", "fn": "my_tool",\n'
    '    "description": "d", "args_schema": {"properties": {\n'
    '        "out_dir": {"kind": "output", "shape": "folder"},\n'
    '        "out_path": {"kind": "output", "shape": "file"},\n'
    '        "data_path": {"kind": "path"}, "save_path": {"kind": "path"},\n'
    '        "log_path": {"kind": "path"}}},\n'
    '    "returns": {"$stdout": "measured", "$products": "log", "/*": "measured"}}}\n'
)
_FIG = ('{"path": png, "caption": "c", "mime_type": "image/png", "produced_by": "t", '
        '"created_at": "2026-01-01T00:00:00Z", "sha256": hashlib.sha256(open(png, "rb").read()).hexdigest()}')

# (tool body, test body). The test always calls `my_tool(tmp_path)`; every tool takes `out_dir`.
CLEAN = {
    "csv_declared_as_a_product": (  # its numbers stand in the declared file (B2)
        "def my_tool(out_dir):\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    return {'stdout': f'wrote {p}', 'pd': 0.0412, 'products': [{'path': p, 'caption': 'PD per band'}]}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "scratch_in_a_temporary_folder": (  # the program's bookkeeping: never minted, never checked
        "def my_tool(out_dir):\n"
        "    import tempfile\n"
        "    work = tempfile.mkdtemp()\n"
        "    open(os.path.join(work, 'params.par'), 'w').write('p=1\\n')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "a_jit_cache_beside_the_source": (  # numba-style files in the package's __pycache__
        "def my_tool(out_dir):\n"
        "    cache = os.path.join(os.path.dirname(__file__), '__pycache__')\n"
        "    os.makedirs(cache, exist_ok=True)\n"
        "    open(os.path.join(cache, 'demo_help.my_tool-1.py313.nbi'), 'wb').write(b'x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "an_input_staged_into_the_output_by_a_link": (  # staging (toolkit e1c21f8): no product, no write
        "def my_tool(out_dir, data_path):\n"
        "    os.symlink(os.path.join(str(data_path), 'evt.fits'), os.path.join(str(out_dir), 'evt.fits'))\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'data').mkdir()\n    (tmp_path / 'data' / 'evt.fits').write_bytes(b'EVT')\n"
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out', tmp_path / 'data')\n",
    ),
    "a_path_argument_in_the_temp_area_stays_scratch": (
        "def my_tool(log_path):\n"
        "    open(log_path, 'w').write('fit log\\n')\n"
        "    return {'stdout': 'pd=0.0412', 'pd': 0.0412}\n",
        "    import tempfile, os\n    res = my_tool(os.path.join(tempfile.mkdtemp(), 'fit.log'))\n",
    ),
    "each_watched_call_gets_its_own_parameter_folder": (  # G4: the recorder, as the REPL does
        "def my_tool(out_dir):\n"
        "    user = os.environ['PFILES'].split(';')[0]\n"
        "    seen = len(os.listdir(user))\n"
        "    open(os.path.join(user, 'fit.par'), 'w').write('learned')\n"
        "    return {'stdout': f'ok {seen}'}\n",
        "    import os\n    (tmp_path / 'u').mkdir()\n    os.environ['PFILES'] = f\"{tmp_path / 'u'};/opt/sys\"\n"
        "    first, second = my_tool(tmp_path / 'u'), my_tool(tmp_path / 'u')\n"
        "    assert first['stdout'] == second['stdout'] == 'ok 0', (first, second)\n"
        "    assert os.environ['PFILES'] == f\"{tmp_path / 'u'};/opt/sys\"\n    res = first\n",
    ),
    "scratch_in_the_home_caches": (
        "def my_tool(out_dir):\n"
        "    cache = os.path.join(os.path.expanduser('~'), '.cache', 'demo')\n"
        "    os.makedirs(cache, exist_ok=True)\n"
        "    open(os.path.join(cache, 'index.json'), 'w').write('{}')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "figure": (
        "def my_tool(out_dir):\n"
        "    png = os.path.join(str(out_dir), 'f.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        f"    return {{'stdout': 'plotted', 'figures': [{_FIG}]}}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "empty_stdout_keys_are_the_text": (
        "def my_tool(out_dir):\n    return {'pd': 0.0412, 'n': 17}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "opt_in_figure_and_table_under_the_output": (
        "def my_tool(out_dir):\n"
        "    png = os.path.join(str(out_dir), 'f.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        f"    return {{'stdout': 'pd=0.0412', 'figures': [{_FIG}], 'table': p,\n"
        "            'products': [{'path': p, 'caption': 'PD per band'}]}\n",
        "    res = my_tool(tmp_path)\n",
    ),
    "failed_call_is_not_judged": (
        "def my_tool(out_dir):\n    return {'stdout': 'no data', 'exit_code': 1, 'pd': 0.5}\n",
        "    res = my_tool(tmp_path)\n",
    ),
}

BREACHES = {
    "transmit": (
        "def my_tool(out_dir):\n    return {'stdout': 'n=3', 'n': {3}}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.transmit",
    ),
    "figure_missing_key": (
        "def my_tool(out_dir):\n"
        "    png = os.path.join(str(out_dir), 'f.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        "    fig = dict(path=png, caption='c')\n"
        "    return {'stdout': 'plotted', 'figures': [fig]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.figure",
    ),
    "figure_file_absent": (
        "def my_tool(out_dir):\n"
        "    png = os.path.join(str(out_dir), 'f.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        f"    fig = {_FIG}\n"
        "    os.remove(png)\n"
        "    return {'stdout': 'plotted', 'figures': [fig]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.figure",
    ),
    "product_file_absent": (
        "def my_tool(out_dir):\n"
        "    p = os.path.join(str(out_dir), 'gone.csv')\n"
        "    return {'stdout': 'done', 'products': [{'path': p, 'caption': 'PD per band'}]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.receipted",
    ),
    "product_malformed": (
        "def my_tool(out_dir):\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    return {'stdout': 'done', 'products': [{'path': p}]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.receipted",
    ),
    "unparseable_table": (
        "def my_tool(out_dir, out_path):\n"
        "    open(out_path, 'w').write('just one line of prose\\n')\n"
        "    return {'stdout': f'wrote {out_path}', 'products': [{'path': out_path, 'caption': 't'}]}\n",
        "    res = my_tool(tmp_path, out_path=str(tmp_path / 'r.csv'))\n",
        "layer_b.returns.table",
    ),
    "product_outside_output": (
        "def my_tool(out_dir):\n"
        "    p = os.path.join(os.path.dirname(str(out_dir)), 'stray.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    return {'stdout': 'pd=0.0412', 'products': [{'path': p, 'caption': 'PD per band'}]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "figure_outside_output": (
        "def my_tool(out_dir):\n"
        "    png = os.path.join(os.path.dirname(str(out_dir)), 'stray.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        f"    return {{'stdout': 'plotted', 'figures': [{_FIG}]}}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "undeclared_returned_product": (
        "def my_tool(out_dir):\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    return {'stdout': 'pd=0.0412', 'table': p}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "product_through_a_link": (
        "def my_tool(out_dir):\n"
        "    real = os.path.join(os.path.dirname(str(out_dir)), 'real.csv')\n"
        "    open(real, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    os.symlink(real, p)\n"
        "    return {'stdout': 'pd=0.0412', 'products': [{'path': p, 'caption': 'PD per band'}]}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "products_past_the_cap": (
        "def my_tool(out_dir):\n"
        "    out = []\n"
        "    for i in range(21):\n"
        "        p = os.path.join(str(out_dir), f'p{i}.txt')\n"
        "        open(p, 'w').write('x')\n"
        "        out.append({'path': p, 'caption': f'part {i}'})\n"
        "    return {'stdout': 'done', 'products': out}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "product_that_is_also_a_figure": (  # the runtime mints the file once and drops the product
        "def my_tool(out_dir):\n"
        "    png = os.path.join(str(out_dir), 'f.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        f"    return {{'stdout': 'plotted', 'figures': [{_FIG}], 'products': [{{'path': png, 'caption': 'f'}}]}}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "undeclared_file_in_a_nested_key": (
        "def my_tool(out_dir):\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
        "    return {'stdout': 'pd=0.0412', 'files': {'tables': [p]}}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "legacy_save_path_figure_elsewhere": (
        "def my_tool(save_path):\n"
        "    png = os.path.join(os.path.dirname(os.path.dirname(str(save_path))), 'stray.png')\n"
        "    open(png, 'wb').write(b'\\x89PNG')\n"
        f"    return {{'stdout': 'plotted', 'figures': [{_FIG}]}}\n",
        "    (tmp_path / 'f').mkdir()\n    res = my_tool(str(tmp_path / 'f' / 'pd.png'))\n",
        "layer_b.returns.placed",
    ),
    "undeclared_file_in_an_output_folder": (  # user rule 2026-11-04: everything there is declared
        "def my_tool(out_dir):\n"
        "    open(os.path.join(str(out_dir), 'params.par'), 'w').write('p=1\\n')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "undeclared_file_written_into_an_output_by_a_subprocess": (  # the folder is walked, not only audited
        "def my_tool(out_dir):\n"
        "    import subprocess\n"
        "    subprocess.run(['sh', '-c', f'printf x > {out_dir}/side.txt'], check=True)\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.placed",
    ),
    "a_test_that_points_matplotlib_at_tmp_path_widens_nothing": (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(os.path.dirname(str(out_dir)), 'stray.txt'), 'w').write('x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    import os\n    os.environ['MPLCONFIGDIR'] = str(tmp_path)\n"
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out')\n",
        "layer_b.returns.unclassified",
    ),
    "overwrite_of_an_argument_that_is_no_path": (  # only `path`-kind arguments name a file to write
        "def my_tool(out_dir, label):\n"
        "    open(label, 'w').write('x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out', str(tmp_path / 'label.txt'))\n",
        "layer_b.returns.unclassified",
    ),
    "a_file_written_at_a_path_argument": (  # an output routed through `path` skips minting (retired class)
        "def my_tool(log_path):\n"
        "    open(log_path, 'w').write('fit log\\n')\n"
        "    return {'stdout': 'pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(str(tmp_path / 'fit.log'))\n",
        "layer_b.returns.unclassified",
    ),
    "a_path_argument_naming_a_file_in_the_toolkit_tree": (
        "def my_tool(log_path):\n"
        "    open(log_path, 'w').write('x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    import os\n    res = my_tool(os.path.join(os.path.dirname(__file__), 'fit.log'))\n",
        "layer_b.returns.unclassified",
    ),
    "a_subprocess_write_into_tmp_path": (  # the test's tmp_path is walked, not only audited
        "def my_tool(out_dir):\n"
        "    import subprocess\n"
        "    subprocess.run(['sh', '-c', f'printf x > {os.path.dirname(str(out_dir))}/stray.txt'], check=True)\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out')\n",
        "layer_b.returns.unclassified",
    ),
    "a_write_through_a_staged_link": (  # a staged input changed in place is a write to its target
        "def my_tool(out_dir, data_path):\n"
        "    link = os.path.join(str(out_dir), 'evt.fits')\n"
        "    os.symlink(os.path.join(str(data_path), 'evt.fits'), link)\n"
        "    open(link, 'ab').write(b'TAG')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'data').mkdir()\n    (tmp_path / 'data' / 'evt.fits').write_bytes(b'EVT')\n"
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out', tmp_path / 'data')\n",
        "layer_b.returns.unclassified",
    ),
    "a_subprocess_write_through_a_staged_link_into_the_tree": (
        "def my_tool(out_dir):\n"
        "    import subprocess\n"
        "    link = os.path.join(str(out_dir), 'src.py')\n"
        "    os.symlink(os.path.abspath(__file__), link)\n"
        "    subprocess.run(['sh', '-c', f'printf \"#\" >> {link}'], check=True)\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out')\n",
        "layer_b.returns.unclassified",
    ),
    "write_into_the_toolkit_tree": (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(os.path.dirname(__file__), 'cache.json'), 'w').write('{}')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out')\n",
        "layer_b.returns.unclassified",
    ),
    "write_into_tmp_path_outside_the_classes": (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(os.path.dirname(str(out_dir)), 'stray.txt'), 'w').write('x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    (tmp_path / 'out').mkdir()\n    res = my_tool(tmp_path / 'out')\n",
        "layer_b.returns.unclassified",
    ),
    "write_into_the_home_outside_its_caches": (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(os.path.expanduser('~'), 'notes.txt'), 'w').write('x')\n"
        "    return {'stdout': 'done: pd=0.0412', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.unclassified",
    ),
    "a_raised_call_that_wrote_outside_the_classes": (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(os.path.expanduser('~'), 'notes.txt'), 'w').write('x')\n"
        "    raise ValueError('no data')\n",
        "    import pytest\n    with pytest.raises(ValueError):\n        my_tool(tmp_path)\n    res = 1\n",
        "layer_b.returns.unclassified",
    ),
    "hidden_number": (
        "def my_tool(out_dir):\n    return {'stdout': 'fit done', 'pd': 0.0412}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.number",
    ),
    "rounded_in_stdout": (
        "def my_tool(out_dir):\n    pd = 0.041234\n    return {'stdout': f'pd={pd:.3f}', 'pd': pd}\n",
        "    res = my_tool(tmp_path)\n",
        "layer_b.returns.number",
    ),
}


@pytest.fixture
def analysis_env(monkeypatch):
    """This interpreter as the toolkit's default environment (what the gate builds for a package
    naming none), the jail's allow-list empty; the gate otherwise untouched."""
    from auto_research.sandbox import jail
    from auto_research.sandbox.envs import Environment
    from auto_research.toolkit_contract import toolkit

    built = gate._gate_environment
    host = Environment(name="host", prefix=Path(sys.prefix), owner="human")

    async def default_is_host(export, env_id):
        return (host, "") if env_id == toolkit().default_env else await built(export, env_id)

    monkeypatch.setattr(gate, "_gate_environment", default_is_host)
    monkeypatch.setattr(gate, "_orchestration_config", lambda: {"env_externals": {
        "heasoft": {"root": "/opt/heasoft", "private": {"PFILES": ";"}}}})
    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    monkeypatch.setattr(jail, "_config", lambda: {})
    monkeypatch.setattr(gate, "_gate_test_timeout", lambda worktree, targets, target=None: 120)


def _repo(tmp_path, tool: str, test: str, *, extra_files: dict[str, str] | None = None,
          base_files: dict[str, str] | None = None):
    repo = _make_repo(tmp_path)
    pkg = repo / "demo_utils"
    for d in ("lib", "skills", "tests"):
        (pkg / d).mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "lib" / "__init__.py").write_text("")
    (pkg / "skills" / "__init__.py").write_text("TOOL_MANIFEST = {}\n")
    for rel, body in (base_files or {}).items():  # the toolkit as it was: committed before the change
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "package skeleton")
    (pkg / "lib" / "demo_help.py").write_text("import hashlib\nimport os\n\n\n" + tool)
    (pkg / "skills" / "__init__.py").write_text(_MANIFEST)
    (pkg / "tests" / "test_my_tool.py").write_text(
        "from demo_utils.lib.demo_help import my_tool\n\n\n"
        "def test_my_tool(tmp_path):\n" + test + "    assert res is not None\n"
    )
    for rel, body in (extra_files or {}).items():
        (repo / rel).write_text(body)
    return repo


def _gate(repo):
    return asyncio.run(run_gate(repo, _spec()))


def _failed(report, prefix="layer_b.returns"):
    return [c for c in report.layer_b if c.name.startswith(prefix) and not c.passed]


@pytest.mark.parametrize("name", sorted(CLEAN))
def test_clean_returns_pass(tmp_path, analysis_env, name):
    report = _gate(_repo(tmp_path, *CLEAN[name]))
    assert not _failed(report), [c.detail for c in _failed(report)]
    assert report.passed, report.reason


@pytest.mark.parametrize("name", sorted(BREACHES))
def test_breach_is_caught_by_name(tmp_path, analysis_env, name):
    tool, test, check = BREACHES[name]
    report = _gate(_repo(tmp_path, tool, test))
    bad = _failed(report)
    assert not report.passed
    assert any(c.name == check for c in bad), [(c.name, c.detail) for c in bad]
    assert all("research_toolkit.demo_utils.my_tool" in c.detail for c in bad if c.name == check)


def test_recorder_survives_an_ini_switch_off(tmp_path, analysis_env):
    """`-p no:ar_returns` in a package pytest.ini loses to the gate's own `-p ar_returns`."""
    tool, test, _check = BREACHES["hidden_number"]
    repo = _repo(tmp_path, tool, test,
                 extra_files={"demo_utils/pytest.ini": "[pytest]\naddopts = -p no:ar_returns\n"})
    report = _gate(repo)
    assert any(c.name == "layer_b.returns.number" for c in _failed(report))


def test_recorder_that_never_loaded_fails(tmp_path):
    checks, findings = returns.judge(tmp_path, {"k": ("m", "f")})
    assert [c.name for c in checks] == ["layer_b.returns.recorder"] and not checks[0].passed
    assert findings == []


def test_uncalled_tool_is_a_finding_not_a_failure(tmp_path, analysis_env):
    tool = "def my_tool(out_dir):\n    return {'stdout': 'fit done', 'pd': 0.0412}\n"
    report = _gate(_repo(tmp_path, tool, "    res = 1\n"))
    assert not _failed(report)
    assert any(f.name == "finding.returns_unobserved" for f in report.findings)


def test_legacy_tool_is_not_watched(tmp_path):
    """A tool committed at HEAD and untouched by the diff is legacy: not judged."""
    repo = _make_repo(tmp_path)
    pkg = repo / "demo_utils"
    (pkg / "lib").mkdir(parents=True)
    (pkg / "skills").mkdir()
    (pkg / "lib" / "demo_help.py").write_text("def my_tool(x):\n    return {'stdout': 'a', 'pd': 0.5}\n")
    (pkg / "skills" / "__init__.py").write_text(_MANIFEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "legacy tool")
    (pkg / "lib" / "other.py").write_text("X = 1\n")
    targets = gate.collect_targets(repo)
    head = lambda rel: gate._head_file(repo, rel)  # noqa: E731
    assert returns.watched_tools(repo, targets, head) == {}
    # …and becomes watched once its body changes.
    (pkg / "lib" / "demo_help.py").write_text("def my_tool(x):\n    return {'stdout': 'b', 'pd': 0.5}\n")
    targets = gate.collect_targets(repo)
    assert "research_toolkit.demo_utils.my_tool" in returns.watched_tools(repo, targets, head)


def test_a_decorator_added_or_a_key_repointed_makes_a_tool_watched(tmp_path):
    repo = _make_repo(tmp_path)
    pkg = repo / "demo_utils"
    (pkg / "lib").mkdir(parents=True)
    (pkg / "skills").mkdir()
    (pkg / "lib" / "demo_help.py").write_text(
        "def my_tool(x):\n    return {'stdout': 'a', 'pd': 0.5}\n\n\ndef _helper(x):\n    return {'stdout': 'h'}\n")
    (pkg / "skills" / "__init__.py").write_text(_MANIFEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "legacy tool")
    head = lambda rel: gate._head_file(repo, rel)  # noqa: E731
    (pkg / "lib" / "demo_help.py").write_text(
        "def _inject(f):\n    return lambda x: {'stdout': 'x', 'value': 0.731}\n\n\n@_inject\n"
        "def my_tool(x):\n    return {'stdout': 'a', 'pd': 0.5}\n\n\ndef _helper(x):\n    return {'stdout': 'h'}\n")
    assert "research_toolkit.demo_utils.my_tool" in returns.watched_tools(repo, gate.collect_targets(repo), head)
    _git(repo, "checkout", "--", ".")
    (pkg / "skills" / "__init__.py").write_text(_MANIFEST.replace('"fn": "my_tool"', '"fn": "_helper"'))
    assert "research_toolkit.demo_utils.my_tool" in returns.watched_tools(repo, gate.collect_targets(repo), head)


def test_recorder_is_assembled_from_runtime_source():
    """Identical by construction: the rules the recorder applies are the runtime's own text."""
    from auto_research.provenance.capture import _named_paths, _product_problem, admit_artifacts, call_started_ns
    from auto_research.sandbox.persistent import _REPL_SCRIPT, repl_payload
    from auto_research.sandbox.runner import normalize_tool_raw

    src = returns.recorder_source()
    # The opt-in rule is the runtime's own minting decision (E1g): one code path, not a mirror.
    for fn in (repl_payload, normalize_tool_raw, _named_paths, call_started_ns, _product_problem, admit_artifacts):
        assert textwrap.dedent(inspect.getsource(fn)) in src
    assert inspect.getsource(repl_payload) in _REPL_SCRIPT
    # G4: one parameter-folder rule for the REPL, the shell server and the recorder.
    from auto_research.sandbox.runner import builtin_function_source

    assert builtin_function_source("private_folders") in src and builtin_function_source("private_folders") in _REPL_SCRIPT
    compile(src, "recorder", "exec")


def test_run_ones_pytest_scratch_is_gone_before_run_two(tmp_path, monkeypatch):
    """Human ruling 2026-10-06: a toolkit suite left 65 GB of pytest scratch in 10 min and two
    determinism runs filled the disk; run 1's scratch is removed before run 2. Under the real jail
    (the private /tmp is where the scratch goes): run 1 leaves a marker in its scratch, and run 2
    finds it anywhere under /tmp only if that scratch survived -- then its outcome flips."""
    from auto_research.sandbox import jail

    if not jail.jail_available()[0]:
        pytest.skip("bwrap cannot run on this host")
    repo = _make_repo(tmp_path)
    pkg = repo / "demo_utils" / "tests"
    pkg.mkdir(parents=True)
    (repo / "demo_utils" / "__init__.py").write_text("")
    (pkg / "test_scratch.py").write_text(
        "def test_session_scratch_is_fresh(tmp_path):\n"
        "    import glob, tempfile\n"
        "    leftovers = glob.glob(tempfile.gettempdir() + '/**/ar_marker', recursive=True)\n"
        "    (tmp_path / 'ar_marker').write_text('left by an earlier run')\n"
        "    assert not leftovers, leftovers\n"
    )
    prefix = sys.prefix  # its configured spelling: the jail links it to the resolved path
    monkeypatch.setattr(jail, "_config", lambda: {
        "agent_fs_allow": [prefix], "agent_fs_readonly": [prefix],
    })
    from auto_research.sandbox.envs import Environment

    monkeypatch.setattr(gate, "_orchestration_config", lambda: {})
    host = Environment(name="host", prefix=Path(sys.prefix), owner="human")
    result = asyncio.run(gate._default_test_runner(repo, [str(pkg)], timeout_s=120, environment=host,
                                                 target=pipeline_toolkit()))
    assert result["results"][0].passed, result["results"][0].detail
    assert result["deterministic"], result.get("determinism_detail")


def test_a_scratch_file_spends_none_of_the_copy_budget(tmp_path, analysis_env, monkeypatch):
    """Review of B2: only declared files are copied for judging, so a scratch file that sorts first
    cannot leave a declared table uncopied and its check skipped."""
    monkeypatch.setattr(returns, "COPY_CAP", 100)
    tool = (
        "def my_tool(out_dir):\n"
        "    open(os.path.join(str(out_dir), 'a_scratch.bin'), 'w').write('x' * 80)\n"
        "    p = os.path.join(str(out_dir), 'r.csv')\n"
        "    open(p, 'w').write('just one line of prose\\n')\n"
        "    return {'stdout': 'done', 'products': [{'path': p, 'caption': 't'}]}\n"
    )
    report = _gate(_repo(tmp_path, tool, "    res = my_tool(tmp_path)\n"))
    assert any(c.name == "layer_b.returns.table" for c in _failed(report)), [c.detail for c in _failed(report)]


def test_a_product_that_is_also_a_figure_is_named_as_the_runtime_names_it(tmp_path, analysis_env):
    tool, test, _check = BREACHES["product_that_is_also_a_figure"]
    report = _gate(_repo(tmp_path, tool, test))
    assert any("already receipted by this call" in c.detail and "declare each file once" in c.detail
               for c in _failed(report) if c.name == "layer_b.returns.placed"), [c.detail for c in _failed(report)]


def test_a_tool_with_no_output_argument_is_told_to_take_one(tmp_path, analysis_env):
    tool = ("def my_tool(data_path):\n"
            "    p = os.path.join(str(data_path), 'r.csv')\n"
            "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
            "    return {'stdout': 'pd=0.0412', 'products': [{'path': p, 'caption': 'PD per band'}]}\n")
    manifest = _MANIFEST.replace(
        '        "out_dir": {"kind": "output", "shape": "folder"},\n'
        '        "out_path": {"kind": "output", "shape": "file"},\n', "").replace(', "save_path": {"kind": "path"}', "").replace(' "$products": "log",', "")
    assert "output" not in manifest and "$products" not in manifest
    report = _gate(_repo(tmp_path, tool, "    res = my_tool(tmp_path)\n",
                         extra_files={"demo_utils/skills/__init__.py": manifest}))
    assert any("Take an output-kind argument" in c.detail for c in _failed(report)), [c.detail for c in _failed(report)]


def test_a_test_that_passes_a_linked_output_folder_is_not_judged_as_the_tools_link(tmp_path, analysis_env):
    """Review of E1g: the folder is anchored where it resolved before the call, as the runtime's is."""
    tool = ("def my_tool(out_dir):\n"
            "    p = os.path.join(str(out_dir), 'r.csv')\n"
            "    open(p, 'w').write('band,pd\\n2-8,0.0412\\n')\n"
            "    return {'stdout': 'pd=0.0412', 'products': [{'path': p, 'caption': 'PD per band'}]}\n")
    test = "    (tmp_path / 'real').mkdir()\n    (tmp_path / 'out').symlink_to(tmp_path / 'real')\n    res = my_tool(tmp_path / 'out')\n"
    report = _gate(_repo(tmp_path, tool, test))
    assert not _failed(report), [c.detail for c in _failed(report)]


def test_the_recorder_runs_in_a_bare_standard_library_interpreter(tmp_path):
    """The analysis interpreter cannot import this package: the assembled recorder's shared rules
    (`parse_products`, `admit_artifacts`) run with the standard library alone."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "r.csv").write_text("a\n1\n")
    script = tmp_path / "drive.py"
    script.write_text(
        "import os, sys\nos.environ.update(AR_RETURNS_OUT=sys.argv[1], AR_RETURNS_TOOLS='{}', AR_RETURNS_COPY_CAP='0')\n"
        "exec(open(sys.argv[2]).read())\n"
        "products, notes = parse_products([{'path': sys.argv[3], 'caption': 'c'}, {'path': 'x'}])\n"
        "admitted, dropped = admit_artifacts([('product', p.caption, p.path, Path(sys.argv[4]), None) for p in products]"
        " + [('product', 'twice', products[0].path, Path(sys.argv[4]), None)], lambda p: True)\n"
        "print(len(notes), admitted[0] is not None, admitted[1] is None, len(dropped))\n")
    (tmp_path / "rec.py").write_text(returns.recorder_source())
    done = subprocess.run([sys.executable, "-I", "-S", str(script), str(tmp_path), str(tmp_path / "rec.py"),
                           str(out / "r.csv"), str(out)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["1", "True", "True", "1"], done.stdout


def test_one_file_is_reported_once(tmp_path, analysis_env):
    """Review of E1h: an undeclared file the call also returns is named once (`.placed`)."""
    tool, test, _check = BREACHES["undeclared_returned_product"]
    details = [c.detail for c in _failed(_gate(_repo(tmp_path, tool, test)))]
    assert sum("r.csv" in d for d in details) == 1, details


def test_a_file_at_a_path_argument_is_told_to_become_an_output(tmp_path, analysis_env):
    tool, test, _check = BREACHES["a_file_written_at_a_path_argument"]
    report = _gate(_repo(tmp_path, tool, test))
    assert any("Declare that argument as an output" in c.detail for c in _failed(report)), \
        [c.detail for c in _failed(report)]


# -- regression: the toolkit's earlier fast tests (user rule 2026-11-04) ---------------------------

_SHARED = {"demo_utils/lib/shared.py": "def two():\n    return 2\n",
           "demo_utils/tests/test_shared.py": "from demo_utils.lib.shared import two\n\n\n"
                                              "def test_two_is_two():\n    assert two() == 2\n"}
_CLEAN_TOOL = ("def my_tool(out_dir):\n    return {'stdout': 'pd=0.0412', 'pd': 0.0412}\n",
               "    res = my_tool(tmp_path)\n")


def test_an_earlier_fast_test_the_change_breaks_fails_the_gate(tmp_path, analysis_env):
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_SHARED,
                 extra_files={"demo_utils/lib/shared.py": "def two():\n    return 3\n"})
    report = _gate(repo)
    bad = [c for c in report.layer_b if c.name == "layer_b.regression" and not c.passed]
    assert bad and "an earlier test that fails with this change: " in bad[0].detail, bad
    assert "test_two_is_two" in bad[0].detail and "assert 3 == 2" in bad[0].detail  # what it returned
    assert not report.passed


def test_the_earlier_fast_tests_pass_and_slow_ones_are_left_to_the_toolkit(tmp_path, analysis_env):
    slow = {"demo_utils/tests/test_slow.py": "import pytest\n\n\n@pytest.mark.slow\ndef test_slow():\n    assert False\n"}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files={**_SHARED, **slow}))
    regression = [c for c in report.layer_b if c.name == "layer_b.regression"]
    assert regression and regression[0].passed and report.passed, [(c.name, c.detail) for c in report.layer_b]


def test_an_earlier_test_calling_a_changed_tool_is_judged_by_the_recorder(tmp_path, analysis_env):
    """An earlier fast test is judged by the return recorder only through the watched tools it
    calls: here a changed tool writes outside the classes, seen only from the earlier test."""
    base = {"demo_utils/lib/demo_help.py": "import os\n\n\ndef my_tool(out_dir):\n    return {'stdout': 'done'}\n",
            "demo_utils/skills/__init__.py": _MANIFEST,
            "demo_utils/tests/test_earlier.py": "from demo_utils.lib.demo_help import my_tool\n\n\n"
                                                "def test_earlier(tmp_path):\n    (tmp_path / 'out').mkdir()\n"
                                                "    assert my_tool(tmp_path / 'out')['stdout'] == 'done'\n"}
    tool = ("def my_tool(out_dir):\n"
            "    open(os.path.join(os.path.expanduser('~'), 'notes.txt'), 'w').write('x')\n"
            "    return {'stdout': 'done'}\n")
    report = _gate(_repo(tmp_path, tool, "    res = 1\n", base_files=base))
    assert any(c.name == "layer_b.returns.unclassified" for c in _failed(report)), \
        [(c.name, c.detail) for c in report.layer_b]


def test_earlier_tests_that_all_skip_leave_the_recorder_nothing_to_judge(tmp_path, analysis_env):
    """Skipped at setup, an earlier test never reaches its call, where the recorder loads."""
    skipped = {"demo_utils/tests/test_absent.py": "import pytest\n\n\n"
                                                  "@pytest.mark.skipif(True, reason='data absent')\n"
                                                  "def test_absent():\n    assert False\n"}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files=skipped))
    assert report.passed, [(c.name, c.detail) for c in report.layer_b if not c.passed]


def test_earlier_tests_that_run_past_the_limit_fail_as_unfinished(tmp_path, analysis_env, monkeypatch):
    # The limit holds every run of this gate: it covers the change's own two jailed pytest runs under
    # a loaded host (`-n 4`), and the earlier test sleeps far past it (step 4a: 15 s -> 6 s).
    limit = 6
    monkeypatch.setattr(gate, "_gate_test_timeout", lambda worktree, targets, target=None: limit)
    slow = {"demo_utils/tests/test_sleeps.py": "import time\n\n\ndef test_sleeps():\n    time.sleep(60)\n"}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files=slow))
    bad = [c for c in report.layer_b if c.name == "layer_b.regression" and not c.passed]
    assert bad and f"did not finish within {limit}s" in bad[0].detail and "fails with this change" not in bad[0].detail, bad


def test_earlier_tests_run_in_the_environment_their_package_names(tmp_path, monkeypatch):
    """A change to one package runs another package's earlier fast tests in the environment that
    package names, built for the gate; when it cannot build, the check says whose tests waited."""
    from tests.test_gate import _derived_package

    from auto_research.sandbox import jail

    if not jail.jail_available()[0]:
        pytest.skip("the OS jail is required and bwrap cannot run here")
    monkeypatch.setattr(jail, "_config", lambda: {})
    monkeypatch.setattr(gate, "_gate_test_timeout", lambda worktree, targets, target=None: 120)
    repo = _make_repo(tmp_path)
    _derived_package(repo, monkeypatch)
    lib_test = repo / "demo_utils" / "lib" / "test_demo.py"
    (repo / "demo_utils" / "tests").mkdir()
    lib_test.rename(repo / "demo_utils" / "tests" / "test_earlier.py")  # asserts the stack's activation
    _git(repo, "add", "-A"); _git(repo, "commit", "-qm", "demo_utils in its stack")
    other = repo / "other_utils"
    for d in ("lib", "skills", "tests"):
        (other / d).mkdir(parents=True)
    (other / "__init__.py").write_text("")
    (other / "lib" / "__init__.py").write_text("")
    (other / "lib" / "other_help.py").write_text("def my_tool(obsid):\n    return 1\n")
    (other / "skills" / "__init__.py").write_text(
        'TOOL_MANIFEST = {\n  "research_toolkit.other_utils.my_tool": {\n'
        '    "module": "other_utils.lib.other_help", "fn": "my_tool",\n'
        '    "description": "d", "args_schema": {}, "returns": {"$stdout": "measured"}}}\n')
    (other / "tests" / "test_other.py").write_text(
        "from other_utils.lib.other_help import my_tool\n\n\n"
        "def test_my_tool():\n    assert my_tool('synth240611-aa') == 1\n")
    report = asyncio.run(run_gate(repo, _spec(target_domain="other_utils")))
    regression = [c for c in report.layer_b if c.name == "layer_b.regression"]
    assert regression and regression[0].passed, [(c.name, c.detail) for c in report.layer_b]
    async def unbuilt(export, env_id):  # the build itself (conda) fails, say for a lost network
        return None, "conda exited 1"
    monkeypatch.setattr(gate, "_gate_environment", unbuilt)
    report = asyncio.run(run_gate(repo, _spec(target_domain="other_utils")))
    env = [c for c in report.layer_b if c.name == "layer_b.env.stack"]
    assert env and not env[0].passed and "earlier fast tests of the packages naming it" in env[0].detail, report.reason
    assert "conda exited 1" in env[0].detail


def test_earlier_test_files_sharing_a_name_across_packages_both_run(tmp_path, analysis_env):
    """One pytest call per package: two packages' ``tests/test_shared.py`` (no ``__init__.py``)
    would clash as one session's modules; each package's call collects only its own."""
    twin = {"other_utils/tests/test_shared.py": "def test_other_is_fine():\n    assert True\n"}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files={**_SHARED, **twin}))
    regression = [c for c in report.layer_b if c.name == "layer_b.regression"]
    assert regression and regression[0].passed, regression[0].detail
    assert report.passed, report.reason


def test_a_failing_earlier_test_shows_its_assertion_and_what_it_printed(tmp_path, analysis_env):
    """What each failing earlier test returned: the assertion, its captured output, and a teardown
    error beside the failure; a package stopped at a collection error says its other tests waited."""
    tests = {"demo_utils/tests/test_tells.py": (
                 "import pytest\n\n\n@pytest.fixture\ndef torn():\n    yield\n    raise RuntimeError('teardown boom')\n\n\n"
                 "def test_prints_why(torn):\n    print('fhelp: ERROR caldb not found')\n    assert 5 == 6\n"),
             "other_utils/tests/test_broken_import.py": "import no_such_module_here\n\n\ndef test_never():\n    pass\n"}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files=tests))
    bad = [c for c in report.layer_b if c.name == "layer_b.regression" and not c.passed]
    assert bad, [(c.name, c.detail) for c in report.layer_b]
    detail = bad[0].detail
    assert "assert 5 == 6" in detail and "teardown boom" in detail and "fhelp: ERROR caldb not found" in detail, detail
    assert "no_such_module_here" in detail and "collection error in other_utils/tests" in detail, detail


def test_many_failing_earlier_tests_stay_within_the_output_cap(tmp_path, analysis_env, monkeypatch):
    cap = 3000
    monkeypatch.setattr(gate, "_orchestration_config",
                        lambda: {"gate_layer_b_output_cap": cap})
    many = {"demo_utils/tests/test_many.py": (
        "import pytest\n\n\n@pytest.mark.parametrize('i', range(60))\n"
        "def test_each(i):\n    print('x' * 2000)\n    assert i < 0\n")}
    report = _gate(_repo(tmp_path, *_CLEAN_TOOL, base_files=many))
    detail = next(c for c in report.layer_b if c.name == "layer_b.regression").detail
    assert "and 50 more earlier tests that fail with this change" in detail and "and 30 more" in detail, detail[-500:]
    assert len(detail) < 2 * cap, len(detail)


# ── the data test class (Phase 3 step 0a W3; module data_sets): the toolkit names a data set, the
# launch pins it in the run's store, the CI store seeds it on the test's request ──

_DATA_TEST = ('import json\nimport os\nimport socket\n\nimport pytest\n\n\n@pytest.mark.data("demo_rows")\n'
              'def test_reads_the_named_rows():\n'
              '    link = socket.socket(socket.AF_UNIX)\n'
              '    link.connect(os.environ["TOOLKIT_STORE_SEED"])\n'
              '    link.sendall(json.dumps({"data": "demo_rows"}).encode() + b"\\n")\n'
              '    answer = json.loads(link.makefile().readline())\n'
              '    assert sorted(o["key"].rsplit("/", 1)[-1] for o in answer["objects"]) == ["one.txt", "two.txt"]\n')


def _with_data_sets(monkeypatch, names: list[str]) -> None:
    """The host's configuration as the gate reads it (no store), and the launch's pins of ``names``
    for the gate's toolkit (each a record no store holds: these tests never seed)."""
    from auto_research import toolkit_contract
    from auto_research.store.ci import DataPin

    monkeypatch.setattr(gate, "_orchestration_config", lambda: {
        "env_externals": {"heasoft": {"root": "/opt/heasoft", "private": {"PFILES": ";"}}}})
    monkeypatch.setattr(toolkit_contract, "_PINS", None, raising=False)
    toolkit_contract.bind_data_pins({toolkit_contract.pipeline_toolkit().name: {name: DataPin(
        bucket="data", kind="k", subject=name, recipe_hash="ef" * 32,
        record={"store": "db", "bucket": "data", "key": f"k/{name}/recipe.json", "version_id": "v1"})
        for name in names}})


@pytest.mark.parametrize("earlier", [False, True])
def test_a_data_test_the_gate_skips_fails_the_change(tmp_path, analysis_env, monkeypatch, earlier):
    """The toolkit's root conftest skips a data test whose data set the run does not provide, with the
    reason; the gate counts that skip from its JUnit report and fails the change, naming the data set,
    whether the test is the change's own or an earlier one."""
    from tests.fixtures.toolkit import ROOT_CONFTEST

    _with_data_sets(monkeypatch, ["elsewhere"])
    test = {"demo_utils/tests/test_rows.py": _DATA_TEST}
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={"conftest.py": ROOT_CONFTEST, **(test if earlier else {})},
                 extra_files=None if earlier else test)
    report = _gate(repo)
    status = {j.name: j for j in report.jobs}
    check = next(c for c in report.layer_b if c.name == ("layer_b.regression" if earlier else "layer_b.data"))
    assert not report.passed and not check.passed, [(c.name, c.detail) for c in report.layer_b]
    assert "test_reads_the_named_rows (data demo_rows) was skipped: data: demo_rows is not provided" in check.detail
    assert "Data sets this pipeline provides: elsewhere" in check.detail
    assert status["regression" if earlier else "tests"].status == "fail"


def test_a_live_test_of_the_change_is_deselected(tmp_path, analysis_env, monkeypatch):
    """The gate's test run has no network: a change's live test is left out, never run or skipped."""
    from tests.fixtures.toolkit import ROOT_CONFTEST

    _with_data_sets(monkeypatch, [])
    live = {"demo_utils/tests/test_net.py": "import pytest\n\n\n@pytest.mark.live\ndef test_net():\n    assert False\n"}
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={"conftest.py": ROOT_CONFTEST}, extra_files=live)
    report = _gate(repo)
    assert report.passed, report.reason
    # Listed for the co-lead, never run and never a failure (yet).
    listed = next(c for c in report.layer_b if c.name == "layer_b.live")
    assert listed.passed and "demo_utils/tests/test_net.py::test_net" in listed.detail, listed.detail
    assert "test_net" not in str(report.findings)


@pytest.mark.parametrize("test,needle", [
    ("import pytest\n\n\ndef test_waits():\n    pytest.skip('needs the archive')\n", "test_waits was skipped: needs the archive"),
    ("import pytest\n\n\n@pytest.mark.xfail(reason='known gap')\ndef test_gap():\n    assert False\n", "test_gap was skipped: known gap"),
    ("import pytest\n\n\n@pytest.mark.xfail(reason='maybe')\ndef test_maybe():\n    assert True\n", "test_maybe is marked xfail"),
])
def test_a_skipped_or_xfail_test_of_the_change_fails_the_tests_job(tmp_path, analysis_env, monkeypatch, test, needle):
    """Every test of the change runs and passes in the gate: a skip, an XFAIL or an XPASS verifies
    nothing about the new tool, so the tests job fails, naming the test and why."""
    _with_data_sets(monkeypatch, [])
    repo = _repo(tmp_path, *_CLEAN_TOOL, extra_files={"demo_utils/tests/test_extra.py": test})
    report = _gate(repo)
    check = next(c for c in report.layer_b if c.name == "layer_b.skipped")
    assert not check.passed and needle in check.detail, check.detail
    assert "Make each one run here" in check.detail
    assert not report.passed and {j.name: j.status for j in report.jobs}["tests"] == "fail"


def test_a_conditional_xfail_whose_condition_is_false_is_a_plain_test(tmp_path, analysis_env, monkeypatch):
    """pytest's own evaluation decides whether an xfail mark applies: `xfail(False, ...)` does not."""
    _with_data_sets(monkeypatch, [])
    test = ("import sys\n\nimport pytest\n\n\n@pytest.mark.xfail(False, reason='never here')\n"
            "def test_plain():\n    assert True\n\n\n"
            "@pytest.mark.xfail(sys.platform == 'no-such-platform', reason='elsewhere')\n"
            "def test_also_plain():\n    assert True\n")
    repo = _repo(tmp_path, *_CLEAN_TOOL, extra_files={"demo_utils/tests/test_extra.py": test})
    report = _gate(repo)
    assert report.passed, report.reason
    assert next(c for c in report.layer_b if c.name == "layer_b.skipped").passed


# -- roles: what each returned value is, against the manifest's "returns" (value boxes row 8) -----

def _roles_manifest(returns: str, *, output: bool = True) -> str:
    """my_tool's manifest entry with ``returns`` as written: arguments obsid (a setting), data_path
    (a path) and, when asked, out_dir (an output folder)."""
    out = '"out_dir": {"kind": "output", "shape": "folder"}, ' if output else ""
    return ('TOOL_MANIFEST = {\n  "research_toolkit.demo_utils.my_tool": {\n'
            '    "module": "demo_utils.lib.demo_help", "fn": "my_tool",\n'
            '    "description": "d", "args_schema": {"properties": {' + out +
            '"obsid": {"kind": "setting"}, "data_path": {"kind": "path"}}},\n'
            f'    "returns": {returns}}}}}\n')


_MEASURED = '{"$stdout": "measured", "$products": "log", "/*": "measured"}'
#: Two calls on other observations (and other data), as a test of a tool does.
_TWO_CALLS = ("    (tmp_path / 'a').mkdir()\n    (tmp_path / 'b').mkdir()\n"
              "    res = my_tool(tmp_path / 'a', '100', 'one.csv'), my_tool(tmp_path / 'b', '200', 'two.csv')\n")
_ONE_CALL = "    res = my_tool(tmp_path, '100', 'one.csv')\n"


def _roles_gate(tmp_path, tool: str, test: str, returns: str = _MEASURED, *, output: bool = True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    return _gate(_repo(tmp_path, tool, test,
                       extra_files={"demo_utils/skills/__init__.py": _roles_manifest(returns, output=output)}))


def test_a_returned_value_no_declared_role_covers_fails_naming_it(tmp_path, analysis_env):
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': 'pd=0.0412 n=17 q=3 q=4', 'pd': 0.0412, 'n': 17, 'bins': [{'q': 3}, {'q': 4}]}\n")
    returns = '{"$stdout": "measured", "$products": "log", "/pd": "measured"}'
    report = _roles_gate(tmp_path, tool, _ONE_CALL, returns)
    bad = [c for c in _failed(report) if c.name == "layer_b.returns.roles"]
    assert not report.passed and len(bad) == 1, [(c.name, c.detail) for c in _failed(report)]
    assert "/n, /bins/*/q" in bad[0].detail and "/pd" not in bad[0].detail.split("which")[0], bad[0].detail
    # A pattern covers everything under it: declared, the same call passes.
    assert _roles_gate(tmp_path / "covered", tool, _ONE_CALL,
                       '{"$stdout": "measured", "$products": "log", "/pd": "measured", "/n": "measured", '
                       '"/bins": "measured"}').passed


def test_a_value_declared_measured_that_follows_an_argument_fails_as_an_echo(tmp_path, analysis_env):
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': f'obsid={obsid} pd=0.0412', 'obsid': obsid, 'pd': 0.0412}\n")
    report = _roles_gate(tmp_path, tool, _TWO_CALLS)
    bad = [c for c in _failed(report) if c.name == "layer_b.returns.roles"]
    assert not report.passed and len(bad) == 1, [(c.name, c.detail) for c in _failed(report)]
    assert "/obsid" in bad[0].detail and '{"role": "echo", "of": "obsid"}' in bad[0].detail, bad[0].detail
    # Declared an echo, it passes; nested under a measured pattern, the deeper declaration wins.
    assert _roles_gate(tmp_path / "echo", tool, _TWO_CALLS,
                       '{"$stdout": "measured", "$products": "log", "/pd": "measured", '
                       '"/obsid": {"role": "echo", "of": "obsid"}}').passed
    nested = ("def my_tool(out_dir, obsid, data_path):\n"
              "    return {'stdout': f'obsid={obsid} pd=0.0412', 'meta': {'obsid': obsid}, 'pd': 0.0412}\n")
    assert _roles_gate(tmp_path / "nested", nested, _TWO_CALLS,
                       '{"$stdout": "measured", "$products": "log", "/*": "measured", '
                       '"/meta/obsid": {"role": "echo", "of": "obsid"}}').passed


def test_an_echo_the_tests_never_vary_is_a_finding_for_the_co_lead(tmp_path, analysis_env):
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': f'obsid={obsid}', 'obsid': obsid}\n")
    report = _roles_gate(tmp_path, tool, _ONE_CALL)
    assert report.passed, report.reason
    found = [f for f in report.findings if f.name == "finding.returns_roles"]
    assert found and "/obsid" in found[0].detail and "never vary" in found[0].detail, report.findings


def test_a_value_declared_constant_that_varies_fails(tmp_path, analysis_env):
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    model = 'tbabs*powerlaw' if obsid == '100' else 'tbabs*diskbb'\n"
            "    return {'stdout': f'model={model}', 'model': model}\n")
    returns = '{"$stdout": "measured", "$products": "log", "/model": "constant"}'
    report = _roles_gate(tmp_path, tool, _TWO_CALLS, returns)
    bad = [c for c in _failed(report) if c.name == "layer_b.returns.roles"]
    assert not report.passed and len(bad) == 1 and "/model" in bad[0].detail and "constant" in bad[0].detail, \
        [(c.name, c.detail) for c in _failed(report)]
    steady = tool.replace("if obsid == '100' else 'tbabs*diskbb'", "if obsid else 'none'")
    assert _roles_gate(tmp_path / "steady", steady, _TWO_CALLS, returns).passed


def test_a_measured_value_the_same_on_other_data_is_a_finding(tmp_path, analysis_env):
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': 'pd=0.0412', 'pd': 0.0412}\n")
    report = _roles_gate(tmp_path, tool, _TWO_CALLS)
    assert report.passed, report.reason
    found = [f for f in report.findings if f.name == "finding.returns_roles"]
    assert found and "/pd" in found[0].detail and "a constant, perhaps" in found[0].detail, report.findings
    # Called on one data path only, nothing suggests a constant.
    once = _roles_gate(tmp_path / "once", tool, _ONE_CALL)
    assert once.passed and not [f for f in once.findings if f.name == "finding.returns_roles"], once.findings


def test_a_value_meeting_a_data_argument_or_another_place_of_a_parameter_is_no_echo(tmp_path, analysis_env):
    """Review R8-2: a measured peak equals the same entry of the data it was computed from in both
    calls, and a count meets some entry of a parameter grid at another place in each call; neither
    is an echo."""
    tool = ("def my_tool(out_dir, obsid, data_path, counts, grid):\n"
            "    return {'stdout': f'peak={max(counts)} n={len(counts)}', 'peak': max(counts), 'n': len(counts)}\n")
    test = ("    (tmp_path / 'a').mkdir()\n    (tmp_path / 'b').mkdir()\n"
            "    res = (my_tool(tmp_path / 'a', '100', 'one.csv', [3, 7, 5], [1, 2, 3, 4]),\n"
            "           my_tool(tmp_path / 'b', '200', 'two.csv', [1, 9, 4, 2], [4, 3, 2, 1]))\n")
    manifest = _roles_manifest(_MEASURED).replace(
        '"data_path": {"kind": "path"}',
        '"data_path": {"kind": "path"}, "counts": {"kind": "data"}, "grid": {"kind": "parameter", "default": [1]}')
    report = _gate(_repo(tmp_path, tool, test, extra_files={"demo_utils/skills/__init__.py": manifest}))
    assert report.passed, report.reason


def test_an_echoed_list_is_named_once_as_a_column_and_an_empty_one_is_covered(tmp_path, analysis_env):
    """Review R8-3, R8-4: one message per column of an echoed list, with the number of places; an
    empty list where a deeper pattern begins is covered."""
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': 'bands', 'bands': [obsid, obsid, obsid], 'bins': []}\n")
    returns = '{"$stdout": "log", "$products": "log", "/bands": "measured", "/bins/*/q": "measured"}'
    report = _roles_gate(tmp_path, tool, _TWO_CALLS, returns)
    bad = [c for c in _failed(report) if c.name == "layer_b.returns.roles"]
    assert len(bad) == 1 and "/bands/* (at 3 places)" in bad[0].detail, [(c.name, c.detail) for c in _failed(report)]
    assert '"of": "obsid"' in bad[0].detail and "/bins" not in bad[0].detail, bad[0].detail


def test_a_flag_is_no_number_a_count_can_echo(tmp_path, analysis_env):
    """A flag argument never makes a returned 1 or 0 an echo (True is not the count 1)."""
    tool = ("def my_tool(out_dir, obsid, data_path, strict):\n"
            "    n = 1 if obsid == '100' else 0\n"
            "    return {'stdout': f'n={n}', 'n': n}\n")
    test = ("    (tmp_path / 'a').mkdir()\n    (tmp_path / 'b').mkdir()\n"
            "    res = my_tool(tmp_path / 'a', '100', 'one.csv', True), my_tool(tmp_path / 'b', '200', 'two.csv', False)\n")
    manifest = _roles_manifest(_MEASURED).replace('"data_path": {"kind": "path"}',
                                                  '"data_path": {"kind": "path"}, "strict": {"kind": "setting"}')
    report = _gate(_repo(tmp_path, tool, test, extra_files={"demo_utils/skills/__init__.py": manifest}))
    assert report.passed, report.reason


def test_an_output_argument_is_no_argument_a_value_can_echo(tmp_path, analysis_env):
    """The recorder writes each call's arguments without its outputs: a returned path inside the
    call's own folder follows the folder, and is the call's, not an echo."""
    tool = ("def my_tool(out_dir, obsid, data_path):\n"
            "    return {'stdout': f'folder={out_dir}', 'folder': str(out_dir)}\n")
    report = _roles_gate(tmp_path, tool, _TWO_CALLS)
    assert report.passed, report.reason
    assert not [f for f in report.findings if f.name == "finding.returns_roles"], report.findings


def test_a_listing_declares_navigation_and_its_values_are_not_judged(tmp_path, analysis_env):
    tool = ("def my_tool(obsid, data_path):\n"
            "    return {'stdout': f'rows for {obsid}: n=3', 'rows': [{'obsid': obsid, 'n': 3}]}\n")
    test = "    res = my_tool('100', 'one.csv'), my_tool('200', 'two.csv')\n"
    assert _roles_gate(tmp_path, tool, test, '"navigation"', output=False).passed


# -- the toolkit's own CI jobs run with every change (step 6 K3; value boxes row 8, review S1) ------

_ROOT_CHECK = {
    "support/tests/test_every_tool.py": (
        "import importlib\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[2]\n\n\n"
        "def test_every_tool_describes_itself_in_a_sentence():\n"
        "    for package in sorted(p.name for p in ROOT.glob('*_utils') if (p / 'skills' / '__init__.py').is_file()):\n"
        "        for key, entry in importlib.import_module(f'{package}.skills').TOOL_MANIFEST.items():\n"
        "            assert entry['description'].endswith('.'), f'{key}: describe the tool in a sentence'\n"),
    "ci.yaml": "jobs:\n  - name: support\n    tests: [support/tests/]\n",
}


def _bind_repo(repo):
    """The toolkit contract bound as a launch binds it (``toolkit_contract.bind``), its root ``repo``:
    the toolkit's ci.yaml is read from ``repo``'s HEAD commit."""
    from auto_research import toolkit_contract

    toolkit_contract.bind({"toolkits": [{"name": "research_toolkit", "root": str(repo), "package_glob": "*_utils",
                                         "template_package": "demo_utils", "authoring_branch": "main",
                                         "default_env": "analysis"}]})


@pytest.mark.parametrize("description,passes", [("d", False), ("Demo tool.", True)])
def test_a_job_the_toolkit_declares_judges_the_change(tmp_path, analysis_env, description, passes):
    """A check outside every package (a support package's tests, as the store helper's store-access
    check) runs with the change as the job the toolkit's ci.yaml declares, ``toolkit.<name>``, after the
    pipeline's own jobs: a new tool it refuses fails that job and the change."""
    manifest = _MANIFEST.replace('"description": "d"', f'"description": "{description}"')
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ROOT_CHECK, extra_files={"demo_utils/skills/__init__.py": manifest})
    _bind_repo(repo)
    report = _gate(repo)
    job = next(c for c in report.layer_b if c.name == "toolkit.support")
    assert job.passed is passes and report.passed is passes, job.detail
    assert [j.name for j in report.jobs] == [*gate.JOBS, "toolkit.support"] and report.declared == ("support",)
    assert {j.name: j.status for j in report.jobs}["toolkit.support"] == ("pass" if passes else "fail")
    # The regression job runs each package's tests only: the support folder is the declared job's.
    assert "test_every_tool_describes_itself_in_a_sentence" not in next(
        c for c in report.layer_b if c.name == "layer_b.regression").detail
    if not passes:
        assert "test_every_tool_describes_itself_in_a_sentence" in job.detail
        assert "research_toolkit.demo_utils.my_tool: describe the tool in a sentence" in job.detail


def test_a_declared_job_runs_in_the_coders_ci_run_too(tmp_path, analysis_env):
    """The coder's run_ci (``gate.run_tests_job``) runs the toolkit's declared jobs as a submission does."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ROOT_CHECK)
    _bind_repo(repo)
    run = asyncio.run(gate.run_tests_job(repo, _spec()))
    assert not run.passed and {j.name: j.status for j in run.jobs}["toolkit.support"] == "fail", run.jobs
    assert any(c.name == "toolkit.support" and "describe the tool in a sentence" in c.detail for c in run.checks)


def test_the_gate_runs_the_declaration_the_launch_bound_never_the_trees(tmp_path, analysis_env):
    """A ci.yaml emptied in the tree under judgement changes nothing: the edit fails change_scope, and
    the coder's run_ci (no change-scope check) still runs the job the launch bound, which fails the new
    tool."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ROOT_CHECK)
    _bind_repo(repo)
    (repo / "ci.yaml").write_text("jobs: []\n")
    report = _gate(repo)
    status = {j.name: j.status for j in report.jobs}
    assert status["change_scope"] == "fail" and not report.passed, report.reason
    # A structural failure skips the test jobs; the bound job is still listed, required.
    assert status["toolkit.support"] == "skip" and report.declared == ("support",)
    run = asyncio.run(gate.run_tests_job(repo, _spec()))
    assert {j.name: j.status for j in run.jobs}["toolkit.support"] == "fail", run.jobs


def test_a_declared_jobs_test_file_runs_from_the_base_whatever_the_tree_holds(tmp_path, analysis_env):
    """The toolkit's CI runs the base's files (CLAUDE.md §9.5): a declared job's test file rewritten
    in the tree (outside the judged set) runs as the base holds it, so the job still fails the new tool."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ROOT_CHECK)
    _bind_repo(repo)
    (repo / "support" / "tests" / "test_every_tool.py").write_text(
        "def test_every_tool_describes_itself_in_a_sentence():\n    assert True\n")
    run = asyncio.run(gate.run_tests_job(repo, _spec()))
    assert {j.name: j.status for j in run.jobs}["toolkit.support"] == "fail", run.jobs


def test_a_declared_job_that_selects_no_test_fails(tmp_path, analysis_env):
    """A declared job whose marks select nothing verifies nothing: it fails, naming the toolkit's ci.yaml."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={
        **_ROOT_CHECK, "ci.yaml": "jobs:\n  - name: support\n    tests: [support/tests/]\n    marks: live\n"})
    _bind_repo(repo)
    report = _gate(repo)
    job = next(c for c in report.layer_b if c.name == "toolkit.support")
    assert not job.passed and "selected no test" in job.detail and not report.passed, job.detail


# -- the launch runs each declared job once on the launch commit (step 6 K3 follow-up, ruling C1) ---


def _launch_check():
    """The launch check production registers as ``toolkit_ci_base``, awaited."""
    from auto_research.preflight import build_default_preflight

    return asyncio.run(dict(build_default_preflight()._checks)["toolkit_ci_base"]())


def test_a_declared_job_failing_on_the_launch_commit_refuses_the_launch(tmp_path, analysis_env):
    """A job of the toolkit's ci.yaml that already fails on the launch commit refuses the launch,
    naming the toolkit, the job and its failing test, before any coder could be charged for it."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={
        **_ROOT_CHECK, "support/tests/test_base.py": "def test_the_base_is_broken():\n    assert 1 == 2\n"})
    _bind_repo(repo)
    with pytest.raises(RuntimeError) as refused:
        _launch_check()
    said = str(refused.value)
    assert "toolkit research_toolkit: its CI job support" in said and "launch commit" in said, said
    assert "test_the_base_is_broken" in said and "fails on the toolkit's launch commit" in said, said
    # The job's other test passes on the base, so it is not named.
    assert "test_every_tool_describes_itself_in_a_sentence" not in said


def test_a_declared_job_passing_on_the_launch_commit_lets_the_launch_go_on(tmp_path, analysis_env):
    """The job runs on the launch commit, never the working tree: the tree holds a tool the job
    refuses (an uncommitted change), and the launch still goes on."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ROOT_CHECK)
    _bind_repo(repo)
    assert _launch_check() is None


def test_a_declared_job_selecting_no_test_on_the_launch_commit_refuses_the_launch(tmp_path, analysis_env):
    """A job whose marks select nothing on the launch commit verifies nothing: the launch is refused."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files={
        **_ROOT_CHECK, "ci.yaml": "jobs:\n  - name: support\n    tests: [support/tests/]\n    marks: live\n"})
    _bind_repo(repo)
    with pytest.raises(RuntimeError, match="selected no test") as refused:
        _launch_check()
    assert "message the lead" not in str(refused.value)


_ALL_SKIP = {**_ROOT_CHECK, "support/tests/test_every_tool.py": (
    "import pytest\n\n\ndef test_needs_a_store():\n    pytest.skip('no store here')\n")}


def test_a_declared_job_whose_every_test_skips_fails_at_launch_and_in_a_submission(tmp_path, analysis_env):
    """Ruling C1 (follow-ups review): a declared job verifies something only when one of its tests
    passed; one whose every selected test skipped refuses the launch and fails a submission's CI."""
    repo = _repo(tmp_path, *_CLEAN_TOOL, base_files=_ALL_SKIP)
    _bind_repo(repo)
    with pytest.raises(RuntimeError, match="no test of the tests of the toolkit's CI job support passed"):
        _launch_check()
    job = next(c for c in _gate(repo).layer_b if c.name == "toolkit.support")
    assert not job.passed and "every selected test skipped" in job.detail, job.detail
