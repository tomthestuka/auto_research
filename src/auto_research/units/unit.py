"""One MTA unit (CLAUDE.md §9.2; Phase 3 step 1, C2).

A :class:`Unit` is a graph seat configured by its definition (``config/units/<name>.yaml``,
:mod:`auto_research.units.definitions`): its caps, its free and terminal tools, its validator chain
and the tool names it is granted come from there. It holds the seat machinery every graph role
shares: the quick channel (E12), the kept turn a text resumes, one turn at a time, the history seed,
the turn's figures. :meth:`Unit.run_turn` runs one fresh turn: the turn's in-process source (an
existing provider, built for this turn by the role's task adapter through
:meth:`Unit.read_only_source` or :meth:`Unit.execution_source`, never mutated) composed with the
report tools (``guard.report``) and the channel (``guard.channel``) on the harness loop, exit only by
an accepted ``turn_end`` whose validator is the definition's chain (§2b, §9.3.1).

The four graph roles (``agents.roles``) are thin subclasses: each builds its turn's task message,
report workspace and source, and reads the filed report back. The co-lead and the status monitor
are not units; they run on :class:`~auto_research.agents.roles.AgentRole`, the bare loop host.

Imports: ``agents.roles`` imports this module after ``AgentRole`` and ``TurnOutcome`` are defined,
so it reads those at the top and everything else of ``agents`` inside the methods.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from auto_research.agents.roles import AgentRole, TurnOutcome, _one_turn_at_a_time
from auto_research.models import ModelMessage
from auto_research.schemas import DocumentRef, FigureRef


@dataclass(frozen=True)
class UnitTurn:
    """What a turn's validators read: one call shape for every validator (``Validator.call``).

    ``report`` is the turn's report workspace (the librarian's: its provider, its own editor);
    ``cycle`` the lead's; ``lookup``, ``budgets`` and ``render`` the reviewer's; ``viewable`` what a
    brief may name beyond the unit's scope (a receipt that reached it by message).
    """

    report: Any
    cycle: Any = None
    lookup: Any = None
    budgets: Mapping[str, int] | None = None
    render: Any = None
    viewable: Callable[[str], bool] | None = None


@dataclass
class TurnTask:
    """One fresh turn, as a role's task adapter hands it to :meth:`Unit.run_turn`.

    ``action`` labels the ledger lines (``review``, ``research``, ``analyze``, ``run_cycle``);
    ``messages`` is the seed (:meth:`Unit.seed`) and ``base`` the earlier turn it continues
    (:meth:`Unit._history_seed`); ``source`` the turn's in-process tools; ``checks`` what its
    validators read. ``share_messages`` runs the loop on ``messages`` itself and ``turn_id`` fixes
    the turn's id before the loop (the lead's chain driver edits that list and names that turn).
    """

    action: str
    messages: list
    base: Mapping[str, Any] | None
    source: Any
    checks: UnitTurn
    images: Sequence[FigureRef] = ()
    task_receipt: str | None = None
    share_messages: bool = False
    turn_id: str | None = None


@dataclass
class TurnEnd:
    """How a turn ended: ``filed`` is an accepted ``turn_end`` (``outcome.filed_form``, ruling D4),
    with the trajectory, the figures its tools produced and the documents a tool attached."""

    filed: bool
    messages: list
    figures: list[FigureRef] = field(default_factory=list)
    documents: list[DocumentRef] = field(default_factory=list)
    outcome: TurnOutcome = field(default_factory=TurnOutcome)


class Unit(AgentRole):
    """A graph seat: an :class:`AgentRole` configured by its definition, with the seat machinery.

    ``definition_name`` names the definition file (``config/units/<name>.yaml``); the definition
    is loaded once, at first use (:attr:`definition`), or set by the caller. ``source`` is the
    receipt source the unit mints under: the definition's, else the instance's name.
    """

    definition_name: str
    #: The report classes this role's task adapter files (its report workspace or editor reads
    #: them back); its definition's ``report`` must name one (:meth:`report_problem`).
    report_models: tuple[type, ...] = ()
    #: The seat's own file (``units.seats.Seat``, CLAUDE.md §9.4), set by the run's wiring
    #: (``graph.runtime.wire_seats``): the unit runs from it, and reads it again at each fresh turn.
    seat: Any | None = None
    #: The run's receipt store and the unit's work folder; the runtime sets both.
    receipts: Any | None = None
    report_dir: Any | None = None
    #: The execution backend (``definition.execution``): the jailed REPL and the toolkit registry,
    #: set by the runtime (``graph.runtime.attach_worker_runtime``); ``store_records`` its view of the
    #: stores' records, set with its store keys.
    sandbox: Any | None = None
    registry: Any | None = None
    store_records: Any | None = None

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # The quick channel (E12): the run's SeatRouter, set by run_research on the graph seats, and
        # the last finished turn kept so a message can resume it.
        self.channel: Any | None = None
        self._kept_turn: dict[str, Any] | None = None
        # (sender, kind) of texts the last turn put back when it filed, woken for when it ends (D5).
        self._pending_wake: list[tuple[str, str]] = []

    # ── the definition ──────────────────────────────────────────────────────────────────────

    @property
    def definition(self) -> Any:
        """The unit's definition (``UnitDefinition``): its seat's file once the run wired it
        (:attr:`seat`), else loaded from the configuration directory at first use
        (``units.definitions.load_definition``)."""
        loaded = self.__dict__.get("_definition")
        if loaded is None:
            from auto_research.units.definitions import definition_of

            loaded = definition_of(self.definition_name)
            self.definition = loaded
        return loaded

    @definition.setter
    def definition(self, value: Any) -> None:
        problem = type(self).report_problem(value)
        if problem:
            from auto_research.units.definitions import DefinitionError

            raise DefinitionError(problem)
        self._definition = value

    @classmethod
    def report_problem(cls, definition: Any) -> str | None:
        """Why ``definition``'s report is not one this role files, or ``None``."""
        from auto_research.units.definitions import REPORTS

        kind = REPORTS.get(definition.report)
        if cls.report_models and (kind is None or kind.model not in cls.report_models):
            names = ", ".join(m.__name__ for m in cls.report_models)
            return (f"{definition.name}: its report {definition.report!r} is not one the "
                    f"{cls.__name__} files ({names})")
        return None

    def _default_prompt(self) -> str:
        """The system prompt when none is given: the definition's ``prompt`` file, after the shared
        conventions and, on an agent SDK, its runtime's tool-name note (``agents.prompts.load_prompt``
        of its prompt role and its member's runtime)."""
        from auto_research.agents import roles
        from auto_research.units.definitions import UNIT_PROMPTS
        from auto_research.units.runtime import runtime_name
        from auto_research.units.runtimes import note_tools

        # Its member's runtime: a unit on an agent SDK reads that runtime's tool-name note too,
        # rendered for the tools it holds.
        return roles.load_prompt(UNIT_PROMPTS[self.definition.prompt], runtime=runtime_name(self),
                                 tools=note_tools(self.definition))

    def _model_role(self) -> str:
        """The ``models.yaml`` role backing the unit when no model is given: the definition's ``model``."""
        return self.definition.model

    @property
    def report_kind(self) -> Any:
        """The report the unit files (``units.definitions.ReportKind``): the definition's ``report``,
        its class and the fields and statuses its report tools offer."""
        from auto_research.units.definitions import REPORTS

        return REPORTS[self.definition.report]

    @property
    def driver(self) -> Any:
        """What this unit's turns run on (``units.runtime``, step 3 DR3): built from its model
        member's runtime at first use (``auto_research``: its own loop), or set by the caller."""
        driver = self.__dict__.get("_driver")
        if driver is None:
            from auto_research.units.runtime import driver_for

            driver = self._driver = driver_for(self)
        return driver

    @driver.setter
    def driver(self, value: Any) -> None:
        self._driver = value

    @property
    def source(self) -> str:
        """The receipt source the unit mints under: the definition's ``source``, else the instance's
        name (its ``agent_key``; a unit run outside a run is named by its role, as its ledger lines
        and ``ensure_run_control`` name it)."""
        return self.definition.source or self.agent_key or self.role

    @property
    def is_alive(self) -> bool:
        """True while the attached sandbox is running (or when no sandbox is used)."""
        if self.sandbox is None:
            return True
        return bool(self.sandbox.is_alive)

    # ── the seat: the quick channel, the kept turn, one turn at a time ─────────────────────────

    async def _react(
        self,
        *,
        tools: Any,
        resumed: bool = False,
        declared: list[dict] | None = None,
        **kwargs: Any,
    ) -> tuple[list, list[FigureRef], list[DocumentRef]]:
        """Run :meth:`_react_loop`, as a seat of the quick channel when one is wired (E12).

        With a router the seat's quick channel (``guard.channel.Channel``, built by
        ``roles.seat_channel``) is composed beside the provider's tools with its hook, the seat is
        marked live for the loop's duration (so a text to it lands in its inbox rather than
        resuming it), and a turn that ends on its terminal tool is kept, so a later message can
        resume it. Without one this is exactly the loop.
        """
        from auto_research.agents import roles
        from auto_research.agents.history import new_turn_id
        from auto_research.agents.react import LIST_PEERS_TOOL, WAIT_FOR_REPLY_TOOL

        coder = roles._coder_link(tools)
        if getattr(self, "channel", None) is None and (
            coder.session() is not None or coder.declared()
        ):
            # The lead reaches its coder only through `message(to="coder")`, so a lead that runs
            # authoring must be on a channel however it was built — a one-seat channel (no human,
            # no peers) when run_research did not put it on the team's.
            from auto_research.hitl.router import SeatRouter

            self.channel = SeatRouter(self.ensure_run_control(), monitor=self.monitor)
            self.channel.register(self.agent_key, self)
        # The turn's id is fixed here, before the loop, so every part the loop records names THIS
        # turn even when another loop of the same seat runs beside it (a background resume).
        kwargs.setdefault(
            "turn_id", new_turn_id(getattr(self, "agent_key", None) or self.role)
        )
        # This turn's own outcome (D4): whether ITS turn_end was accepted, and who sent the texts
        # it put back after filing (D5). Per turn, so a background resume of the same seat cannot
        # overwrite it the way it can the shared `last_filed_form`.
        outcome: TurnOutcome = kwargs.setdefault("outcome", TurnOutcome())
        session: dict[str, Any] = kwargs.setdefault("session", {})
        if getattr(self, "channel", None) is None:
            try:
                return await self.driver.loop(tools=tools, **kwargs)
            except Exception:
                self._kept_turn = None if not resumed else self._kept_turn
                raise
        channel = roles.seat_channel(self, tools, resumed=resumed, declared=declared)
        kwargs["free_tools"] = frozenset(kwargs.get("free_tools", frozenset())) | {
            WAIT_FOR_REPLY_TOOL, LIST_PEERS_TOOL
        }
        control = getattr(self, "run_control", None)
        if control is not None:
            control.set_live(self.agent_key, True)
        try:
            result = await self.driver.loop(tools=tools, channel=channel, **kwargs)
        except Exception:
            # A fresh turn that ends unfiled leaves the kept turn from an earlier round stale: a
            # text resuming it would continue a session that has moved past it (B2 review).
            if not resumed:
                self._kept_turn = None
            raise
        finally:
            if control is not None:
                control.set_live(self.agent_key, False)
        if outcome.filed_form is not None and kwargs.get("terminal_tools"):
            self._kept_turn = {
                "messages": result[0],
                # The turn that left this conversation: a resume continues it in the ledger.
                "turn_id": kwargs["turn_id"],
                # The turn's own source and validator: a resume runs on them as they ended.
                "tools": tools,
                "declared": channel.definitions(),
                "session": session,
                "kwargs": {
                    k: v for k, v in kwargs.items()
                    if k in ("cap", "free_tools", "absolute_cap", "terminal_tools", "validator")
                },
            }
        elif kwargs.get("terminal_tools") and not resumed:
            # A fresh turn that ended unfiled leaves the kept turn from an earlier round stale, as
            # a fresh turn that raised does (B2 review): a text then reaches the seat's next turn,
            # never a resume of a conversation the seat has moved past (step 3 DR3 review F1).
            self._kept_turn = None
        if outcome.requeued_from and self.has_kept_turn():
            # D5: texts that arrived in the batch that filed were put back in the inbox. The
            # seat is woken once the whole turn — the role method and its cleanup — is over
            # (`_one_turn_at_a_time`), so the resume never runs beside it.
            self.__dict__.setdefault("_pending_wake", []).extend(outcome.requeued_from)
        return result

    def has_kept_turn(self) -> bool:
        """Whether this seat finished a turn a message can resume (E12)."""
        return getattr(self, "_kept_turn", None) is not None

    @_one_turn_at_a_time
    async def resume(self) -> None:
        """Resume the kept turn to read what reached the inbox: the seat's normal loop, normal
        tools and cap, exit only by ``turn_end`` — with the filed report final (E12)."""
        from auto_research.run_control import WAKING_KINDS

        kept = getattr(self, "_kept_turn", None)
        if kept is None:
            return
        control = getattr(self, "run_control", None)
        if control is not None and not any(
            entry.kind in WAKING_KINDS for entry in control.peek_inbox(self.agent_key)
        ):
            # A fresh turn that ran first (the seat's turns run one at a time) already read what
            # this resume was started for; a notice alone waits for the seat's next turn.
            return
        # Live before the first await: a second text arriving while this resume reads the ledger
        # lands in the inbox instead of starting a second resume of the same turn (B8 review).
        if control is not None:
            control.set_live(self.agent_key, True)
        try:
            await self._resume_kept(kept)
        finally:
            if control is not None:
                control.set_live(self.agent_key, False)

    async def _resume_kept(self, kept: dict[str, Any]) -> None:
        from auto_research.agents.history import new_turn_id

        tools = kept["tools"]
        sandbox = getattr(tools, "sandbox", None)
        if sandbox is not None and hasattr(sandbox, "is_alive") and not sandbox.is_alive:
            await sandbox.start()
        saved_form, saved_response = self.last_filed_form, self.last_response
        turn_id = new_turn_id(getattr(self, "agent_key", None) or self.role)
        # B8: the kept turn is resumed from its rebuild in the run ledger — the record, not the
        # process's memory of it — whenever the ledger holds it (it always does in a run). The
        # rebuilt list becomes the kept list, so a failure or a later resume sees what this one
        # appended.
        # A runtime session holds its own conversation: only our loop re-sends the kept one.
        rebuilt, diverged = (await self._kept_turn_rebuild(kept) if self.driver.replays
                             else (None, False))
        if rebuilt is not None:
            kept["messages"] = rebuilt
        try:
            await self._react(
                turn_id=turn_id,
                seed_messages=kept["messages"], share_messages=True, tools=tools,
                action="resume", resumed=True, declared=kept["declared"],
                require_terminal=True,
                # A diverged kept list is recorded whole rather than by a base the ledger would
                # rebuild differently (which would poison every later rebuild of this seat).
                history_base=(
                    {"through": kept["turn_id"], "view": "verbatim",
                     "count": len(kept["messages"])}
                    if kept.get("turn_id") and not diverged else None
                ),
                session=kept.get("session"),
                **kept["kwargs"],
            )
        finally:
            self.last_filed_form, self.last_response = saved_form, saved_response
            # The kept list is shared, so whatever this resume appended is on it whether or not it
            # filed; the turn that recorded those appends is the one a next resume continues.
            if self._kept_turn is not None and self._kept_turn["messages"] is kept["messages"]:
                self._kept_turn["turn_id"] = turn_id

    async def _kept_turn_rebuild(self, kept: Mapping[str, Any]) -> tuple[list | None, bool]:
        """``(the kept turn rebuilt from the ledger, diverged)``.

        ``(None, False)`` without a ledger or turn id. A rebuild that does not match the kept list
        in memory is ``(None, True)``, recorded as ``*.history.diverged`` at level 1 with the first
        message that differs; the kept list is resumed then.
        """
        monitor, turn_id = self.monitor, kept.get("turn_id")
        if monitor is None or not turn_id or (
            getattr(monitor, "jsonl_path", None) is None and getattr(monitor, "chatter", 10) < 10
        ):
            return None, False
        from auto_research.agents.history import conversation, encode_message

        actor = getattr(self, "agent_key", None) or self.role
        first_diff = None
        try:
            rebuilt = await asyncio.to_thread(
                conversation, monitor, actor, turn_id, run_id=getattr(monitor, "run_id", None)
            )
            error = None
        except Exception as exc:  # noqa: BLE001 — the kept list still holds the turn
            rebuilt, error = None, repr(exc)
        if rebuilt is not None:
            mine = [encode_message(m) for m in kept["messages"]]
            theirs = [encode_message(m) for m in rebuilt]
            if mine == theirs:
                return rebuilt, False
            first_diff = next(
                (i for i, (a, b) in enumerate(zip(mine, theirs)) if a != b), min(len(mine), len(theirs))
            )
            error = "the ledger's rebuild differs from the kept turn"
        await self._record(
            f"{self.role}.history.diverged", level=1,
            summary=f"{actor}: resuming from the kept turn (the ledger rebuild did not serve)",
            data={"error": error, "turn": turn_id, "first_differing_message": first_diff},
        )
        return None, True

    def _viewable_by_message(self, handle: str) -> bool:
        """A receipt of this run: any seat may open it, so a brief may name it (view is global)."""
        from auto_research.agents import roles

        return roles._seat_viewable(self, handle)

    def ensure_run_control(self) -> Any:
        """This seat's RunControl, creating one when the role runs without a run (a benchmark's
        lead), so the coder's messages still reach its inbox."""
        if self.run_control is None:
            from auto_research.run_control import RunControl

            self.run_control = RunControl()
        if not self.agent_key:
            self.agent_key = self.role
        return self.run_control

    def _requeue_unread(self, entries: Sequence[Any]) -> list[tuple[str, str]]:
        """Put inbox entries this turn drained but never showed back in the seat's inbox (D1, D5).

        ``entries`` are the ``InboxEntry`` objects in arrival order, re-queued as they arrived
        (sender, kind, handles), so a later turn renders each once. A grace countdown, coder event
        or compaction pin is not an inbox entry and stays with its turn. Returns ``(sender,
        kind)`` per entry, which decides whether the idle seat is woken (``SeatRouter.wake``).
        """
        control = self.run_control
        if control is None or not self.agent_key:
            return []
        for entry in entries:
            control.add_steer(
                self.agent_key, entry.text, sender=entry.sender, kind=entry.kind,
                handles=entry.handles,
                in_conversation=getattr(entry, "in_conversation", False),
                noted=getattr(entry, "noted", False),
            )
        return [(entry.sender, entry.kind) for entry in entries]

    async def _history_seed(self) -> tuple[list, dict | None]:
        """This seat's opening messages for its next turn, and the base to record (B2).

        Every graph role is one session across its turns (human ruling 2026-10-18): the worker's
        ``analyze``, the lead's ``run_cycle``, the reviewer's ``review`` and the librarian's
        ``research`` each open with this, then that turn's own task.

        At a turn boundary the earlier turns become ONE user message: the seat's latest turn,
        rebuilt from the run ledger (this run's rows only), is compacted by the same mechanism as
        within a turn (the record of ``harness.context``, user rulings 2026-11-19/20), with its
        task not kept. A turn of at least the cold-cache floor (``compaction_cold_min_tokens``) is
        read by a fork of the seat's own model over that turn's conversation, with the tools its
        last call declared refused; a smaller one is compacted by code alone. No earlier assistant
        turn is replayed, so no earlier thinking is sent, on any provider. Empty — a fresh seed —
        with no ledger to read, no earlier turn, or a ledger that does not rebuild (recorded at
        level 1).

        The mechanism is the harness's (``harness.context.history_seed``); the ledger read of the
        earlier turns is this role's (``compaction.earlier_turns``).
        """
        from auto_research.agents import compaction
        from auto_research.harness import context

        return await context.history_seed(
            compaction.context_host(self), prompt=self.prompt,
            earlier=await compaction.earlier_turns(self),
        )

    def _task_figures(
        self, figures: Sequence[FigureRef], *, continued: bool
    ) -> tuple[list[FigureRef], list[dict[str, str | None]]]:
        """``(figures to attach to this turn's task, the rest named by handle)`` (R7).

        Each figure once, by hash. A continued session (``continued``: the seed came from the
        ledger) attaches only figures it has not carried before, the earlier ones named in its
        transcript. The set is then bounded like a boundary's (``images.keep_newest``, one set per
        figure): all while they fit 40k image tokens, else the newest within 20k; every figure left
        out is named by its receipt handle, which ``view_receipt`` opens.
        """
        from auto_research.agents import images as image_budget
        from auto_research.agents.history import figure_entries

        shown = getattr(self, "_session_figures", None) if continued else None
        seen: set[str] = set(shown or ())
        fresh: list[FigureRef] = []
        for figure in figures:
            if figure.sha256 not in seen:
                seen.add(figure.sha256)
                fresh.append(figure)
        kept = image_budget.keep_newest([[f] for f in fresh])
        kept_ids = {id(f) for f in kept}
        left = [f for f in fresh if id(f) not in kept_ids]
        named = [
            {"handle": entry["handle"], "caption": entry["ref"].get("caption")}
            for entry in figure_entries(left, self.receipts)
        ]
        return kept, named

    # ── a turn ──────────────────────────────────────────────────────────────────────────────

    def seed(self, history: list | None, payload: Mapping[str, Any]) -> list:
        """A fresh turn's opening: the earlier turns (``history``) or the system prompt, then the
        task as one user message."""
        from auto_research.agents.roles import _payload_text

        return [
            *(history or [ModelMessage(role="system", content=self.prompt)]),
            ModelMessage(role="user", content=_payload_text(payload)),
        ]

    def read_only_source(self, **turn: Any) -> Any:
        """This turn's read-only tools: the configured ``ReadOnlyToolProvider`` (``tools``) built
        again with the definition's sets (``papers``: ``text_search``; ``web``; ``catalog``) and
        the turn's fields (``report_workspace``, ``cycle``, ``extra_tools``), minting under the
        unit's store and source. The configured provider is never changed."""
        definition = self.definition
        return self.tools.for_turn(
            include_text_search="papers" in definition.tool_sets,
            include_open_paper=False,
            web=("web" in definition.tool_sets),
            catalog=("catalog" in definition.tool_sets),
            receipts=self.receipts,
            receipt_source=self.source,
            **turn,
        )

    def execution_source(self, **turn: Any) -> Any:
        """This turn's execution tools: a ``SandboxToolProvider`` over the unit's registry and
        sandbox, in its work folder, with the web tools when the definition grants ``web``, minting
        under the unit's store and source; ``turn`` holds the turn's fields (``figure_sink``,
        ``report_workspace``). Its reads and input hashing go through the unit's opener
        (``unit.opener``, set at its wiring)."""
        from auto_research.agents import roles

        return roles.SandboxToolProvider(
            self.registry, self.sandbox, cwd=self.report_dir, opener=getattr(self, "opener", None),
            web_source=roles.WebSource() if "web" in self.definition.tool_sets else None,
            receipts=self.receipts,
            receipt_source=self.source if self.receipts is not None else None,
            store_records=self.store_records,
            **turn,
        )

    def free_tools(self) -> frozenset[str]:
        """The tools that cost the unit no budget: the report tools, free on every graph loop
        (ruling 2026-09-15: refining a report is not evidence gathering, and a refused ``turn_end``
        must not cost a grace round), and with the coding pipeline its drive tools, bounded by the
        session's own submit and debate caps, and the wait (a short timeout is raised to the
        configured floor, so the absolute ceiling bounds it). The absolute ceiling bounds them all."""
        from auto_research.agents.react import RESPOND_TO_REVIEW_TOOL, SUBMIT_TOOL, WAIT_FOR_REPLY_TOOL
        from auto_research.guard.report import REPORT_TOOLS

        pipeline = {SUBMIT_TOOL, RESPOND_TO_REVIEW_TOOL, WAIT_FOR_REPLY_TOOL}
        return frozenset(REPORT_TOOLS | (pipeline if self.definition.coding_pipeline else set()))

    def validate(self, checks: UnitTurn) -> list[str]:
        """The turn's problems: each of the definition's validators in order, concatenated."""
        from auto_research.units.definitions import VALIDATORS

        return [problem for name in self.definition.validators
                for problem in VALIDATORS[name].call(checks)]

    def granted_tools(self, source: Any) -> frozenset[str]:
        """Every tool name the definition grants this unit: the report and channel tools, its sets'
        tools, its backend's, the coding pipeline's, and with toolkits the tools ``source``'s
        registry declares, but another declared toolkit's."""
        from auto_research.agents.react import CHANNEL_TOOLS, WAIT_FOR_REPLY_TOOL
        from auto_research.guard.report import REPORT_TOOLS
        from auto_research.units.definitions import CODING_PIPELINE_TOOLS, EXECUTION_TOOLS, TOOL_SETS

        definition = self.definition
        granted = set(REPORT_TOOLS) | set(CHANNEL_TOOLS)
        for name in definition.tool_sets:
            granted |= set(TOOL_SETS[name])
        if definition.execution:
            granted |= set(EXECUTION_TOOLS)
        if definition.coding_pipeline:
            granted |= {*CODING_PIPELINE_TOOLS, WAIT_FOR_REPLY_TOOL}
        registry = getattr(source, "registry", None)
        if definition.toolkits and registry is not None:
            # Every tool but another declared toolkit's (`toolkit_contract.owner`: the declared
            # toolkit a tool's key names): the toolkits the definition names, the backend's MCP
            # tools, and a name no declared toolkit owns (which grounds nothing, §9.3.3).
            from auto_research.toolkit_contract import owner

            for name in (d.get("name") for d in registry.tool_definitions()):
                kind = registry.kind_for_function(name)
                if registry.is_mcp(kind) or owner(kind) in (None, *definition.toolkits):
                    granted.add(name)
        return frozenset(granted)

    def check_granted(self, source: Any) -> None:
        """A wiring fault, raised before any model call: ``source`` declares a tool its unit's
        definition does not grant."""
        declared = [d.get("name") for d in source.tool_definitions()]
        stray = sorted(set(declared) - self.granted_tools(source))
        if stray:
            raise RuntimeError(
                f"{self.agent_key or self.role}: the turn's tools declare {', '.join(stray)}, which "
                f"its definition ({self.definition_name}) does not grant"
            )

    async def run_turn(self, task: TurnTask) -> TurnEnd:
        """Run one fresh turn: the loop over ``task.source`` with the report tools and the channel,
        its caps, free and terminal tools and validator chain from the definition; the only exit is
        an accepted ``turn_end`` (§2b), else the budget's honest failure is raised."""
        from auto_research.agents import roles
        from auto_research.agents.react import TURN_END_TOOL
        from auto_research.units.definitions import CAP_KEYS

        if self.seat is not None:
            # A seat reads its file at each fresh turn (§9.4): a change the runtime wrote takes effect
            # here; a file changed outside the runtime is refused (its hash is the recorded one).
            from auto_research.units.seats import read_seat

            self.seat = read_seat(self.seat.path, sha256=self.seat.sha256)
            self.definition = self.seat.definition
        definition = self.definition
        self.check_granted(task.source)
        outcome = TurnOutcome()
        options: dict[str, Any] = {}
        if task.share_messages:
            options["share_messages"] = True
        if task.turn_id is not None:
            options["turn_id"] = task.turn_id
        messages, figures, documents = await self._react(
            seed_messages=task.messages,
            tools=task.source,
            outcome=outcome,
            action=task.action,
            cap=CAP_KEYS[definition.caps.react_loop](),
            images=task.images,
            free_tools=self.free_tools(),
            absolute_cap=roles._react_loop_absolute_cap(),
            require_terminal=True,
            terminal_tools=frozenset({TURN_END_TOOL}),
            task_receipt=task.task_receipt,
            history_base=task.base,
            validator=lambda: self.validate(task.checks),
            **options,
        )
        return TurnEnd(filed=outcome.filed_form is not None, messages=messages, figures=figures,
                       documents=documents, outcome=outcome)
