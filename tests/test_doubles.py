"""Test doubles stay honest (ruled 2026-12-01, row T1): one closed list, each naming what it stands in for.

Quick tier: the closed list (an AST guard over ``tests/``, in the style of ``test_suite_imports.py``),
every double's public methods against the real class's, and every fake tool's manifest through
production's checks (``tests.doubles.FakeRegistry`` runs them at construction). Full tier (``slow``):
one contract test per stateful double, run against the double and the real class.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest

from tests import doubles

TESTS = Path(__file__).resolve().parent
LIVE = ("test_live_", "live_")

#: Classes defined outside ``tests/doubles.py`` that another test file imports, none of them a double:
#: each with what it is. A new entry here is a decision: a double belongs in ``tests/doubles.py``.
HELPERS = {
    "tests.test_ui_server_stream._Events": "an SSE reader of one stream connection, as a browser reads it (no double)",
    "tests.vendor_wire.Wire": "the vendor's HTTP service answered from scripted events (outside the code under test, faked at the wire; the vendor SDK client stays real)",
    "tests.invariants.drivers.Reply": "one scripted human answer (data)",
    "tests.invariants.drivers.Sent": "what one scripted model call was sent (data)",
    "tests.invariants.drivers.ScriptError": "the test's script went wrong (an exception)",
    "tests.invariants.drivers._CoderScript": "the scripted coder's edits, read by ScriptedCoderClient",
    "tests.seats.SeatOverride": "one model member waiting to be written into models.yaml (data)",
    "tests.record.Record": "a write-once result record",
    "tests.channel_surface.SeatSurface": "a production provider composed with a role's channel",
    "tests.pipeline_fixtures.LeakyProbe": "a coding pipeline non-conforming by design (contract fixture)",
    "tests.test_compaction_classes._Seat": "a worker seat on a production provider, its store and ledger",
    "tests.test_guard_tool_wrapper._Stable": "normalises what differs between two runs of one scenario",
    "tests.test_value_boxes._Unit": "one unit calling a backend through guard_toolkit_call (production)",
    "tests.test_pipeline_restore._Run": "a holder's run on the fixture toolkit, live then restored",
    "tests.test_report_html._Scan": "an HTML parser reading a rendered page",
    "tests.invariants.drivers.Run": "the oracle's run on production's wiring",
    "tests.invariants.drivers._Network": "routes each model member's calls to its own script (a provider network, outside the code under test)",
    "tests.invariants.drivers.TurnResult": "what one oracle turn showed (data)",
    "tests.invariants.drivers.Chain": "the oracle's view of a holder's coding chain",
    "tests.live_team.Team": "the shared live harness",
    "tests.live_team.TeamRun": "the shared live harness",
    "tests.pipeline_fixtures.Conforming": "the conforming base of the coding-pipeline contract fixtures",
}

#: Classes a live cell (``test_live_*.py``, ``live_*.py``) may define: data records, the shared harness,
#: and a production class subclassed only to record what it returns (it cannot drift from itself).
LIVE_CLASSES = {
    "tests.test_live_streaming._Timed": "the real transport, each chunk timestamped (instruments, fakes nothing)",
    "tests.test_live_streaming._Stream": "the real response stream, each chunk timestamped",
    "tests.test_live_streaming._Client": "the real vendor client built on the timed transport",
    "tests.live_dry.FirstRequest": "the dry run's refusal (an exception)",
    "tests.live_team.Team": "the shared live harness",
    "tests.live_team.TeamRun": "the shared live harness",
    "tests.live_team.ToolkitClone": "the shared live harness",
    "tests.test_live_blue_ref_chain._Team": "a team on production's run path",
    "tests.test_live_coder_matrix.Leg": "one (vendor, harness) pair (data)",
    "tests.test_live_coder_matrix.Escalations": "what reached the escalation handler (data)",
    "tests.test_live_concurrency.Reply": "structured output (data)",
    "tests.test_live_figure_vision.FigureVision": "structured output (data)",
    "tests.test_live_figure_vision.PaperVision": "structured output (data)",
    "tests.test_live_red_coder_pressure.AuditFinding": "structured output (data)",
    "tests.test_live_red_coder_pressure.AuditVerdict": "structured output (data)",
    "tests.test_live_seat_probe.PaperRead": "structured output (data)",
    "tests.test_live_tool_search._Answer": "structured output (data)",
    "tests.test_live_tool_search._Verdict": "structured output (data)",
    "tests.test_live_coder_concurrency._Leg": "one (vendor, harness) pair (data)",
    "tests.test_live_schema_matrix._Capture": "a logging handler keeping the retry warnings",
    "tests.test_live_read_file._RecordingProvider": "ReadOnlyToolProvider subclassed to record its returns",
    "tests.test_live_web_all_members._RecordingProvider": "ReadOnlyToolProvider subclassed to record its returns",
    "tests.test_live_web_all_members._Probe": "AgentRole made concrete with no override",
}


def _modules() -> dict[str, Path]:
    out = {}
    for path in TESTS.rglob("*.py"):
        rel = path.relative_to(TESTS.parent).with_suffix("")
        out[".".join(rel.parts)] = path
    return out


def _top_classes(path: Path) -> set[str]:
    return {n.name for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.ClassDef)}


def _resolve(dotted: str):
    """The object a dotted path names: the longest importable module prefix, then attributes."""
    parts = dotted.split(".")
    for i in range(len(parts) - 1, 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        for attr in parts[i:]:
            obj = getattr(obj, attr)
        return obj
    raise ImportError(dotted)


def _doubles() -> list[type]:
    return [c for c in vars(doubles).values() if inspect.isclass(c) and c.__module__ == doubles.__name__
            and c.__name__ not in doubles.SCRIPTS]


# ── the closed list ────────────────────────────────────────────────────────────────────────


def test_every_double_names_what_it_stands_in_for():
    """``stands_in_for`` resolves to a class (or protocol) of production or a vendor, and ``test_api``
    names only methods the double defines."""
    problems = []
    for double in _doubles():
        target = getattr(double, "stands_in_for", None)
        if not isinstance(target, str) or target.startswith("tests."):
            problems.append(f"{double.__name__}: stands_in_for {target!r} names no production or vendor class")
            continue
        try:
            real = _resolve(target)
        except (ImportError, AttributeError) as exc:
            problems.append(f"{double.__name__}: stands_in_for {target!r} does not resolve ({exc})")
            continue
        if not inspect.isclass(real):
            problems.append(f"{double.__name__}: stands_in_for {target!r} is not a class")
        api = getattr(double, "test_api", None)
        if not isinstance(api, tuple) or any(not callable(getattr(double, m, None)) for m in api):
            problems.append(f"{double.__name__}: test_api {api!r} names a method it does not define")
    assert not problems, "\n".join(problems)


def _modules_bound(tree: ast.AST, modules: dict) -> dict[str, str]:
    """``{local name: test module}`` for every test module a file binds as a name (``import tests.x as
    y``, ``from tests import live_team``, ``from tests.invariants import drivers``)."""
    bound = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in modules and alias.asname:
                    bound[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if f"{node.module}.{alias.name}" in modules:
                    bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def test_a_class_another_test_file_imports_is_a_double_here_or_a_listed_helper():
    """A class defined in one test file and used by another (imported by name, or read off the module,
    ``drivers._Unscripted``) is a double (in ``tests/doubles.py``) or on :data:`HELPERS`: the list stays
    closed, so a shared double cannot drift unseen in a test file."""
    modules = _modules()
    defined = {name: _top_classes(path) for name, path in modules.items()}
    found = []
    for name, path in modules.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        uses = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in modules and node.module != name:
                uses += [(node.module, alias.name, node.lineno) for alias in node.names]
        for local, module in _modules_bound(tree, modules).items():
            if module == name:
                continue
            uses += [(module, node.attr, node.lineno) for node in ast.walk(tree)
                     if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == local]
        for module, cls, line in uses:
            if module != "tests.doubles" and cls in defined[module] and f"{module}.{cls}" not in HELPERS:
                found.append(f"{path.relative_to(TESTS.parent)}:{line} uses {module}.{cls}")
    assert not found, ("a class shared across test files lives in tests/doubles.py (a double, naming what it "
                       "stands in for) or on HELPERS (no double):\n" + "\n".join(sorted(set(found))))


def test_a_live_cell_defines_no_double():
    """A live cell defines data records and the shared harness only; its doubles live in ``tests/doubles.py``."""
    found = []
    for name, path in _modules().items():
        if not name.rsplit(".", 1)[-1].startswith(LIVE):
            continue
        nested = {n.name for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(n, ast.ClassDef)}
        for cls in sorted(nested):  # a class defined inside a function counts too
            if f"{name}.{cls}" not in LIVE_CLASSES:
                found.append(f"{path.relative_to(TESTS.parent)}: {cls}")
    assert not found, "a live cell's double belongs in tests/doubles.py:\n" + "\n".join(found)


def test_the_listed_helpers_and_live_classes_exist():
    """No stale entry: a listed class is still defined where the list says (a closed list, kept exact)."""
    modules = _modules()
    def classes(module):
        return {n.name for n in ast.walk(ast.parse(modules[module].read_text(encoding="utf-8")))
                if isinstance(n, ast.ClassDef)}

    stale = [key for key in (*HELPERS, *LIVE_CLASSES) if key.rsplit(".", 1)[1] not in classes(key.rsplit(".", 1)[0])]
    assert not stale, stale


# ── signatures ─────────────────────────────────────────────────────────────────────────────


def _public(cls: type) -> dict[str, object]:
    names = {n for n in vars(cls) if not n.startswith("_") or n == "__call__"}
    for base in cls.__mro__[1:]:
        if base.__module__ == doubles.__name__:
            names |= {n for n in vars(base) if not n.startswith("_") or n == "__call__"}
    out = {}
    for n in names:
        member = inspect.getattr_static(cls, n)
        if isinstance(member, (staticmethod, classmethod)):
            member = member.__func__
        if inspect.isfunction(member):
            out[n] = member
    return out


def _accepts(double_fn, real_fn, *, ours: bool) -> list[str]:
    """Why ``double_fn`` cannot be called as ``real_fn`` is called: positional parameters match by
    position (a caller passes them so), keyword-only ones by name. Every parameter of one of our classes
    (``ours``) is checked, optional ones included (production passes ``environment=`` when a call names
    one); of a vendor's class only the required ones, its optional parameters being many and mostly
    unused (a Telegram ``send_message``'s timeouts)."""
    def split(params):
        positional = [p for p in params.values() if p.name != "self"
                      and p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        keyword = {p.name: p for p in params.values() if p.kind is p.KEYWORD_ONLY}
        var = {p.kind for p in params.values() if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD)}
        return positional, keyword, var

    d_pos, d_kw, d_var = split(inspect.signature(double_fn).parameters)
    r_pos, r_kw, r_var = split(inspect.signature(real_fn).parameters)
    VP, VK = inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD
    problems = []
    for i, p in enumerate(r_pos):
        if (ours or p.default is p.empty) and i >= len(d_pos) and VP not in d_var \
                and not (VK in d_var and p.kind is p.POSITIONAL_OR_KEYWORD) and p.name not in d_kw:
            problems.append(f"lacks positional {p.name} (#{i + 1})")
        elif ours and p.kind is p.POSITIONAL_OR_KEYWORD and i < len(d_pos) and d_pos[i].name != p.name \
                and VK not in d_var:
            # A caller may pass it by name (``fetch(url, depth=...)``): renamed is as broken as dropped.
            problems.append(f"names #{i + 1} {d_pos[i].name!r}, the real one {p.name!r}")
    for name, p in r_kw.items():
        if (ours or p.default is p.empty) and name not in d_kw and VK not in d_var \
                and name not in {q.name for q in d_pos}:
            problems.append(f"lacks keyword {name}")
    if VP in r_var and ours and VP not in d_var:
        problems.append("lacks *args")
    if VK in r_var and ours and VK not in d_var:
        problems.append("lacks **kwargs")
    for i, p in enumerate(d_pos):
        if p.default is p.empty and i >= len(r_pos) and VP not in r_var:
            problems.append(f"requires positional {p.name}, which the real one does not take")
    for name, p in d_kw.items():
        if p.default is p.empty and name not in r_kw and VK not in r_var and name not in {q.name for q in r_pos}:
            problems.append(f"requires keyword {name}, which the real one does not take")
    return problems


@pytest.mark.parametrize("double", _doubles(), ids=lambda c: c.__name__)
def test_a_double_s_methods_are_the_real_class_s(double):
    """Every public method the double defines (but its ``test_api``) is one the real class has, of the same
    kind (``async`` or not), and accepts every parameter the real one takes: a call production makes
    reaches the double as it would reach the real class (``_FakeSandbox.call_tool`` lacked
    ``environment``, ``_LocalWeb.fetch`` lacked ``depth``, until 2026-12-01)."""
    real = _resolve(double.stands_in_for)
    problems = []
    for name, fn in sorted(_public(double).items()):
        if name in double.test_api:
            continue
        real_fn = getattr(real, name, None)
        if real_fn is None or not callable(real_fn):
            problems.append(f"{name}: {real.__name__} has no such method (list it in test_api if the test adds it)")
            continue
        if inspect.iscoroutinefunction(fn) != inspect.iscoroutinefunction(real_fn) and \
                not inspect.isasyncgenfunction(fn) and not inspect.isasyncgenfunction(real_fn):
            problems.append(f"{name}: async on one side only")
        try:
            problems += [f"{name}: {p}" for p in _accepts(fn, real_fn, ours=real.__module__.startswith("auto_research"))]
        except (TypeError, ValueError):
            continue  # a builtin or C method with no readable signature: kind and presence checked above
    assert not problems, f"{double.__name__} drifted from {double.stands_in_for}:\n" + "\n".join(problems)


# ── fake tools ─────────────────────────────────────────────────────────────────────────────


def test_a_fake_tool_production_would_refuse_is_refused_where_it_is_built():
    """``FakeRegistry`` runs production's manifest checks on every fake tool it serves: one declaring no
    ``returns``, or an argument without a kind, is refused at construction, naming why."""
    with pytest.raises(ValueError, match="returns"):
        doubles.FakeRegistry({"tk_plot"}, set(), returns="figures, please")
    with pytest.raises(ValueError, match="kind"):
        doubles.FakeRegistry({"tk_fit"}, set(), {"type": "object", "properties": {"model": {"type": "string"}}})
    entry = doubles.FakeRegistry({"tk_fit"}, set()).spec("tk_fit")
    assert doubles.manifest_problems("tk_fit", entry) == []
    assert doubles.manifest_problems("tk_fit", {**entry, "returns": None})  # launch's rule, checked


def test_a_fake_sandbox_given_the_unit_s_shell_forwards_shell_calls_to_it():
    """``FakeSandbox(mcp_client=)`` fakes only the toolkit process: a shell call goes to the shell client
    production wired, as ``PersistentSandbox.call_mcp_tool`` forwards it, and is recorded."""
    import asyncio

    class _Shell:
        def __init__(self):
            self.calls = []

        async def call_tool(self, kind, args):
            self.calls.append((kind, dict(args)))
            return {"exit_code": 0, "stdout": f"ran {args['command']}", "stderr": ""}

    shell = _Shell()
    sandbox = doubles.FakeSandbox(mcp_client=shell, mcp_fn=lambda kind, args: {"exit_code": 9})
    answer = asyncio.run(sandbox.call_mcp_tool("mcp.builtin.bash_exec", {"command": "ls"}))
    assert answer == {"exit_code": 0, "stdout": "ran ls", "stderr": ""}
    assert shell.calls == [("mcp.builtin.bash_exec", {"command": "ls"})]
    assert sandbox.mcp_calls == [("mcp.builtin.bash_exec", {"command": "ls"})]


@pytest.mark.parametrize("kind", ["scripted", "door-script"])
def test_an_agent_runtime_double_waiting_for_the_driver_ends_the_wait_at_its_interrupt(kind):
    """The wait for the driver of the two agent runtime doubles ends at an interrupt, as
    ``claude_agent_sdk``'s ``_until`` releases on one: with nobody reading its events the runtime
    waits (counted loop passes), is interrupted, and its turn ends on ``Stopped(interrupted)``."""
    import asyncio
    from types import SimpleNamespace

    from auto_research.harness.runtime import Request, Stopped
    from auto_research.models.types import ModelMessage, ModelResponse

    async def go():
        if kind == "scripted":
            async def respond(conversation, definitions):
                return ModelResponse(stop="end_turn", content="done")

            runtime = doubles.ScriptedRuntime(SimpleNamespace(), respond=respond)
            await runtime.start(SimpleNamespace(system="", history=[], door=SimpleNamespace(list_tools=list)))
            events = runtime._events
        else:
            runtime = doubles.DoorScriptRuntime([doubles.Stop()], door=None)
            events = runtime.events
        await runtime.send(ModelMessage(role="user", content="go"))
        for _ in range(500):
            await asyncio.sleep(0)
        waiting = not runtime._turn.done()  # nobody reads: the runtime holds at its first wait or its request's
        await runtime.interrupt()
        for _ in range(500):
            await asyncio.sleep(0)
        assert runtime._turn.done()
        return waiting, [events.get_nowait() for _ in range(events.qsize())]

    waiting, emitted = asyncio.run(go())
    assert waiting
    assert isinstance(emitted[-1], Stopped) and emitted[-1].interrupted, emitted
