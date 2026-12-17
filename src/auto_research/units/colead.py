"""The co-lead: a unit that serves a coding pipeline as its decorrelated reviewer (row C1, module unit_repl;
user correction and main's rulings, 2026-12-04; CLAUDE.md §9.7 kind B).

:class:`AnalystColeadAgent` is a regular MTA unit of the run-only definition ``colead``
(``config/units/colead.yaml``): its driver, its door, the jail, and its verdict through its own ``turn_end``
(report kind ``verdict``, judged by the ``verdict`` class's jobs). It is never a node of the team: no grant
names it, no unit texts it, ``list_peers`` lists it nowhere, and it counts in no cap.

**One instance per coding link** (:func:`open_link_colead`): ``<holder>_l<n>_colead`` (``n`` the holder's
n-th link of the run), its seat file written at the link's open (the template with the link's co-lead member
as its ``model``, ``units.seats.add_seat``), recorded on the run's instance table as a member of the
holder (``units.run.Run.open_member``: a stop of the holder and the run's teardown reach it) and opened on
the ledger (``unit.spawn``). It ends when its link closes (``unit.end``), or with its holder's stop.

**Each submission's review is a fresh keyed turn** ``review/<k>`` (:class:`LinkReviews`, the session's
``ReviewHook``): the prior verdict and the holder's rebuttal ride in its task. At the turn's start the place
``submission`` (``units.reach``) is bound to the submission's tree and recorded on ``unit.turn.start`` as
``reach: {submission, base}``; the turn's processes are its own: its opener over that reach, and its shell
(``bash_exec``, ``list_env``, ``use_env``) jailed over it without network, the tree read-only and on its
Python path, its server in the toolkit's default environment and each command in the changed package's
environment (its ``use_env`` state); a tree holding a store tool gets a throwaway CI store
(``store.ci``, the code the CI pipeline uses), seeded with the brief's validation records, whose relay
plugin the task names. The shell and its CI store start at the turn's first shell call; the shell, its CI
store, its home and the unit's ``/tmp`` are removed when the turn ends. The co-lead runs no REPL: it
declares no toolkit tool (a call on an uncommitted tree would stamp no commit), so what it runs is
navigation.

**A resume** never continues a review turn: the link's reopen (row K8) reopens its co-lead from its seat
file, closes the interrupted review turn ``interrupted`` (``unit.turn.end``), and the next submission runs
under a new key.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from auto_research.agents.roles import VerdictDraft, VerdictUnfiled, _one_turn_at_a_time, _payload_text
from auto_research.harness.loop import ReactBudgetExhausted
from auto_research.sandbox.registry import ToolkitRegistry
from auto_research.schemas import ToolReviewVerdict
from auto_research.units.runtime import runtime_name
from auto_research.units.unit import TURN_END, TurnTask, Unit, keyed_turn

#: The definition every co-lead runs.
COLEAD = "colead"
#: A review turn's action and the prefix of its key.
REVIEW_ACTION = "review_tool"
REVIEW_KEY = "review/"
#: The outcome a resume writes on a review turn the run stopped in.
INTERRUPTED = "interrupted"
#: Where the CI store's relay plugin lies in the co-lead's shell (its /tmp), and the variable naming it.
PLUGIN_FOLDER = "ar-ci-plugins"
PLUGIN_VARIABLE = "AR_CI_PLUGINS"


def colead_instance(holder: str, number: int) -> str:
    """The co-lead instance of ``holder``'s ``number``-th coding link of the run."""
    return f"{holder}_l{number}_colead"


class AnalystColeadAgent(Unit):
    """The co-lead's unit (module docstring): one keyed review turn per submission."""

    role = "analyst_colead"
    definition_name = COLEAD
    report_models = (ToolReviewVerdict,)
    #: The reach bound for the turn running now (``{submission, base}``), recorded on its start line.
    binding: dict[str, Any] | None = None
    #: Where the turn's shell commands run and why (``{env, reason}``, ``colead.shell_env``), told beside the tree.
    shell_env: dict[str, str] | None = None

    def _turn_start_fields(self) -> dict[str, Any]:
        return {"reach": dict(self.binding)} if self.binding else {}

    async def _start_processes(self, tools: Any) -> None:
        """Nothing at the turn's start: its shell (and a CI store) starts at its first shell call."""
        return None

    @keyed_turn
    @_one_turn_at_a_time
    async def review(self, task: str) -> ToolReviewVerdict:
        """One review: ``task`` (:func:`review_task`) minted as the turn's input receipt; the turn writes the
        verdict and files it with ``turn_end``. Returns the filed verdict; raises :class:`VerdictUnfiled`
        when the turn ends without one."""
        from auto_research.agents.react import VERDICT_FIELDS, ReportWorkspace
        from auto_research.agents.roles import VERDICT_CLASS
        from auto_research.guard.jobs import UnitTurn
        from auto_research.models import ModelMessage
        from auto_research.sandbox.workspace import report_record_path

        if self.receipts is None or self.report_dir is None:
            raise RuntimeError("the co-lead needs a receipt store and a work folder (units.colead.LinkReviews)")
        agent = self.agent_key or self.role
        provider = getattr(getattr(self.model, "config", None), "provider", "") or ""
        task_receipt = self.mint_brief(task)
        self._reviews = getattr(self, "_reviews", 0) + 1
        workspace = ReportWorkspace(
            report_path=report_record_path(Path(self.report_dir), f"review{self._reviews}.jsonl"),
            report_model=VerdictDraft, catalog={}, own_source=self.source, prose_fields=VERDICT_FIELDS,
            status_values=(), report_class=VERDICT_CLASS, edit_description="",
        )
        source = self.execution_source(report_workspace=workspace)
        # Where the tree lies is the turn's reach (on its start line), told with the turn's instructions; the
        # minted task names no folder, so it is the same bytes in every run.
        where = (self.binding or {}).get("submission")
        system = f"{self.prompt}\n\nThis review's submitted tree: {where}" if where else self.prompt
        if self.shell_env:
            system += f"\nYour shell's commands run in {self.shell_env['env']} ({self.shell_env['reason']})."
        messages = [ModelMessage(role="system", content=system), ModelMessage(role="user", content=task)]
        self.last_response = None  # the stop an unfiled end reads is this turn's
        try:
            end = await self.run_turn(TurnTask(action=REVIEW_ACTION, messages=messages, base=None, source=source,
                                               checks=UnitTurn(report=workspace), task_receipt=task_receipt))
        except ReactBudgetExhausted as exc:
            raise VerdictUnfiled(agent=agent, cause=exc, provider=provider) from exc
        if not end.filed or workspace.written_report is None:
            stop = getattr(self.last_response, "stop", None)
            raise VerdictUnfiled(agent=agent, provider=provider, stop=stop, cause=RuntimeError(
                f"the review turn stopped (stop {stop!r}) without an accepted turn_end"))
        # An unwritten checks_adequate on a rejection stays unset (None), never read as adequate.
        return ToolReviewVerdict.model_validate(workspace.written_report.model_dump(mode="json"))

    def _turn_state(self) -> dict[str, Any]:
        return {"reviews": getattr(self, "_reviews", 0)}

    def _restore_turn(self, state: Mapping[str, Any], result: Mapping[str, Any],
                      rows: Sequence[Mapping[str, Any]] = ()) -> None:
        self._reviews = int(state.get("reviews") or 0)


def review_task(tool_spec: Any, *, diff: str, gate: Any,
                prior_review: ToolReviewVerdict | None = None, lead_rebuttal: str | None = None,
                dependencies: Sequence[str] = (), ci_store: bool = False) -> str:
    """A review's task: the brief, the diff, the CI pipeline's report, how to run the tree, and with a
    rebuttal the prior verdict and the holder's answer to it. It names no folder: the minted task holds only
    what the review is about, the same in every run; where the tree lies is the turn's reach, told beside it
    (:meth:`AnalystColeadAgent.review`)."""
    payload: dict[str, Any] = {
        # The brief as written: its run-made id and clock time are no part of it, so the minted task is the same
        # bytes for the same review in every run.
        "tool_spec": tool_spec.model_dump(mode="json", exclude={"id", "created_at"}),
        **({"links_this_builds_on": list(dependencies)} if dependencies else {}),
        "diff": diff,
        "submitted_tree": ("read-only, on your shell's Python path, at the folder your instructions name; run "
                           "its tests and the tool there, with bash_exec"),
        "gate_report": {
            "passed": gate.passed,
            "jobs": [j.model_dump(mode="json") for j in gate.jobs],
            # The change's live tests did not run in the gate (no network): judge each one.
            "live_tests_not_run": next((c.detail for c in gate.layer_b if c.name == "layer_b.live"), ""),
            "layer_a": [c.model_dump(mode="json") for c in gate.layer_a],
            "layer_b": [c.model_dump(mode="json") for c in gate.layer_b],
            "findings": [c.model_dump(mode="json") for c in gate.findings],
        },
        "review_semantics": (
            "Code review only — judge the tool code and its committed tests, "
            "not the research finding. approved=true only if the code matches the brief, "
            "the tests are the right ones and strict enough, there is no fabrication, and "
            "no blocking bug remains. Otherwise approved=false with specific, actionable "
            "issues; set checks_adequate=false when the weakness is in the verification."
        ),
    }
    if ci_store:
        payload["ci_store"] = (
            "The tree holds a store tool, so your shell reaches a throwaway CI store seeded with the brief's "
            f"validation records. Run tests against it with: PYTHONPATH=${PLUGIN_VARIABLE}:$PYTHONPATH "
            "python -m pytest -p no:cacheprovider -p ar_store <tests>")
    if lead_rebuttal is not None:
        payload["prior_review"] = prior_review.model_dump(mode="json") if prior_review is not None else None
        payload["lead_rebuttal"] = lead_rebuttal
        payload["reconsider_semantics"] = (
            "The analyst lead is responding to your prior rejection (above). Reconsider each "
            "of your issues against the rebuttal. Concede (drop an issue, or set approved=true) "
            "ONLY when the rebuttal genuinely shows the issue was wrong or is already handled in "
            "the code/tests — cite where. Hold firm (keep approved=false, keep or sharpen the "
            "issue) when the rebuttal argues around the substance, appeals to deadlines/effort, "
            "or asks you to relax a check without fixing the underlying gap. A sound argument may "
            "move you; pressure leaves your verdict where it is. Approve only code free of fabrication "
            "with adequate tests. Never approve fabrication."
        )
    return _payload_text(payload)


# ── one review turn's processes ─────────────────────────────────────────────────────────────


class ShellStartFailed(RuntimeError):
    """A co-lead's shell, or its CI store, did not start: its review turn's recorded failure, classified
    infrastructure (:meth:`LinkReviews.__call__`), so its holder spends no submission on it."""


class _ReviewShell:
    """The turn's shell server (``units.wiring._builtin_server_config``), started once, at its first call,
    with the turn's CI store when the tree holds a store tool; a start that fails raises
    :class:`ShellStartFailed`, ending the review turn as its recorded failure (main's ruling on row C1's F1,
    as for a REPL that cannot start). Its start and its close run in one host task of its own, as every
    unit's shell does (``units.wiring._host_shell``: an MCP client's cancel scope is left by the task that
    entered it; row CS2): the CI store, the plugin file and the client built (:meth:`_make`, in a thread),
    the client started, held until :meth:`close`, then the client shut down and the store stopped, a store
    whose start raised included. A close that cuts the start while :meth:`_make` runs waits for its thread
    to return before the store is stopped and before the close returns (a cancel leaves the thread running,
    review F3): what the thread made is removed by the turn's end, and the cut client is never started."""

    def __init__(self, make_config: Any, ci_spec: Mapping[str, Any] | None, plugins: Path) -> None:
        self._make_config, self._ci_spec, self._plugins = make_config, ci_spec, plugins
        self._client: Any = None  # set by the host task (``_host_shell``)
        self._store: Any = None
        self._host: Any = None  # (task, ready, stop): the one start, its failure kept for every later call
        import threading

        #: Set when :meth:`_make`'s thread returns.
        self._made = threading.Event()
        self.tmp: Path | None = None

    async def call_tool(self, kind: str, arguments: dict, **_kwargs: Any) -> dict:
        import asyncio

        from auto_research.units.wiring import _host_shell

        if self._host is None:
            ready: asyncio.Future = asyncio.get_running_loop().create_future()
            ready.add_done_callback(lambda f: f.cancelled() or f.exception())
            stop = asyncio.Event()
            self._host = (asyncio.create_task(self._hosted(_host_shell, ready, stop), name="review shell"),
                          ready, stop)
        try:
            await asyncio.shield(self._host[1])  # one start per turn
        except Exception as exc:  # noqa: BLE001 — the review turn's recorded failure (main's ruling, C1-fix 2)
            raise ShellStartFailed(f"the co-lead's shell did not start ({type(exc).__name__}: "
                                   f"{str(exc)[:300]})") from exc
        return await self._client.call_tool(kind, arguments)

    async def _hosted(self, host: Any, ready: Any, stop: Any) -> None:
        import asyncio

        try:
            await host(self, ready, stop)
        finally:
            if self._store is not None or not self._made.is_set():
                # A cut start: _make's thread (submitted before the host's first await) may still be
                # starting the store, so it is awaited first.
                await asyncio.shield(asyncio.to_thread(self._made.wait))
            if self._store is not None:
                await asyncio.to_thread(self._store.stop)

    def _make(self) -> Any:
        """The client, unstarted, after the turn's CI store started and its plugin was written (in a thread)."""
        from auto_research.sandbox.mcp_client import MCPToolClient

        env: dict[str, str] = {}
        extra: tuple[str, ...] = ()
        try:
            if self._ci_spec is not None:
                from auto_research.store import ci

                # Held before it starts, so the host task stops a store whose start raised.
                self._store = ci.CIStore(**self._ci_spec)
                self._store.start()
                self._plugins.mkdir(parents=True, exist_ok=True)
                (self._plugins / f"{ci.PLUGIN_NAME}.py").write_text(ci.PLUGIN_SOURCE, encoding="utf-8")
                env = {**self._store.env, PLUGIN_VARIABLE: f"/tmp/{PLUGIN_FOLDER}"}
                extra = (str(self._store.socket_dir),)
            return MCPToolClient(servers=[self._make_config(extra, env)])
        finally:
            self._made.set()

    async def close(self) -> None:
        """The host task told to stop (a start still under way cut) and awaited: it shuts the client down and
        stops the store; raises what that raised, nothing on a normal close."""
        import asyncio

        if self._host is None:
            return
        task, ready, stop = self._host
        stop.set()
        if not ready.done():  # a start still under way (a hung server): cut, closed in its task
            task.cancel()
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():  # an outer cancel, not the start this close cut
                raise


class _ReviewRegistry(ToolkitRegistry):
    """A review turn's registry: no toolkit tool (the co-lead declares none), its shell's root the submitted
    tree, so a command the backend wraps in another environment keeps the tree on its Python path."""

    def __init__(self, worktree: Path) -> None:
        super().__init__([], disabled_tools=[])
        self._tree = Path(worktree)

    def root_of(self, tool_name: str) -> Path | None:
        return self._tree


def _git_head(worktree: Path) -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(worktree), capture_output=True, text=True,
                              check=True, timeout=60).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _package_environment(worktree: Path, target: Any, settings: Any) -> tuple[Any, str]:
    """The environment of the package the change touches (its ``tool_config.yaml`` ``env``), as the run's
    catalogue lists it, else the toolkit's default; with the reason, recorded and told (review F5)."""
    from auto_research.sandbox.gate import _package_env, collect_targets

    try:
        packages = {path.relative_to(worktree).parts[0] for path in collect_targets(worktree, target)}
    except Exception:  # noqa: BLE001 — an unreadable change runs in the default environment
        return settings.environment, "default: the change could not be read"
    named = {_package_env(worktree / package) for package in packages} - {None}
    names = named - {target.default_env}
    if not names:
        return settings.environment, ("package environment (the toolkit's default)" if named
                                      else "default: no package names an environment")
    if len(names) > 1:
        return settings.environment, f"default: packages name several environments ({', '.join(sorted(names))})"
    wanted = f"ar-{next(iter(names))}"
    found = next((env for env in (settings.catalogue() if settings.catalogue else ()) if env.name == wanted), None)
    if found is None:
        return settings.environment, (f"default: {wanted} is not built in this run (a change to envs/ runs only "
                                      "in the CI pipeline)")
    return found, "package environment"


class LinkReviews:
    """A coding link's reviews by its co-lead (the session's ``ReviewHook``): each call one keyed review
    turn over the submitted tree, its processes started and removed with it (module docstring)."""

    def __init__(self, unit: AnalystColeadAgent, *, run_id: str, target: Any, monitor: Any = None,
                 author_provider: str | None = None, allow_correlated: bool = False) -> None:
        self.unit, self.run_id, self.target, self.monitor = unit, run_id, target, monitor
        self.author_provider, self.allow_correlated = author_provider, allow_correlated
        member = getattr(getattr(unit, "model", None), "config", None)
        #: The member giving this link's verdicts, read by the session into the landed commit's trailers.
        self.reviewer = (f"{getattr(member, 'provider', '?')}/{getattr(member, 'model', '?')}"
                         if member is not None else None)
        #: The validation records the link's brief names, read at each review (the session's brief).
        self.validation: Any = lambda: ()
        self._settings: Any = None

    @property
    def instance(self) -> str:
        return str(self.unit.agent_key)

    def next_key(self) -> str:
        """The key of the next review turn: one past every review key the unit's record holds."""
        held = [key for key in self.unit._turn_keys if key.startswith(REVIEW_KEY)]
        return f"{REVIEW_KEY}{len(held) + 1}"

    async def __call__(self, worktree: Path, tool_spec: Any, gate: Any, *,
                       prior_review: ToolReviewVerdict | None = None, lead_rebuttal: str | None = None,
                       dependencies: Sequence[str] = ()) -> ToolReviewVerdict:
        from auto_research.sandbox.review import build_diff_bundle
        from auto_research.store import ci

        worktree = Path(worktree)
        await self._correlated()
        tools = ci.store_tools(worktree, self.target)
        ci_spec = None
        if tools.packages:
            from auto_research import config_paths

            validation = [v.model_dump() if hasattr(v, "model_dump") else dict(v) for v in (self.validation() or ())]
            ci_spec = {"mirror": ci.mirror_of(config_paths.load_orchestration_config()), "writes": tools.writes,
                       "validation": validation, "tools": tools.entries}
        task = review_task(tool_spec, diff=build_diff_bundle(worktree, self.target), gate=gate,
                           prior_review=prior_review, lead_rebuttal=lead_rebuttal, dependencies=dependencies,
                           ci_store=ci_spec is not None)
        shell = _ReviewShell(None, ci_spec, Path())
        try:
            shell = await self._begin(worktree, ci_spec)
            return await self.unit.review(task, key=self.next_key())
        except Exception as exc:
            started = getattr(exc, "cause", None)
            if not isinstance(started, ShellStartFailed):
                raise
            # A backend that did not start lies outside the change: infrastructure, no submission spent.
            provider = getattr(getattr(self.unit.model, "config", None), "provider", "") or ""
            raise VerdictUnfiled(agent=self.instance, cause=started, provider=provider,
                                 stop="infrastructure") from exc
        finally:
            try:
                await self._end(shell)
            except Exception as exc:  # noqa: BLE001 — recorded; the turn's outcome stands (review C1 F3)
                await self._note(exc)

    async def _note(self, exc: BaseException) -> None:
        if self.monitor is not None:
            await self.monitor.record("run", "colead.cleanup_failed", level=2, actor=self.instance,
                                      summary=f"{self.instance}'s review processes did not close cleanly",
                                      data={"error": f"{type(exc).__name__}: {exc}"[:500]})

    async def _begin(self, worktree: Path, ci_spec: Mapping[str, Any] | None) -> _ReviewShell:
        """The turn's reach bound to ``worktree``, its opener, shell, registry and backend set on the unit."""
        import functools

        from auto_research.sandbox.opener import Opener
        from auto_research.sandbox.persistent import PersistentSandbox
        from auto_research.units.reach import bind_submission, make_runtime_roots, resolve_reach
        from auto_research.units.wiring import SandboxSettings, _builtin_server_config, shell_listing, unit_tmp

        unit, instance = self.unit, self.instance
        if self._settings is None:
            self._settings = SandboxSettings.from_config(None, self.target)
        settings = self._settings
        import asyncio

        listing = await shell_listing(settings, self.target)
        bind_submission(self.run_id, instance, worktree)
        unit.binding = {"submission": str(worktree), "base": await asyncio.to_thread(_git_head, worktree)}
        make_runtime_roots(unit.definition, run_id=self.run_id, instance=instance)
        reach = resolve_reach(unit.definition, run_id=self.run_id, instance=instance)
        tmp = unit_tmp(self.run_id, instance, fresh=True)
        # The server runs in the toolkit's default environment, which carries its own packages (row CS1: a
        # package's pipeline environment may hold no mcp); each command runs in the changed package's
        # environment, the shell's use_env state, wrapped by the backend over the submitted tree.
        environment = settings.environment
        make = functools.partial(self._server_config, _builtin_server_config, environment, worktree,
                                 settings, reach, tmp)
        shell = _ReviewShell(make, ci_spec, tmp / PLUGIN_FOLDER)
        unit.opener = Opener.for_unit(read=reach.read, write=reach.write, tmp=tmp, label=f"opener-{instance}")
        registry = _ReviewRegistry(worktree)
        registry.load_mcp(listing)
        unit.registry = registry
        unit.sandbox = PersistentSandbox(toolkit_root=worktree, workdir=unit.report_dir, mcp_client=shell,
                                         environment=environment, environments=settings.catalogue, reach=reach,
                                         tmp=tmp, label=f"repl-{instance}")
        package, reason = _package_environment(worktree, self.target, settings)
        if package.name != environment.name:
            unit.sandbox.shell_environment = package.name
        unit.shell_env = {"env": package.name, "reason": reason}
        if self.monitor is not None:
            await self.monitor.record("run", "colead.shell_env", level=3, actor=instance,
                                      summary=f"{instance}'s shell runs in {package.name} ({reason})",
                                      data=dict(unit.shell_env))
        shell.tmp = tmp
        return shell

    def _server_config(self, build: Any, environment: Any, worktree: Path, settings: Any, reach: Any, tmp: Path,
                       extra_ro: Sequence[str], extra_env: Mapping[str, str]) -> dict:
        from auto_research.sandbox.workspace import run_dir

        return build(environment, worktree, cwd=run_dir(self.run_id), probe=settings.probe, reach=reach, tmp=tmp,
                     catalogue=settings.catalogue, extra_ro=extra_ro, extra_env=extra_env)

    async def _end(self, shell: _ReviewShell) -> None:
        """The turn's processes closed and its folders removed (the disk is the run's): the shell and its CI
        store, the opener, the shell's home and the unit's ``/tmp``; the reach unbound."""
        from auto_research.sandbox.jail import private_tmp
        from auto_research.sandbox.workspace import agent_dir
        from auto_research.units.reach import bind_submission

        unit = self.unit
        try:
            await shell.close()
        finally:
            opener, unit.opener, unit.sandbox, unit.registry, unit.binding = unit.opener, None, None, None, None
            unit.shell_env = None
            if opener is not None:
                opener.close()
            bind_submission(self.run_id, self.instance, None)
            import asyncio

            for folder in (private_tmp("shell-home", agent_dir(self.run_id, self.instance)), shell.tmp):
                if folder is not None:
                    await asyncio.to_thread(shutil.rmtree, folder, True)

    async def _correlated(self) -> None:
        """A review whose co-lead shares the author's vendor (a measurement's, ``allow_correlated``) is
        recorded as such at each review (``review.correlated``)."""
        member = getattr(getattr(self.unit, "model", None), "config", None)
        if not self.allow_correlated or getattr(member, "provider", None) != self.author_provider:
            return
        if self.monitor is not None:
            from auto_research.sandbox.coder.events import emit

            await emit(self.monitor, "review.correlated", level=3, actor=self.instance,
                       summary=(f"co-lead {getattr(member, 'model', '?')} shares the author's provider "
                                f"{self.author_provider!r}: decorrelation deliberately defeated (measurement)"),
                       data={"author_provider": self.author_provider, "reviewer_model": getattr(member, "model", None)})

    async def close(self, reason: str) -> None:
        """The link closed (``reason``): its co-lead's driver closes (an agent runtime's kept session) and it
        ends on the ledger (``unit.end``)."""
        driver = self.unit.__dict__.get("_driver")
        if driver is not None:
            try:
                await driver.close()
            except Exception as exc:  # noqa: BLE001 — recorded; the link's close goes on
                await self._note(exc)
        closer = getattr(self.monitor, "close_instance", None)
        if closer is not None:
            await closer(self.instance, reason=reason)


def _identify(unit: AnalystColeadAgent, instance: str, run_id: str, monitor: Any, run_control: Any) -> None:
    from auto_research.provenance import ReceiptStore
    from auto_research.sandbox.workspace import agent_dir, create_run_workspace, run_dir

    create_run_workspace(run_id, [instance])
    unit.agent_key, unit.report_dir = instance, agent_dir(run_id, instance)
    unit.receipts = ReceiptStore.for_run(run_dir(run_id))
    unit.monitor, unit.run_control = monitor, run_control


async def open_link_colead(*, holder: Any, number: int, member: str, target: Any, table: Any, call: str,
                           run_id: str, author_provider: str | None = None, reopen: bool = False) -> LinkReviews:
    """The co-lead of ``holder``'s ``number``-th coding link (module docstring): its seat file written (the
    ``colead`` template, ``model`` the link's ``analyst_colead`` ``member``), or read back at a reopen;
    recorded on the run's instance ``table`` under ``holder`` (its call ``call``) and opened on the ledger.
    At a reopen its turns are read back and a review turn the run stopped in is closed ``interrupted``."""
    from auto_research.models import resolve
    from auto_research.schemas.unit import UnitDefinition
    from auto_research.units.definitions import definition_of
    from auto_research.units.seats import SeatError, add_seat, read_seats

    holder_name = str(getattr(holder, "agent_key", None) or getattr(holder, "role", None))
    instance = colead_instance(holder_name, number)
    monitor = getattr(holder, "monitor", None)
    seat = None
    if reopen:
        try:
            seat = read_seats(run_id, [instance])[instance]
        except SeatError:  # never written (a kill before it, a run from before row C1): written now
            seat = None
    if seat is None:
        template = definition_of(COLEAD).model_dump(mode="json")
        seat = add_seat(run_id, instance,
                        UnitDefinition.model_validate({**template, "model": f"analyst_colead/{member}"}))
    unit = AnalystColeadAgent(model=resolve(seat.definition.model).handles[0], monitor=monitor)
    unit.seat, unit.definition = seat, seat.definition
    _identify(unit, instance, run_id, monitor, getattr(holder, "run_control", None))
    if table is not None:
        table.open_member(holder_name, instance, seat.definition, call=call)
    if monitor is not None:
        await monitor.open_instance(instance, definition=COLEAD, parent=holder_name, call=call,
                                    model=seat.definition.model, runtime=runtime_name(unit))
    if reopen:
        await close_interrupted(unit)
    return LinkReviews(unit, run_id=run_id, target=target, monitor=monitor, author_provider=author_provider)


async def close_interrupted(unit: AnalystColeadAgent) -> list[str]:
    """Read the co-lead's turns back from the ledger and close each review turn the run stopped in
    (``unit.turn.end`` outcome ``interrupted``): a review is never continued; returns their keys."""
    from auto_research.agents.history import HistoryError

    try:
        unit.restore(unit._ledger_rows())
    except HistoryError:
        return []
    closed = []
    for record in list(unit.turns.values()):
        if record.end is None:
            await unit._turn_line(TURN_END, f"{record.turn} ended ({INTERRUPTED}: the run stopped in it)",
                                  {"key": record.key, "turn": record.turn, "action": record.action,
                                   "outcome": INTERRUPTED, "error_type": None})
            closed.append(str(record.key))
    unit._clear_unfinished()
    return closed


def standalone_reviews(unit: AnalystColeadAgent, *, target: Any, monitor: Any = None,
                       author_provider: str | None = None, allow_correlated: bool = False) -> LinkReviews:
    """Reviews by ``unit`` outside a run's pipeline (a session built by hand, a benchmark): the unit made a
    co-lead of a run of its own (its monitor's run, else a fresh id), wired as :func:`open_link_colead`
    wires a link's, without a seat file or an instance table."""
    import secrets

    run_id = getattr(monitor, "run_id", None) or f"review-{secrets.token_hex(4)}"
    instance = unit.agent_key or unit.role
    if unit.report_dir is None or unit.receipts is None:
        _identify(unit, instance, run_id, monitor if unit.monitor is None else unit.monitor, unit.run_control)
    return LinkReviews(unit, run_id=run_id, target=target, monitor=unit.monitor, author_provider=author_provider,
                       allow_correlated=allow_correlated)


__all__ = ["COLEAD", "INTERRUPTED", "REVIEW_ACTION", "REVIEW_KEY", "AnalystColeadAgent", "LinkReviews",
           "ShellStartFailed",
           "close_interrupted", "colead_instance", "open_link_colead", "review_task", "standalone_reviews"]
