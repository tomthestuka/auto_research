"""The freeze suite's driver: the only role-aware code in ``tests/invariants`` (Phase 3 step 0; rewritten
at step 6a row S, when the four roles became seats of one topology).

A :class:`Run` launches a topology the way ``graph.runtime.run_research`` launches one, on the minimal
fixture toolkit (``tests/fixtures/toolkit.py``) configured through ``AUTO_RESEARCH_CONFIG_DIR``, in a
runtime dir of its own: the run's launch step (``RunLaunch``: contract and stores bound), the
preflight's database step, the environment reconcile and stamp, the cost meter and drift alert, and
every seat built and wired by ``graph.runtime.wire_seats`` (its class by its definition, its seat file,
``units.wiring.wire_unit``, the spawn registry). The topology is the default one (the reviewer, the root
holding the human edge; the librarian and the coordinating analyst ``analyst_lead`` under it, the latter
with its edits and brief) with ``workers=`` working analyst seats under the coordinator
(``analyst_worker_<i>``, the human's spawns: user ruling 1). :meth:`Run.turn` runs one turn of a seat
kind through the entry production runs it through:

=========  ==========================================================================================
role       entry point
=========  ==========================================================================================
reviewer   the router's root turn (``graph.router.Router.turn``: ``ReviewerAgent.route_turn``, ``route@<n>``)
librarian  the reviewer's ``rebrief`` of ``librarian_io`` (``units.spawn.Spawner.rebrief``, ``brief/<n>``)
lead       the reviewer's ``rebrief`` of ``analyst_lead``
worker     the coordinator's ``rebrief`` of ``analyst_worker_<seat>`` (an executing analyst)
=========  ==========================================================================================

A child's turn runs in its own life task, as production runs it; the driver awaits its delivery
(``spawn.report``) with the child's parent held in its turn (``RunControl.set_live``), as a parent
reaching its children inside its own turn is (user ruling 2), so the delivered report waits in the
parent's inbox for its next turn instead of resuming its kept one.

What is faked lies outside the code under test: the model's provider network (a configuration naming
one stand-in member per seat, ``models.yaml``, whose provider adapter answers each member from its
:class:`ScriptedProvider` by the member's name, so a real ``ModelHandle``, the sanitiser, the retry and
every loop run for real; the run's overseer, which every run holds (row ON), approves every spawn,
:func:`approving_overseer`), the literature sources' search network, the web network (``WebSource.search``
/ ``WebSource.fetch``, for every seat), the PDF download (``sources.downloads.download_pdf``) and the
store's records (``tests.fixtures.store_records``). The working analysts' tools run in production's
jailed REPL on the fixture toolkit. The configuration sets the provider retry cooldowns to zero (timing
only), and lifts ``max_briefs`` and the restart intensity, so a clause's turns are never refused by a
cap no clause tests (a test that does sets its own). Every run authenticates with stand-in provider
keys in a key pool of its own (W4).

Two options add what ``run_research`` adds:

- ``human=``: the person at the human channel (:class:`ScriptedHuman`), wired as ``run_research``
  wires a ``human_handler``: the quick channel (``units.wiring.join_channel``), the analysts and the
  root's attended flag. A seat's ``message(to="human")`` reaches it through the real ``SeatRouter``;
  the reply comes back as a nudge, and its files are minted by ``mint_reply_attachments``.
- ``pipeline=True``: the coding pipeline the coordinator holds (or ``holder=``'s seat). A
  ``models.yaml`` names stand-in members (the launch's decorrelation and harness checks run on it);
  production's chain builds each link's ``AuthoringSession``, the real ``run_gate`` judges it (its tests
  run in the jail), the real review hook builds the co-lead from the registry, and ``approve_edit``
  commits and mints the ``commit`` receipt. Faked: the author process (the Claude SDK client,
  ``coder=`` edits), the co-lead's provider network and the holder's link-record fork (``colead=``,
  ``compactor=`` scripts).

**Two legs** (Phase 3 step 3, row OR; rulings R5, R7): ``leg=`` (default :data:`LEG`, which
``conftest.leg`` sets per test) is the agent runtime the seats run on. :data:`OWN_LEG`
(``auto_research``): our own loop, the door in-process. :data:`SESSION_LEG` (``scripted``): each seat's
member names the runtime ``scripted`` (registered in ``units.runtime.RUNTIMES`` for the run's lifetime
only, :func:`session_runtime`), so production's ``driver_for`` gives the seat a ``SessionDriver``. A unit
granted the coding pipeline runs on our own loop on both legs (:func:`on_own_loop`: the coordinator), so
the session leg skips a lead-only clause and every ``pipeline=True`` run (:data:`DUPLICATE_ON_SESSION`).

:meth:`Run.resume` delivers a text to a seat whose turn filed, as the channel delivers it, and returns
the resumed turn's observables; its ``report`` is read back from the record production keeps
(:meth:`Run.report_file`), never remembered by the driver.

:meth:`Run.stop` (row S6 of the subtree-stop plan) briefs a child seat as :meth:`Run.turn` does, its
model stalled on :data:`HOLD`, and has its parent stop it through production's stop
(``units.spawn.Spawner.stop``, the ``stop`` tool's entry): first unconfirmed (the warning), then
confirmed. It returns :class:`Stopped`: the stopped turn, read as :meth:`Run.turn` reads one, and the
stop's answers and the units it ended, from production's records.

Role-neutral access a clause test uses instead of naming a role's internals:

- :attr:`TurnResult.outcome` (:class:`Outcome`): filed or not, what raised, the failure the unit
  recorded on the ledger, and what its parent receives from the turn;
- :meth:`Run.harness_calls` / :meth:`Run.harness_call` (:class:`HarnessCall`): a role's harness
  tools that mint navigation receipts, with minimal arguments, receipt letter and producer;
- ``workers=2`` and :meth:`Run.peer_result`: a second working analyst's real toolkit result;
- :data:`TRUSTED_BRANCH`, ``Run.trusted_tip``, :meth:`Run.branch_tips`: the toolkit's trusted branch;
  :meth:`Run.coder_tree`: the open coding link's own worktree (row K2), where its coder writes;
- :func:`run_chain` (:class:`Chain`): one coding link end to end; ``conftest.approved_chain`` shares
  the approved one across tests; ``colead_members=`` (``Run``'s ``pipeline_colead=``) sets the
  co-lead group's vendors;
- :meth:`Run.consume` (:class:`Handoff`): a turn's outcome handed to its parent (a child's report or
  the runtime's record of its failure, in the parent's inbox), or to the human (the root's report), or
  the run ending instead;
- ``Run.turn(..., brief=)``: the brief a child's parent hands it (minted as its input receipt);
- :meth:`Run.ledger_events`, :meth:`Run.inbox_of` (:class:`Text`; ``"human"``: queries and
  notices), :meth:`Run.colead_calls`, :meth:`Run.coder_briefs`, :attr:`Run.root`,
  :meth:`Run.workdir`: what the run recorded, what its actors were sent, and where they work;
- :meth:`TurnResult.results_named`, :meth:`~TurnResult.declared`, :meth:`~TurnResult.sent_after`,
  :meth:`~TurnResult.sent_with`: a tool result or a model call found by what it holds; the event
  helpers (:meth:`~TurnResult.grace_opened`, ``grace_exhausted``, ``nudges``, ``silent_turns``,
  ``commits``, ``tree_resets``);
- production's words and event names, written once (:data:`NOT_RUN`, :data:`NOT_CITABLE`, ...,
  :data:`COMMIT_EVENT`), and :func:`is_evidence` (production's predicate, run-wide);
- reach probes that write nothing: :meth:`Run.repl_writable` (a working analyst's REPL),
  :func:`writability_probe` / :func:`probed_writable` (its shell), and
  :func:`tree_snapshot` / :func:`tree_changes` (the repository and the analysis environment);
- ``shapes=True``: the run's toolkit copy gains :data:`FAILING_PRODUCT_TOOL` and
  :data:`MISDECLARED_FIGURE_TOOL`, whose returns the runtime corrects;
- the working analyst's data tool is handed one pinned store record (:data:`STORE_RECORD`, the ``src``
  argument of the run's ``band_pa_summary``), which the stand-in for the store's records
  (``tests.fixtures.store_records``) records as the call's read, as production records a store with no
  read record, so a value it returns is evidence whose chain reaches the store (the lineage job, value
  boxes row 6); a run with the coding pipeline keeps a tree with no store tool;
- ``ScriptedHuman(optional=True)``: replies the run may leave unused;
- :data:`ModelCallFailed`, :data:`ReactBudgetExhausted`: the production exceptions, re-exported.

A script is a list with one item per model call. An item is:

- ``(tool, arguments)``: one tool call; a list of such pairs: one model turn's batch of calls;
- a ``str``: a prose turn (``stop="end_turn"``);
- :data:`STOP`: the model stops (``stop="refusal"``), a provider's own way to end a turn with no call;
- a ``ModelResponse``: returned as it is (a truncation, an empty turn, ...);
- an exception instance: raised by the provider, as the network would;
- a callable ``item(sent: Sent)``: returns one of the above, chosen from what this call was sent, or
  an awaitable of one (a control action sent while the model call runs, :meth:`Run.command`);
- :data:`HOLD`: a stalled vendor, a model call that never returns (a stop or the run's end cancels it).

A script is exact: a model call past its end, a malformed item, a callable item that raises, or an
item left unused when the turn ends raises :class:`ScriptError`, which no containment in the code
under test catches, so a test's own mistake never reads as the unit's failure.

Observables are the :class:`TurnResult` fields a clause test asserts on: ``report``, ``error``,
``run_failure``, ``events``, ``receipts``, ``tool_results``, ``sent``. ``returned`` (the entry's own
return value, the filed report) is the driver's; only ``test_drivers.py`` reads it.

**What parity means after row S** (said precisely): every clause of CLAUDE.md §9.3 holds per seat kind
through production's entry points as the table above names them. It no longer means: identical ledgers
or event names, round counts, the workers' members by index, peers' reports, tool summaries and figures
attached automatically, the rerun after a commit, ``rework`` and ``needs_human``, per-team pass budgets,
the reviewer's ``arrived``, or a follow-up handed to the librarian as text only (every turn now answers a
minted brief).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import itertools
import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest import mock

# The production exceptions a clause test names, re-exported here so step 1 moves only this import:
# a model call that raised (contained, the unit's honest failure) and an exhausted budget (never caught).
from auto_research.agents.roles import ModelCallFailed, ReactBudgetExhausted  # noqa: F401
from auto_research.models.types import ModelResponse, RoleModelConfig, ToolCall
from tests.fixtures import store_records
# The oracle's doubles live with every other double (row T1, 2026-12-01), named here as before.
from tests.doubles import ScriptedCoderClient as _ScriptedCoderClient  # noqa: F401
from tests.doubles import ScriptedHuman, ScriptedProvider  # noqa: F401
from tests.doubles import UnscriptedProvider as _Unscripted

#: The four seat kinds the freeze drives.
ROLES = ("reviewer", "librarian", "worker", "lead")
#: Each seat kind's instance in the drivers' topology (a worker's: :func:`worker_name`), and the seat
#: that briefs it.
SEAT_NAMES = {"reviewer": "reviewer", "librarian": "librarian_io", "lead": "analyst_lead"}
PARENT_OF = {"librarian": "reviewer", "lead": "reviewer", "worker": "analyst_lead"}


def worker_name(seat: int) -> str:
    """Working analyst seat ``seat``'s instance."""
    return f"analyst_worker_{seat}"


#: Each seat's stand-in member in the run's ``models.yaml``: ``(model role, member name)``; a worker
#: seat ``i``'s member is ``worker_<i>`` of ``analyst``.
SEAT_MEMBERS = {"reviewer": ("reviewer", "reviewer"), "librarian": ("librarian_io", "librarian"),
                "lead": ("analyst", "lead")}

# ── the legs: the agent runtime a seat's turns run on (Phase 3 step 3, row OR) ────────────────
#: Our own loop (``units.runtime.LoopDriver``): the door in-process.
OWN_LEG = "auto_research"
#: The session leg: the scripted agent runtime (``tests.runtimes.ScriptedRuntime``), its own loop
#: asking the seat's model handle for each request and calling the real door, driven by
#: production's ``SessionDriver``. Registered for a run's lifetime only, under this name, which no
#: production member names (``models.types.HarnessName``).
SESSION_LEG = "scripted"
#: The vendor of the coding pipeline holder's stand-in member (row K6): neither the coder's
#: (``anthropic``, the scripted Claude client) nor the co-lead's (``openai``).
HOLDER_VENDOR = "deepseek"
LEGS = (OWN_LEG, SESSION_LEG)
#: The runtime factory the session leg registers (``units.runtime.RUNTIMES``): :func:`session_runtime`.
SESSION_FACTORY = "tests.invariants.drivers:session_runtime"
#: The leg a :class:`Run` opens on unless it names one (``conftest.leg`` sets it per test).
LEG = OWN_LEG


#: Why a clause run on the session leg is skipped: every seat it turns runs on our own loop there
#: too, so it is the ``auto_research`` leg's run again (the lead, and the coding pipeline it holds).
DUPLICATE_ON_SESSION = (
    "a unit holding the coding pipeline runs on auto_research on every leg until row K10 "
    "(units.runtime.driver_for, the pipeline's own rule): this run is the auto_research leg's, run there")


def session_runtime(unit: Any) -> Any:
    """The session leg's runtime for ``unit`` (``SessionDriver``'s factory): the scripted agent
    runtime, with no basic tool of its own (no clause script calls one), so a name the door does not
    serve is answered as an SDK answers a tool it does not have (``tests.runtimes.NO_SUCH_NATIVE``)."""
    from tests.doubles import ScriptedRuntime

    return ScriptedRuntime(unit, native_tools=())


def on_own_loop(role: str) -> bool:
    """Whether ``role``'s seat runs on our own loop whatever the leg: a unit granted the coding
    pipeline runs on ``auto_research`` until row K10 (``units.runtime.driver_for``; launch refuses its
    member naming another runtime, ``check_coder_harness_supported``). In a run without the pipeline no
    seat holds the grant (:meth:`Run._topology`), and a run with it is skipped on the session leg
    (:data:`DUPLICATE_ON_SESSION`), so no seat kind is on our own loop on both legs."""
    _check(role)
    return False

#: The toolkit repository's trusted branch: the one a human merges into, which the runtime never
#: names. Every run's fixture toolkit holds it at the authoring branch's base (master-blindness, §9.3.6).
TRUSTED_BRANCH = "main"

#: The request every turn serves unless a test names another. No digits, so nothing in it is a number.
QUESTION = "Tabulate the band ratios of the reduced product and state what they show."
#: A claim with no number in it: a report holding only this needs no citation.
CLAIM = "The band ratios are tabulated for every row of the product."
#: The paper the literature source serves: its search hit title and identifier.
PAPER_TITLE = "Band ratios of reduced products"
PAPER_ARXIV = "2101.00001"
#: The page the web network serves for any address.
WEB_PAGE = "# A page\nThe page describes how band ratios are tabulated.\n"

# ── production's words and ledger events a clause test matches ──────────────────────────────
# One place for step 1 to update. Production states each phrase inline in an f-string (none is a
# module constant), so each is written here once, with the site it is taken from.

#: A call placed after an accepted ``turn_end`` in the same batch (``guard/exit.py``, ``SameBatchRefusal``:
#: "``<tool>`` was not run: your turn already ended with an accepted ``<terminal>``").
NOT_RUN = "was not run: your turn already ended with an accepted"
#: A cited handle that names no receipt in the citer's reach (``provenance/bindings.py``, ``entry``).
#: The report's figure and table checks (``report/``) use the same words, so a clause matches it after
#: "cites <handle>, ".
NOT_CITABLE = "which is not a receipt you can cite"
#: A cited receipt that is a record of where a role looked (``provenance/bindings.py``, ``entry``),
#: after "cites <handle>, <what it is>:" (:attr:`HarnessCall.named`).
NOT_EVIDENCE = "it shows where to look, not evidence"
#: The lineage job's refusal of an evidence value whose chain reaches no store object (value boxes row 6).
NO_STORE_END = "its chain reaches no store object"
#: A place written after a quote of a receipt that is no paper (``provenance/bindings.py``).
LOCATOR_NOT_PAPER = "Only a paper takes a place there"
#: A paper attribution with no place in the paper (``provenance/bindings.py``).
PAPER_UNPLACED = "without saying where in it the value is"
#: A submission the CI pipeline failed (``agents/react.py``, ``_submit_now``).
CI_FAILED = "CI PIPELINE FAILED"
#: A submission the co-lead's review rejected (``agents/react.py``, ``_submit_now``).
REVIEW_REJECTED = "REVIEW REJECTED"
#: A commit refused after the gate and the review passed (``agents/react.py``, ``_commit_and_advance``).
NOT_COMMITTED = "Not committed:"
#: A ``$ref`` to a receipt flagged failed (``provenance/refs.py``, ``RefError``).
FLAGGED_FAILED = "is flagged failed"
#: An argument a tool's manifest does not declare (``provenance/inputs.py``).
UNDECLARED_ARGUMENT = "is not one this tool takes"
#: Media a model is not sent (``models/sanitise.py``, ``models/providers/_media.py``).
WITHHELD = "[withheld]"
#: A figure the tool declared with a hash its file does not have (``provenance/capture.py``,
#: ``receipt_call``): minted with the file's own hash, and the model told.
FIGURE_HASH_OVERRIDDEN = "the tool declared a hash that does not match the file"
#: A declared figure or product whose file is absent (``provenance/capture.py``, ``_product_problem``):
#: not minted, and the model told.
FILE_ABSENT = "is not a file when the call returns"

#: The producer of a commit receipt (``guard/receipts.py``, ``mint_commit``, B23).
APPROVE_EDIT = "approve_edit"
#: The producer of a locked tool brief's receipt (``guard/receipts.py``, ``TOOLSPEC_PRODUCER``, B23).
TOOLSPEC = "toolspec"
#: How a refusal names a locked tool brief and a dispatched task brief (``provenance/store.py``,
#: ``NOT_EVIDENCE_NAMES``), after "cites <handle>, ".
TOOL_BRIEF = "a tool brief"
TASK_BRIEF = "a task brief"
#: A submission whose changeset or brief moved after the gate or the review judged it
#: (``sandbox/merge_flow.py``, ``approve_edit``'s guards).
CHANGED_AFTER = "changed after"

#: Ledger event names, by suffix ``<role>.<action>.<suffix>`` (``agents/roles.py``) or whole.
GRACE_OPENED = ".grace_opened"
GRACE_EXHAUSTED = ".grace_exhausted"
SILENT_TURN = ".silent_turn"
NUDGE = ".nudge"
MODEL_CALL_FAILED = ".model_call_failed"
NO_REPORT = ".no_report"
FILED = ".filed"
#: The pipeline's commit and a reset of the toolkit's tree after an uncommitted link
#: (``sandbox/merge_flow.py``), whole names.
COMMIT_EVENT = "commit"
TREE_RESET_EVENT = "coder.tree_reset"

#: The reduced product the worker's toolkit tools read (synthetic rows, marked as such).
_PRODUCT_CSV = (
    "# produced_by=invariant_freeze\nobsid,low_counts,high_counts,pa_deg,pa_err_deg\n"
    "synth260817-4d1f7a,400.0,900.0,20.0,2.0\nsynth260817-9c3b02,500.0,700.0,26.0,3.0\n"
)

#: The configuration a run sets unless a test sets otherwise: retries run for real, without waiting.
#: ``compaction_cold_min_tokens``: the turn-boundary compaction forks only a turn at least this large
#: (production's value, ``orchestration.yaml``, is unchanged). Scripted turns sat a few hundred tokens
#: under production's 20,000, so any growth of the tools every seat declares (row K6's spawn grant)
#: flipped a code-only compaction into a fork, two model calls no cell scripts; the floor here keeps
#: them headroom. No cell needs a turn-boundary fork; one that does sets its own config.
#: ``human_response_timeout_s``: a query past the human's script is a channel failure the run's human edge
#: answers on for the rest of this window (row T1, ruling 7); a short one fails the turn in seconds, not the
#: configured window (row T4, main's ruling 2). No cell waits on a person longer.
_DEFAULT_CONFIG = {"provider_retry_base_cooldown_s": 0, "provider_retry_max_cooldown_s": 0,
                   "compaction_cold_min_tokens": 30_000, "max_briefs": 100,
                   "restart_intensity": {"failures": 100, "window": 100}, "human_response_timeout_s": 5,
                   "tool_author_stage_retries": {"retries": 2, "wait_s": 0}}

#: The tool the coding pipeline's scripted coder adds to ``demo_utils`` (:func:`coder_edit`), and the
#: store record a request for it names as validation data (``{store, bucket, key, version_id}``).
NEW_TOOL = "band_totals"
VALIDATION_RECORD = {"store": "db", "bucket": "demo", "key": "counts/s1/1a2b3c4d/rows.csv", "version_id": "v1"}
#: The record the worker's data tool reads (``evidence_steps``): the object its product's rows were
#: reduced from, held by the stand-in for the store's records with :data:`VALIDATION_RECORD`.
STORE_RECORD: dict[str, str] = dict(store_records.RECORD)

_NEW_TOOL_LIB = '''\
"""Total counts per band over a reduced product CSV."""

from pathlib import Path

from demo_utils.lib.demo_help import read_band_rows


def band_totals(csv_path, out_dir):
    """Total low and high counts, written to ``<out_dir>/band_totals.csv`` and declared as a product."""
    rows = read_band_rows(csv_path)
    low = sum(r["low_counts"] for r in rows)
    high = sum(r["%s"] for r in rows)
    table = Path(out_dir) / "band_totals.csv"
    table.write_text(f"band,counts\\nlow,{low!r}\\nhigh,{high!r}\\n", encoding="utf-8")
    return {"stdout": f"low={low!r} high={high!r}",
            "products": [{"path": str(table), "caption": "Total counts per band"}]}
'''

_NEW_TOOL_ENTRY = '''\
    "%s.demo_utils.band_totals": {
        "module": "demo_utils.lib.demo_totals",
        "fn": "band_totals",
        "description": "Total counts per band of a reduced product CSV, as a table.",
        "args_schema": {
            "type": "object",
            "properties": {
                "csv_path": {"kind": "path", "type": "string", "description": "Path of the product CSV."},
                "out_dir": {"kind": "output", "shape": "folder", "type": "string",
                            "description": "Folder the table is written to."},
            },
            "required": ["csv_path", "out_dir"],
        },
        "returns": {"$stdout": "measured", "$products": "measured"},
    },
'''

_NEW_TOOL_TEST = '''\
"""Checks for the band totals, on a marked synthetic product."""

from demo_utils.lib.demo_totals import band_totals
from demo_utils.tests.test_demo_summary import write_csv


def test_band_totals_sum_each_band(tmp_path):
    (tmp_path / "out").mkdir()
    out = band_totals(write_csv(tmp_path / "product.csv"), str(tmp_path / "out"))
    assert out["stdout"] == "low=1200.0 high=1900.0"
'''

#: The provider-key variables a run replaces with stand-ins (W4): each rotating provider's primary
#: and fallback, so a scripted key-scoped error rotates or retires only the run's own stand-ins.
_STAND_IN_KEYS = {
    name: f"freeze-{name.lower()}"
    for provider in ("ANTHROPIC", "OPENAI")
    for name in (f"{provider}_API_KEY", f"{provider}_API_KEY_FALLBACK")
}


# ── the model: a provider adapter answering from a script ───────────────────────────────────


class ScriptError(BaseException):
    """The test's script, not the unit, went wrong. A ``BaseException``, so the model-call
    containment (which takes every ``Exception``) passes it on to the test."""


#: A script item: the model stops with no call (``stop="refusal"``).
STOP = "<stop>"


async def _stalled(sent: Any) -> Any:
    """A model call the vendor never answers: the call waits until it is cancelled."""
    await asyncio.Event().wait()


#: A script item: a stalled vendor, whose call never returns; only a cancel (a stop, the run's end)
#: ends it (:meth:`Run.stop`).
HOLD = _stalled


@dataclass
class Sent:
    """What one model call was sent, as the provider adapter received it."""

    messages: list[Any]
    """The conversation (``ModelMessage`` / ``ModelResponse`` / ``ToolResultMessage``), after the
    model-input sanitiser."""
    tools: list[str]
    """The names of the tools declared on the call."""
    tool_choice: str
    images: list[Any]
    documents: list[Any]
    definitions: list[dict] = field(default_factory=list)
    """The tool definitions declared on the call, whole, as the provider adapter received them."""
    schema: Any = None
    """The structured output asked for on the call (a Pydantic class), or ``None``."""

    def text(self) -> str:
        """Everything the model could read on this call, the system prompt included."""
        system = [m.content for m in self.messages
                  if getattr(m, "role", None) == "system" and isinstance(m.content, str)]
        return "\n".join([*system, self.user_text()])

    def user_text(self) -> str:
        """What this run put before the model: every user message (task payloads, nudges) and
        every tool result, without the system prompt (whose examples name handles of no run)."""
        parts: list[str] = []
        for message in self.messages:
            content = getattr(message, "content", None)
            if getattr(message, "role", None) == "user" and isinstance(content, str):
                parts.append(content)
        return "\n".join([*parts, self.results_text()])

    def results_text(self) -> str:
        """The text of every tool result on the conversation, as the model reads it."""
        return "\n".join(str(getattr(result, "content", "")) for message in self.messages
                         for result in getattr(message, "results", None) or ())

    def result_names(self) -> list[str]:
        """The tool each result on the conversation answered, in order."""
        return [getattr(result, "name", "") for message in self.messages
                for result in getattr(message, "results", None) or ()]



class ResumedTurnFailed(Exception):
    """A resumed turn's failure as the channel recorded it (``channel.resume.error``): the router
    keeps a resumed turn's error as the sender's news, so the ledger's ``repr`` is what remains."""


class ActorScriptFailed(RuntimeError):
    """What a faked actor production calls from a background task (the human, the author process)
    raises when its script fails: an ordinary error, so production reports the failure at once (a
    channel fault, a stopped coder); the turn then raises the :class:`ScriptError` it recorded."""


class _Network:
    """The provider network every member of the run's ``models.yaml`` reaches (``models.registry.provider_for``):
    each call answered by the :class:`ScriptedProvider` of the member it is made for, by the member's
    name; a member no script serves is the test's error."""

    def __init__(self, by_member: dict[str, Any]) -> None:
        self.by_member = by_member

    async def call(self, messages, config, **kwargs: Any) -> ModelResponse:
        target = self.by_member.get(getattr(config, "name", None))
        if target is None:
            raise ScriptError(f"member {getattr(config, 'name', None)!r} ({getattr(config, 'provider', None)}) "
                              "was called, and no script serves it in this run")
        return await target.call(messages, config, **kwargs)


#: The overseer's verdict in a scripted run that does not test the overseer (row ON): the spawn goes.
OVERSEER_APPROVES = "# approved\ntrue\n# reasons\nOne finishable task no unit covers.\n"


def approving_overseer(reviews: int = 20) -> ScriptedProvider:
    """The overseer's provider network for a scripted run (row ON: every run holds the overseer, user
    ruling 2026-12-05): each of ``reviews`` reviews files :data:`OVERSEER_APPROVES` through its own
    ``turn_end``, so a spawn the run's rules let go goes, as before row ON. ``reviews`` defaults to the
    run's ``max_agents``: no run hands out more."""
    net = ScriptedProvider()
    net.load([item for _ in range(reviews) for item in (
        ("write_report", {"content": OVERSEER_APPROVES}), ("turn_end", {"summary": "approved"}))])
    return net



# ── the person at the human channel ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class Reply:
    """One answer of the human: its text and the files sent with it (``{file name: bytes or text}``)."""

    text: str
    files: dict[str, bytes | str] | None = None



# ── the coder's author process ───────────────────────────────────────────────────────────


class _CoderScript:
    """The author process's turns, one item per turn the session drives: a ``{path: text}`` edit of
    the working tree (``None`` deletes a file), or a callable ``item(message, worktree)`` returning one.
    A script error is recorded in ``errors``; production meets :class:`ActorScriptFailed` (its drive
    runs in a background task) and the turn raises the :class:`ScriptError`."""

    def __init__(self) -> None:
        self.script: list[Any] = []
        self.briefs: list[str] = []  # every message the author process was sent, in order
        self.errors: list[ScriptError] = []

    def load(self, script: Sequence[Any]) -> None:
        if isinstance(script, (str, bytes, dict)) or not isinstance(script, Sequence):
            raise ScriptError(f"a coder script is a list of edits, not {type(script).__name__}")
        self.script = list(script)

    def next_edit(self, message: str, worktree: Path) -> dict[str, str | None]:
        n = len(self.briefs)
        try:
            if not self.script:
                raise ScriptError(f"coder turn {n} came past the end of the coder's script")
            item = self.script.pop(0)
            if callable(item):
                try:
                    item = item(message, worktree)
                except Exception as exc:  # noqa: BLE001 - the test's own callable
                    raise ScriptError(f"coder script item {n} raised {exc!r}") from exc
            if not isinstance(item, dict):
                raise ScriptError(f"coder script item {n} is not a {{path: text}} edit: {item!r}")
            return item
        except ScriptError as exc:
            self.errors.append(exc)
            raise ActorScriptFailed(str(exc)) from exc



def _answer(item: Any, n: int) -> ModelResponse:
    """One script item as the provider's answer to call ``n``."""
    if isinstance(item, BaseException):
        raise item
    if isinstance(item, ModelResponse):
        return item
    if item == STOP:
        return ModelResponse(content="", stop="refusal")
    if isinstance(item, str):
        return ModelResponse(content=item, stop="end_turn")
    batch = [item] if isinstance(item, tuple) else item
    if not isinstance(batch, list) or not batch or not all(
        isinstance(c, tuple) and len(c) == 2 and isinstance(c[0], str) and isinstance(c[1], dict)
        for c in batch
    ):
        raise ScriptError(f"script item for model call {n} is not a (tool, arguments) call or a "
                          f"batch of them: {item!r}")
    return ModelResponse(content="", stop="tool_use", tool_calls=[
        ToolCall(id=f"c{n}_{i}", name=name, arguments=dict(arguments))
        for i, (name, arguments) in enumerate(batch)
    ])


# ── what a turn shows ──────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ToolResultSeen:
    """One tool result the unit's loop answered, as the ledger records it."""

    name: str
    text: str
    is_error: bool
    call_id: str


@dataclass
class TurnResult:
    """The observables of one turn."""

    role: str
    unit: str
    """The unit's name: its channel address and ledger actor."""
    source: str
    """The ``<source>`` of the receipt handles the unit mints."""
    report: Any | None
    """The report the unit filed through an accepted terminal call, or ``None``."""
    error: BaseException | None
    """What ended the entry point by raising, or ``None``: its exception, or the run's failure when
    that failure cancelled the turn."""
    run_failure: BaseException | None
    """The run's failure (``RunControl.fatal``) as the turn ended: a seat's resumed turn that ended
    the run (ruling D6), or ``None``."""
    events: list[dict]
    """The ledger lines (``monitor.jsonl``) written during the turn, parsed."""
    receipts: Any
    """The run's receipt store (``provenance.ReceiptStore``)."""
    tool_results: list[ToolResultSeen]
    """Every tool result the unit's loop answered during the turn, in order."""
    sent: list[Sent]
    """What each model call of the turn was sent, in order."""
    returned: Any | None
    """What the role's entry point returned (``None`` when it raised); the driver's, see the module
    docstring."""

    outcome: "Outcome | None" = None
    """How the turn ended, role-neutrally (:class:`Outcome`)."""

    briefs: dict[str, Any] = field(default_factory=dict)
    """The briefs the turn filed beside its report (``Unit.filed_briefs``, CLAUDE.md §9.8), by id:
    what the graph or the debate hands on its edge."""

    @property
    def filed(self) -> bool:
        return self.report is not None

    def event_names(self) -> list[str]:
        return [e["event"] for e in self.events]

    def handles(self, letter: str) -> list[str]:
        """The unit's own receipt handles of kind ``letter`` (``r`` result, ``p`` paper, ...) its
        tool results named this turn, first seen first."""
        return handles_in("\n".join(r.text for r in self.tool_results), self.source, letter)

    # ── finding a tool result or a model call by what it holds ──

    def results_named(self, tool: str) -> list[ToolResultSeen]:
        """The tool results of the declared tool ``tool`` (its whole name), in order."""
        return [r for r in self.tool_results if r.name == tool]

    def declared(self, suffix: str) -> str:
        """The whole name of the one tool declared this turn whose name ends with ``suffix`` (a
        toolkit tool's name carries its toolkit and package)."""
        names = sorted({n for sent in self.sent for n in sent.tools if n.endswith(suffix)})
        if len(names) != 1:
            raise LookupError(f"{len(names)} declared tools end with {suffix!r}: {names}")
        return names[0]

    def sent_after(self, tool: str, nth: int = 0) -> Sent:
        """The first model call whose conversation holds the result of call ``nth`` (0-based) of
        ``tool``: the call on which the model first read that result."""
        for sent in self.sent:
            if sent.result_names().count(tool) > nth:
                return sent
        raise LookupError(f"no model call of the {self.role}'s turn read result {nth} of {tool!r}")

    def sent_with(self, text: str) -> Sent:
        """The first model call whose run-supplied text (:meth:`Sent.user_text`) holds ``text``."""
        for sent in self.sent:
            if text in sent.user_text():
                return sent
        raise LookupError(f"no model call of the {self.role}'s turn was sent {text!r}")

    # ── the unit's ledger events ──

    def unit_events(self, suffix: str) -> list[dict]:
        """The events this turn's unit recorded whose name ends with ``suffix``, in order."""
        return [e for e in self.events if e.get("actor") == self.unit and e["event"].endswith(suffix)]

    def grace_opened(self) -> list[dict]:
        return self.unit_events(GRACE_OPENED)

    def grace_exhausted(self) -> list[dict]:
        return self.unit_events(GRACE_EXHAUSTED)

    def nudges(self) -> list[dict]:
        """Each request to go on that the loop put to the model after a turn with no tool call."""
        return self.unit_events(NUDGE)

    def silent_turns(self) -> list[bool]:
        """For each model turn with no tool call, whether the loop went on (``continued``)."""
        return [bool(e["data"].get("continued")) for e in self.unit_events(SILENT_TURN)]

    def commits(self) -> list[dict]:
        """The data of each commit the coding pipeline recorded this turn (``tool``, ``commit_sha``,
        ``branch``, ``message``)."""
        return [e["data"] for e in self.events if e["event"] == COMMIT_EVENT]

    def tree_resets(self) -> list[dict]:
        """The data of each reset of the toolkit's tree after an uncommitted link (``patch``: the
        saved patch's path, or ``None``)."""
        return [e["data"] for e in self.events if e["event"] == TREE_RESET_EVENT]


#: Ledger events (by name suffix) with which a unit records that its turn ended without a filing.
_FAILURE_SUFFIXES = (NO_REPORT, GRACE_EXHAUSTED, MODEL_CALL_FAILED)
_RESUME_FAILURES = ("channel.resume.error", "channel.resume.exhausted")


@dataclass(frozen=True)
class Outcome:
    """How a turn ended, in terms every role shares (§2b: an unfiled turn files nothing and fails
    honestly). Step 1 keeps these fields; only how the driver reads them changes."""

    filed: bool
    """The unit filed its report through an accepted terminal call."""
    raised: BaseException | None
    """What ended the turn by raising (``TurnResult.error``)."""
    recorded: tuple[dict, ...]
    """The unit's own ledger events recording a failed end: no report filed, a grace window
    exhausted, a model call that failed, a resumed turn's error."""
    handed: Any | None
    """What the graph or the debate routes on from this turn: the filed report; a failure record
    the runtime wrote; or ``None``."""
    drafted: str = ""
    """Everything the unit's model wrote into its report tools this turn (their arguments)."""

    @property
    def failure_record(self) -> bool:
        """The turn filed nothing, recorded its failure on the ledger, and hands on a record of
        status ``failed`` holding no finding and no summary its model wrote: the runtime's own
        account, never the model's unfiled draft (§2b, F5)."""
        handed = self.handed
        if self.filed or handed is None or not self.recorded or getattr(handed, "status", None) != "failed":
            return False
        summary = getattr(handed, "summary", "") or ""
        return not getattr(handed, "findings", None) and bool(summary) and summary not in self.drafted

    @property
    def failed(self) -> bool:
        """The turn filed nothing and ended as a failure: it raised, or hands on nothing, or hands on
        a failure record. A turn that filed nothing and hands on anything else is a substitute.
        Whether the failure is *recorded* is ``recorded`` (a turn that hands on nothing may record
        nothing); a clause on recording asserts that field."""
        return not self.filed and (self.raised is not None or self.handed is None or self.failure_record)


@dataclass(frozen=True)
class Text:
    """One text a seat or the human was sent (:meth:`Run.inbox_of`)."""

    sender: str
    """The sending unit's name (a query's ``asked_by``; empty for a notice)."""
    text: str
    handles: tuple[str, ...] = ()
    kind: str = "message"
    """The channel's kind (``message``, ``reply``, ...), or ``query`` / ``notice`` for the human."""


@dataclass(frozen=True)
class Handoff:
    """Where a turn's outcome went (:meth:`Run.consume`)."""

    consumer: str | None
    """The role whose turn read it; ``"human"`` for a reviewer's report to the human (the graph's
    human node, no unit: ``turn`` is ``None``); ``None`` when the graph or the debate ends the run."""
    turn: TurnResult | None
    """That role's turn, or ``None``."""
    ended: BaseException | None
    """When the run ends instead: what the turn raised, which the graph lets end it (``None`` for a
    lead whose cycle returned no report, which the debate refuses to pass on)."""

    def shown(self) -> str:
        """What the consumer's model was sent first (:meth:`Sent.user_text`); empty when no one read it."""
        return self.turn.sent[0].user_text() if self.turn is not None and self.turn.sent else ""


@dataclass(frozen=True)
class Stopped:
    """A child seat's turn its parent stopped (:meth:`Run.stop`)."""

    turn: TurnResult
    """The stopped child's turn, read as :meth:`Run.turn` reads one (``filed``, its events, ``sent``)."""
    warning: str | None
    """The first stop call's answer when it was the warning (the child's subtree held open work, so
    production stopped nothing on it), else ``None``."""
    answer: str
    """The answer of the stop call that stopped the subtree (its checklist)."""
    stopped: list[str]
    """The instances the stop ended, from its ``unit.stop`` lines, leaf to root."""


def _outcome(filed: bool, error: BaseException | None, events: list[dict], unit: str,
             handed: Any | None) -> Outcome:
    from auto_research.agents.react import EDIT_REPORT_TOOL, WRITE_REPORT_TOOL

    recorded = tuple(e for e in events if e.get("actor") == unit and (
        e["event"].endswith(_FAILURE_SUFFIXES) or e["event"] in _RESUME_FAILURES))
    drafted = []
    for e in events:
        if e.get("actor") == unit and e["event"].endswith(".tool_call") and \
                e["data"].get("tool") in (WRITE_REPORT_TOOL, EDIT_REPORT_TOOL):
            try:
                drafted.extend(str(v) for v in json.loads(e["data"].get("args") or "{}").values())
            except ValueError:
                drafted.append(str(e["data"].get("args")))
    return Outcome(filed=filed, raised=error, recorded=recorded, handed=handed, drafted="\n".join(drafted))


def _accepted_terminal(results: Sequence[ToolResultSeen]) -> bool:
    """The unit's terminal call (``turn_end``) was accepted in this turn: the filing's own
    evidence, independent of what the entry point returns."""
    from auto_research.agents.react import TURN_END_TOOL

    return any(r.name == TURN_END_TOOL and not r.is_error for r in results)


@dataclass(frozen=True)
class HarnessCall:
    """One harness tool of a role whose return the runtime mints as a navigation receipt."""

    kind: str
    """What it does, the same for every role: ``read_file``, ``web_fetch``,
    ``web_search``, ``text_search`` (the knowledge base), ``shell``, ``list_env`` or ``use_env``."""
    tool: str
    """The tool's declared name for this role."""
    arguments: dict
    """Minimal valid arguments in this run."""
    letter: str
    """The letter of the receipt handle its return is minted under."""
    producer: str
    """The receipt's ``produced_by``."""

    @property
    def named(self) -> str:
        """How a refusal names the receipt, in production's words (``NOT_EVIDENCE_NAMES``)."""
        from auto_research.provenance.store import NOT_EVIDENCE_NAMES

        return NOT_EVIDENCE_NAMES.get(self.producer, f"a {self.producer} return")

    def step(self, **arguments: Any) -> tuple[str, dict]:
        """The script item calling it, ``arguments`` replacing or adding to the minimal ones."""
        return self.tool, {**self.arguments, **arguments}


#: Every team unit's execution backend (row E1, user ruling 2026-12-04 1): its shell and environment tools.
_BACKEND = [("shell", "mcp_builtin_bash_exec", "r", "mcp.builtin.bash_exec"),
            ("list_env", "list_env", "r", "list_env"), ("use_env", "use_env", "r", "use_env")]
#: Per role, the harness tools that mint a navigation receipt: (kind, tool, letter, producer).
_HARNESS = {
    "reviewer": [("read_file", "read_file", "r", "read_file"),
                 ("web_fetch", "web_fetch", "w", "web_fetch"), ("web_search", "web_search", "r", "web_search"),
                 ("text_search", "text_search", "r", "text_search"), *_BACKEND],
    "librarian": [("web_fetch", "web_fetch", "w", "web_fetch"), *_BACKEND],
    "worker": [("read_file", "read_file", "r", "read_file"),
               ("web_fetch", "web_fetch", "w", "web_fetch"), ("web_search", "web_search", "r", "web_search"),
               *_BACKEND],
    "lead": [("read_file", "read_file", "r", "read_file"),
             ("web_fetch", "web_fetch", "w", "web_fetch"), ("web_search", "web_search", "r", "web_search"),
             *_BACKEND],
}


# ── the literature and web networks ───────────────────────────────────────────────────────


class _Source:
    """A literature search source serving fixed hits (the source's network, faked)."""

    def __init__(self, hits: Sequence[Any]) -> None:
        self.hits = list(hits)

    async def search(self, query: str, *, limit: int = 10) -> list[Any]:
        return self.hits[:limit]


async def _web_search(self, query: str, *, limit: int = 10) -> list[Any]:
    """``WebSource.search`` without the network: no hits."""
    return []


async def _web_fetch(self, url: str, *, depth: str = "advanced") -> str:
    """``WebSource.fetch`` without the network: :data:`WEB_PAGE` for any address."""
    return WEB_PAGE


def _download(url: str, destination: Path) -> Path:
    """The PDF download: a small, valid PDF in place of the network fetch."""
    from tests.media_files import pdf_bytes

    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(pdf_bytes(PAPER_TITLE))
    return destination


def _sources() -> dict[str, Any]:
    """The librarian's sources as production names them, the search ones serving one paper."""
    from auto_research.schemas import SearchResult
    from auto_research.sources import WebSource

    hit = SearchResult(
        source="arxiv", title=PAPER_TITLE, url=f"https://arxiv.org/abs/{PAPER_ARXIV}",
        pdf_url=f"https://arxiv.org/pdf/{PAPER_ARXIV}", abstract="Band ratios are tabulated.",
        identifiers={"arxiv_id": PAPER_ARXIV},
    )
    return {"arxiv": _Source([hit]), "nasa_ads": _Source([]), "web": WebSource()}


# ── the run ──────────────────────────────────────────────────────────────────────────────


def _clear_config_caches() -> None:
    """Forget the caps a process reads once, so this run reads its own configuration as a fresh
    process would, and the next test reads its own."""
    from auto_research.agents import roles

    roles._react_loop_cap.cache_clear()


def _stop_served(control: Any) -> None:
    """A stop's cancel has landed in the turn it ended: the run's stop state put back, so the oracle's run
    serves the next turn (a cell reuses one run after a stop; a production run ends at its stop, and a
    resume starts a fresh ``RunControl``). Without this, the run's stop gate (``guard.stop``, row TT),
    which holds new work for the rest of a stopped run, would hold the next turn too."""
    control.stop_requested, control.stop_reason, control.stopped_by = False, "", ""
    control.stop_event.clear()
    control._cancel_sent, control._stopping = False, None


def _set_env(stack: contextlib.ExitStack | contextlib.AsyncExitStack, name: str, value: str) -> None:
    """Set an environment variable for the run (its subprocesses inherit it); restored on close."""
    previous = os.environ.get(name)
    os.environ[name] = value

    def restore() -> None:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous

    stack.callback(restore)


class Run:
    """One run of the drivers' topology, every seat wired as production wires it; ``async with`` opens
    and closes it.

    ``config``: ``orchestration.yaml`` keys to set or replace (``None`` removes one), such as the
    caps ``react_loop_cap``, ``react_loop_absolute_cap`` and ``react_grace_rounds``.
    ``provider``: the vendor every seat's member names (its capability-table stand-in ``fake``).
    ``human``: the person at the human channel, a :class:`ScriptedHuman` or its list of replies;
    wired as ``run_research`` wires a ``human_handler``, so ``human`` is a channel address. ``None``: no
    human attends. ``human_handler`` is what the run is given: the person inside the run's human edge
    (``hitl.edge.HumanEdge``), wrapped at the channel as ``run_research`` wraps it (``resolve_handler``).
    ``pipeline``: the coding pipeline as production runs it for its holder (the coder, the gate, the
    co-lead's review, the commit); a turn scripts its faked actors with ``Run.turn``'s ``coder``,
    ``colead`` and ``compactor``. The toolkit then holds no store tool, so the gate judges a change
    with no store running.

    Every run authenticates with stand-in provider keys and a key pool of its own (W4): a scripted
    key-scoped error rotates or retires only those, and the process's keys and pools are as they were
    once the run closes.

    ``workers``: how many working analyst seats the topology holds under the coordinator. Seat 0 is the
    role ``worker``; a turn of another seat names it, ``Run.turn("worker", ..., seat=1)``, and
    :meth:`peer_result` drives one to a real toolkit result of its own.

    ``holder``: the role whose seat holds the coding pipeline grant (default the coordinator's, as the
    default topology grants it; another seat is given the grant by its topology edits, and the
    coordinator's is then withdrawn, row K6). Its member is a ``deepseek`` stand-in, so the three vendor
    rules pass (coder ``anthropic`` ≠ holder ≠ co-lead ``openai``, CLAUDE.md §9.7 Kind B).

    ``pipeline_colead``: the vendors of the co-lead group's members, in order (default: one
    ``openai`` member). The co-lead's script serves ``openai``; a call to any other member's vendor
    is the test's error.

    ``shapes``: the run's own toolkit copy gains two tools whose returns the runtime corrects
    (:data:`FAILING_PRODUCT_TOOL`, :data:`MISDECLARED_FIGURE_TOOL`), committed before the launch.

    The fixture toolkit's repository holds :data:`TRUSTED_BRANCH` beside the authoring branch, at
    the authoring branch's base (``trusted_tip``), as a toolkit a human merges into does.
    """

    def __init__(self, tmp_path: Path, *, config: dict[str, Any] | None = None,
                 provider: str = "anthropic", human: Any = None, pipeline: bool = False,
                 workers: int = 1, pipeline_colead: Sequence[str] = ("openai",),
                 shapes: bool = False, leg: str | None = None, holder: str = "lead") -> None:
        if workers < 1:
            raise ValueError("a run wires at least one worker seat")
        if "openai" not in pipeline_colead:
            raise ValueError("the co-lead's script serves the openai member")
        self.pipeline_colead = tuple(pipeline_colead)
        self.shapes = shapes
        self.leg = leg or LEG
        if self.leg not in LEGS:
            raise ValueError(f"no leg {self.leg!r}; the legs are {LEGS}")
        if pipeline and self.leg == SESSION_LEG:
            import pytest

            pytest.skip(DUPLICATE_ON_SESSION)
        self.run_id = f"freeze-{uuid.uuid4().hex[:12]}"
        self.tmp_path = Path(tmp_path) / self.run_id  # its runtime dir, toolkit and configuration
        self.config = {**_DEFAULT_CONFIG, **(config or {})}
        self.provider = provider
        self.models = {role: ScriptedProvider() for role in ROLES}
        #: The provider networks of worker seats 1..n-1 (seat 0's is ``models["worker"]``).
        self.peer_models = [ScriptedProvider() for _ in range(workers - 1)]
        #: The overseer's provider network (row ON), set when the run opens: its script errors fail a turn
        #: (:meth:`_check_spent`); its unused verdicts do not.
        self.overseer_model: ScriptedProvider | None = None
        self.worker_count = workers
        self.human = human if human is None or isinstance(human, ScriptedHuman) else ScriptedHuman(human)
        #: The run's human handler: the person at the channel inside the edge, as ``run_research`` resolves
        #: a given handler (``hitl.resolve.resolve_handler``; ruling 6); ``None`` when no human attends.
        from auto_research.hitl.resolve import resolve_handler

        self.human_handler = None if self.human is None else resolve_handler(self.human, None)
        self.pipeline = pipeline
        #: The role whose seat holds the coding pipeline grant (``pipeline``), on a ``deepseek`` member.
        self.holder = _check(holder)
        #: The pipeline's faked actors: the co-lead's provider network (the vendor ``openai`` in the
        #: run's ``models.yaml``), the holder's link-record fork, and the author process.
        self.aux = {"colead": ScriptedProvider(), "compactor": ScriptedProvider()} if pipeline else {}
        if pipeline:
            # B5b: an open link's record at a compaction is the holder's own fork (its model,
            # structured output); the ``compactor=`` script answers it.
            self.models[self.holder].link_records = self.aux["compactor"]
        self.coder = _CoderScript() if pipeline else None
        self.router: Any = None
        #: Where production stored each seat's report filed last, and its type: ``(role, seat)`` ->
        #: ``(path, report type)``.
        self._report_files: dict[tuple[str, int], tuple[Path, type]] = {}
        self.seats: dict[str, Any] = {}
        self.workers: list[Any] = []
        #: Each worker seat's REPL (production's jailed ``PersistentSandbox``), by seat.
        self.sandboxes: list[Any] = []
        self.product: Path | None = None
        self.receipts: Any = None
        self.ledger: Path | None = None
        self.trusted_branch = TRUSTED_BRANCH
        self.trusted_tip: str | None = None
        self._stack = contextlib.AsyncExitStack()
        #: The router of the run's root (``graph.router.Router``) and where its route stands: each
        #: reviewer turn is its next root turn, ``route@<n>``.
        self.route_router: Any = None
        self.route: Any = None
        #: The call ids the driver's briefs are handed under.
        self._calls = itertools.count()
        #: The human's command context (:meth:`command`), built at the first command.
        self._commands: Any = None

    def _name(self, role: str, seat: int = 0) -> str:
        """``role``'s seat's instance in this run."""
        if _check(role) == "worker":
            if not 0 <= seat < self.worker_count:
                raise ValueError(f"no worker seat {seat} in this run (workers={self.worker_count})")
            return worker_name(seat)
        if seat:
            raise ValueError(f"no {role} seat {seat} in this run (workers={self.worker_count})")
        return SEAT_NAMES[role]

    def _seat(self, role: str, seat: int = 0) -> Any:
        return self.units[self._name(role, seat)]

    def _model(self, role: str, seat: int = 0) -> ScriptedProvider:
        return self.models[_check(role)] if seat == 0 else self.peer_models[seat - 1]

    def unit(self, role: str, seat: int = 0) -> str:
        """The unit name of ``role``'s seat in this run (its instance, its ``agent_key``)."""
        return self._seat(role, seat).agent_key

    def source(self, role: str, seat: int = 0) -> str:
        """The receipt source of ``role``'s seat in this run (the unit's own, ``Unit.source``)."""
        return self._seat(role, seat).source

    async def command(self, text: str) -> str:
        """Send the human's slash-command ``text`` (``/stop``, ``/steer <id> <text>``, ``/status``)
        through the production command (``hitl.commands.dispatch_command``) with the context
        run_research gives a command-capable connector (``graph.runtime.command_context``); returns
        the command's reply."""
        from auto_research.graph.runtime import command_context
        from auto_research.hitl.commands import dispatch_command

        if self._commands is None:
            self._commands = command_context(self.control, units=lambda: dict(self.spawner.units),
                                             monitor=self.monitor, run_id=self.run_id)
        return await dispatch_command(text, self._commands)

    def report_file(self, role: str, seat: int = 0) -> Path | None:
        """Where production stores the report ``role``'s seat filed last in this run (the report
        record beside the ledger, rewritten by every accepted write), or ``None`` before it filed."""
        stored = self._report_files.get((_check(role), seat))
        return stored[0] if stored else None

    def coder_tree(self) -> Path:
        """The working tree the open coding link's coder edits: its session's own worktree (row K2),
        as the run's control holds the session (one open group, row K5); never the toolkit's root
        checkout."""
        sessions = list(self.control.authoring_sessions.values())
        if len(sessions) != 1:
            raise ScriptError(f"{len(sessions)} coding links are open; a coder's tree is read with one open")
        return Path(sessions[0].worktree)

    def branch_tips(self) -> dict[str, str]:
        """Every branch of the toolkit's repository and its tip."""
        from tests.fixtures.toolkit import git

        lines = git(self.toolkit_root, "for-each-ref", "--format=%(refname:short) %(objectname)",
                    "refs/heads").split("\n")
        return dict(line.split(" ", 1) for line in lines if line.strip())

    async def __aenter__(self) -> "Run":
        try:
            await self._open()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self._stack.aclose()
        if exc_info[0] is None and self.human is not None and self.human.replies and not self.human.optional:
            raise ScriptError(f"{len(self.human.replies)} human reply(ies) left unused when the run "
                              f"closed: {self.human.replies!r}")

    async def _open(self) -> None:
        from auto_research.agents import roles
        from auto_research.config_paths import CONFIG_DIR_ENV
        from auto_research.env import RUNTIME_DIR_ENV
        from auto_research.graph.router import RouteState, Router
        from auto_research.graph.runtime import (
            RunLaunch, RunSeats, _bind_edge, end_run, launch_topology, prepare_run_environments, report_formats_for,
            wire_seats,
        )
        from auto_research.models import registry
        from auto_research.monitor import RunMonitor
        from auto_research.observability import install_cost_meter
        from auto_research.provenance import ReceiptStore
        from auto_research.provenance.store import install_drift_alert
        from auto_research.run_control import RunControl
        from auto_research.sandbox.workspace import ledger_dir, run_dir
        from auto_research.schemas import ResearchRequest
        from auto_research.sources import WebSource, downloads
        from auto_research.storage import check_database_health
        from tests.fixtures import toolkit as fixture

        stack = self._stack
        # A runtime dir of its own (its knowledge base, papers and runs), then the configuration as
        # a run on the fixture toolkit reads it: the toolkit and the run workspaces in the
        # allow-list, the analysis environment this interpreter.
        shared = os.environ.get(RUNTIME_DIR_ENV)
        _set_env(stack, RUNTIME_DIR_ENV, str(self.tmp_path / "runtime"))
        # Its bytecode cache (`envs.bytecode_cache`) is the session runtime dir's, as a configured
        # runtime dir keeps one across runs: seeded once per environment state, not once per run.
        if shared and Path(shared).resolve() != (self.tmp_path / "runtime").resolve():
            (Path(shared) / "pycache").mkdir(parents=True, exist_ok=True)
            (self.tmp_path / "runtime").mkdir(parents=True, exist_ok=True)
            (self.tmp_path / "runtime" / "pycache").symlink_to(Path(shared) / "pycache")
        # W4: stand-in provider keys and a key pool of the run's own, the process's put back on close.
        from auto_research.models import keys

        for name, value in _STAND_IN_KEYS.items():
            _set_env(stack, name, value)
        stack.enter_context(mock.patch.dict(keys._POOLS, clear=True))
        if self.leg == SESSION_LEG:
            from auto_research.units import runtime as units_runtime

            stack.enter_context(mock.patch.dict(units_runtime.RUNTIMES, {SESSION_LEG: SESSION_FACTORY}))
        prefix = Path(sys.prefix)
        self.toolkit_root = fixture.build_toolkit(self.tmp_path / "toolkit", env_base=prefix.name)
        if self.pipeline:
            _drop_store_tools(self.toolkit_root)
        if self.shapes:
            _add_shape_tools(self.toolkit_root)
        if not self.pipeline:
            _read_a_record(self.toolkit_root)
        fixture.git(self.toolkit_root, "branch", TRUSTED_BRANCH)
        self.trusted_tip = fixture.git(self.toolkit_root, "rev-parse", TRUSTED_BRANCH).strip()
        config_dir = fixture.write_config(
            self.tmp_path / "config", self.toolkit_root, analysis_prefix=prefix, **self.config,
        )
        _set_env(stack, CONFIG_DIR_ENV, str(config_dir))
        stack.callback(_clear_config_caches)
        self._write_models(config_dir)
        _clear_config_caches()
        # The provider network beneath every member's real handle, answering each from its script.
        by_member = {member: self._model(role) for role, (_model_role, member) in SEAT_MEMBERS.items()}
        by_member.update({f"worker_{i}": self._model("worker", i) for i in range(self.worker_count)})
        if self.pipeline:
            by_member["openai_stand_in"] = self.aux["colead"]
        self.overseer_model = by_member["overseer"] = approving_overseer()  # the overseer role's stand-in member
        network = _Network(by_member)
        stack.enter_context(mock.patch.object(registry, "provider_for", lambda vendor: network))
        if self.leg == SESSION_LEG:
            self._session_members(stack)
        if self.pipeline:
            self._wire_pipeline(stack)
        # The networks outside the code under test.
        stack.enter_context(mock.patch.object(roles, "_default_sources", _sources))
        stack.enter_context(mock.patch.object(downloads, "download_pdf", _download))
        stack.enter_context(mock.patch.object(WebSource, "search", _web_search))
        stack.enter_context(mock.patch.object(WebSource, "fetch", _web_fetch))

        # The run's launch, as run_research takes it; of its preflight, the one step a seat sees
        # (the knowledge base's schema), since the rest is the launch checklist.
        self.ledger = ledger_dir(self.run_id) / "monitor.jsonl"
        monitor = RunMonitor(chatter=10, jsonl_path=self.ledger, run_id=self.run_id)
        self.monitor = monitor
        monitor.cost_meter = install_cost_meter(run_id=self.run_id, monitor=monitor)
        install_drift_alert(monitor)
        stack.callback(install_drift_alert, None)
        launch = RunLaunch(self.run_id, monitor)
        stack.push_async_callback(launch.end)
        orch = await launch.start()
        self.orch = orch
        check_database_health()
        settings, env_error = await prepare_run_environments(self.run_id, orch, monitor)
        if env_error is not None:
            raise env_error  # production runs on with receipts unstamped; a freeze run needs them stamped
        control = RunControl(ledger=monitor)  # the inbox recorded on the run's ledger, as run_research binds it
        launch.hold(control)
        # The human edge's notices on the run's ledger and a stop's unblock of its questions, as
        # run_research binds them.
        _bind_edge(self.human_handler, monitor=monitor, run_control=control)
        control.register_run_task(asyncio.current_task())
        stack.callback(control.register_run_task, None)
        self.control = control

        # Every seat production's way (`launch_topology`, `wire_seats`): its class by its definition,
        # its model the member its seat names, its seat file, its wiring, the spawn registry.
        seats = RunSeats()
        setup = contextlib.AsyncExitStack()
        try:
            await wire_seats(
                seats, topology=launch_topology(self._topology()), run_id=self.run_id, orch=orch,
                keys=launch.keys, monitor=monitor, run_control=control, sandbox_settings=settings,
                closing=setup, human_handler=self.human_handler,
            )
        except BaseException:
            await setup.aclose()
            raise
        # The run is under way: its own teardown ends it (leaf to root), as run_research's does when
        # no stop's cleanup ran.
        setup.pop_all()
        stack.push_async_callback(
            end_run, control, sandboxes=seats.sandboxes, mcp_client=seats.mcp_client, launch=launch,
            human_handler=self.human_handler, monitor=monitor, spawner=seats.spawner,
        )
        # Before the teardown, as run_research's (graph.runtime: "nothing may cancel this task from
        # here on"): a stop's cancel sent once its steps end never lands in end_run (row TT, item 2).
        stack.callback(control.register_run_task, None)
        self.units = dict(seats.units)
        self.workers = [self.units[worker_name(i)] for i in range(self.worker_count)]
        # The store's servers lie outside the code under test: each working analyst's view of the store's
        # records is the stand-in (the run binds no store), where production wires its own.
        for worker in self.workers:
            worker.store_records = store_records.StoreRecordsStandIn(held=(STORE_RECORD, VALIDATION_RECORD))
        self.sandboxes = seats.sandboxes
        self.registry = seats.registry
        self.router = seats.router
        #: The run's spawn registry (``units.spawn.Spawner``): briefs, spawns and the jobs one unit asks another.
        self.spawner = seats.spawner
        self.seats = {"reviewer": self.units["reviewer"], "librarian": self.units["librarian_io"],
                      "worker": self.workers[0], "lead": self.units["analyst_lead"]}
        self.receipts = ReceiptStore.for_run(run_dir(self.run_id))
        self.route_router = Router(
            root=seats.root, request=ResearchRequest(question=QUESTION), human=True, brief=None,
            human_handler=self.human_handler, monitor=monitor, receipts=self.receipts, run_id=self.run_id,
            formats=report_formats_for(orch))
        self.route = RouteState()
        # The worker's data: a reduced product inside the run's workspace, which its jail reaches.
        self.product = run_dir(self.run_id) / "inputs" / "product.csv"
        self.product.parent.mkdir(parents=True, exist_ok=True)
        self.product.write_text(_PRODUCT_CSV, encoding="utf-8")

    def _topology(self) -> Any:
        """The drivers' topology: the default one (``schemas.topology.default_topology``) with each seat
        on its stand-in member (:data:`SEAT_MEMBERS`) and :attr:`worker_count` working analyst seats
        under the coordinator; with ``holder`` another seat than the coordinator, the coding pipeline
        grant moved to it by seat edits (row K6)."""
        from auto_research.schemas.topology import SeatSpec, Topology, default_topology
        from auto_research.units.definitions import definition_of

        base = default_topology()
        seats = []
        for spec in base.seats:
            role = next(r for r, name in SEAT_NAMES.items() if name == spec.name)
            model_role, member = SEAT_MEMBERS[role]
            seats.append(spec.model_copy(update={"edits": {**spec.edits, "model": f"{model_role}/{member}"}}))
        seats += [SeatSpec(name=worker_name(i), definition="analyst", parent="analyst_lead",
                           edits={"model": f"analyst/worker_{i}"}) for i in range(self.worker_count)]
        if not self.pipeline:
            # A run opened without the coding pipeline: the coordinator holds no grant to author, so its
            # turns declare no pipeline tool (as the old debate offered the lead none without a target).
            seats = [s.model_copy(update={"edits": {**s.edits, "grant": {**s.edits["grant"], "author_tools": []}}})
                     if s.name == "analyst_lead" else s for s in seats]
        elif self.holder != "lead":
            holder = self._name(self.holder)
            lead = next(s for s in seats if s.name == "analyst_lead")
            granted = dict(lead.edits["grant"])
            held = next(s for s in seats if s.name == holder)
            template = definition_of(held.definition).grant
            seats = [s.model_copy(update={"edits": {**s.edits, "grant": {**granted, "author_tools": []}}})
                     if s.name == "analyst_lead" else
                     s.model_copy(update={"edits": {**s.edits, "grant": {**template.model_dump(mode="json"),
                                                                            "author_tools": granted["author_tools"]}}})
                     if s.name == holder else s for s in seats]
        return Topology(name="freeze", seats=tuple(seats))

    def _write_models(self, config_dir: Path) -> None:
        """The run's ``models.yaml``: one stand-in member per seat (:data:`SEAT_MEMBERS`; worker seat
        ``i``: ``analyst/worker_<i>``), every member's model id the capability table's stand-in ``fake``,
        its vendor ``provider`` (the pipeline's holder and the coordinator: :data:`HOLDER_VENDOR`, so coder ≠
        holder ≠ co-lead, CLAUDE.md §9.7 Kind B). With ``pipeline`` the coder is an ``anthropic`` member on the
        ``claude-agent-sdk`` runtime and the co-lead group ``pipeline_colead``'s vendors; without it the
        configured coder and co-lead, never called here, are stand-ins on vendors no seat names, so the
        launch's vendor rules pass as the configured ones would with other seats."""
        import yaml

        from auto_research.models import registry

        def member(name: str, vendor: str, **extra: Any) -> dict[str, Any]:
            return {"name": name, "provider": vendor, "model": "fake", **extra}

        def vendor(role: str, seat: int = 0) -> str:
            held = self.pipeline and (role == "lead" or (role == self.holder and seat == 0))
            return HOLDER_VENDOR if held else self.provider

        roles: dict[str, Any] = {
            "reviewer": [member("reviewer", vendor("reviewer"))],
            "librarian_io": [member("librarian", vendor("librarian"))],
            "analyst": [*(member(f"worker_{i}", vendor("worker", i)) for i in range(self.worker_count)),
                        member("lead", vendor("lead"))],
        }
        if self.pipeline:
            roles["coder"] = [member("anthropic_stand_in", "anthropic", harness="claude-agent-sdk")]
            roles["analyst_colead"] = [member(f"{v}_stand_in", v) for v in self.pipeline_colead]
        else:
            coder = [member("zai_stand_in", "zai", harness="openai-codex", base_url="https://api.z.ai/api/v1"),
                     member("deepseek_stand_in", "deepseek", harness="openai-codex", base_url="https://api.deepseek.com/")]
            colead = [member("google_stand_in", "google"), member("openai_stand_in", "openai")]
            roles["coder"] = [next(m for m in coder if m["provider"] != self.provider)]
            roles["analyst_colead"] = [next(m for m in colead if m["provider"] != self.provider)]
        for role in sorted(registry.REQUIRED_ROLES - set(roles)):
            roles[role] = [member(role, self.provider)]
        (config_dir / "models.yaml").write_text(
            yaml.safe_dump({"roles": {role: {"members": members} for role, members in roles.items()}},
                           sort_keys=False), encoding="utf-8")

    def _session_members(self, stack: contextlib.ExitStack | contextlib.AsyncExitStack) -> None:
        """On the session leg each seat's member names the runtime ``scripted``, as a ``models.yaml``
        member names its ``harness:`` (no production member names it, so the run's configuration cannot
        say it): every resolution of a seat's member (``ModelRegistry.resolve``) hands it so, but a holder
        of the coding pipeline's (:func:`on_own_loop`); the seat's driver is then production's choice."""
        from auto_research.models.registry import ModelRegistry
        from auto_research.models.types import ModelGroupHandle, ModelHandle

        original = ModelRegistry.resolve
        own: set[str] = set()  # no seat holds the pipeline on the session leg (on_own_loop)
        seat_roles = {model_role for model_role, _member in SEAT_MEMBERS.values()}

        def resolve(registry: Any, name: str) -> Any:
            group = original(registry, name)
            if group.role not in seat_roles:
                return group
            return ModelGroupHandle(role=group.role, handles=tuple(
                handle if handle.config.name in own else
                ModelHandle(role=handle.role, provider=handle.provider,
                            config=handle.config.model_copy(update={"harness": SESSION_LEG}))
                for handle in group.handles))

        stack.enter_context(mock.patch.object(ModelRegistry, "resolve", resolve))

    def _wire_pipeline(self, stack: contextlib.ExitStack | contextlib.AsyncExitStack) -> None:
        """The coding pipeline's faked actor and the launch's checks on its members: the author process
        answering from the coder script; the decorrelation and harness checks run on the run's
        ``models.yaml`` (:meth:`_write_models`). The session, the gate, the review hook, the commit and its
        receipt are production's."""
        from auto_research.sandbox import merge_flow
        from auto_research.sandbox.coder.harness import check_coder_harness_supported
        from auto_research.sandbox.review import check_author_reviewer_decorrelation

        check_author_reviewer_decorrelation()
        check_coder_harness_supported()
        stack.enter_context(mock.patch.object(
            merge_flow, "_default_sdk_client_factory",
            lambda options: _ScriptedCoderClient(options, self.coder)))

    # ── one turn ──

    async def turn(self, role: str, script: Sequence[Any], *, handed: Sequence[TurnResult] = (),
                   question: str = QUESTION, coder: Sequence[Any] | None = None,
                   colead: Sequence[Any] | None = None, compactor: Sequence[Any] | None = None,
                   seat: int = 0, nudges: Sequence[str] = (), human_files: Sequence[str] = (),
                   brief: str | None = None) -> TurnResult:
        """Run one turn of ``role`` with its model answering from ``script``.

        The reviewer's turn is the root's next route turn (``Router.turn``, ``route@<n>``) on the
        request ``question``; ``nudges`` and ``human_files`` (a run a human attends) are the human's
        reply it is handed, as the router hands it: the reply's text and the handles of the files it
        sent (:meth:`human_files`). Every other role's turn is its parent's ``rebrief`` of its seat on
        ``brief`` (default: ``question``), the parent held in its turn until the child's report or
        failure is delivered to it (module docstring). ``seat``: which worker seat (``workers=``).

        ``handed``: earlier turns of this run whose work reaches this one; it already did (a child's
        report reached its parent's inbox when the child's turn ended), so nothing is handed again.

        With ``pipeline``: ``coder``, the author process's edits (:func:`coder_edit`), one per turn a
        session drives; ``colead``, the co-lead's model calls (:func:`review_script`); ``compactor``,
        the holder's link-record fork (one call per link closed after a coding span). Each is exact.
        """
        call = self._entry(role, question, handed, seat=seat, nudges=nudges, human_files=human_files, brief=brief)
        model = self._model(role, seat)
        model.load(script)
        self._load_aux(coder=coder, colead=colead, compactor=compactor)
        sent_mark, line_mark = len(model.sent), len(self._ledger_events())
        unit = self.unit(role, seat)
        before = self._records(unit)
        returned: Any = None
        error: BaseException | None = None
        try:
            returned = await call()
        except asyncio.CancelledError:
            # The run task takes the cancel that delivered a stop or a channel failure as
            # run_research takes it (`take_stop`), so nothing counted is left for a later await.
            if self.control.stop_requested:
                take_stop(asyncio.current_task())
                _stop_served(self.control)
                raise  # a stop ends the turn: the entry point did not contain the cancel
            if self.control.fatal is None:
                raise
            # A seat's turn failed the run and cancelled the run task to end it (ruling D6, a run
            # incident): run_research ends with that failure, and so does this turn.
            take_stop(asyncio.current_task())
            error = self.control.fatal
        except Exception as exc:  # noqa: BLE001 - an observable of the turn
            error = exc
        self._check_spent(role, model)
        events = self._ledger_events()[line_mark:]
        results = _tool_results(events, unit)
        # Filed: an accepted turn_end in this turn, and the entry hands on the report its record holds
        # (a record this turn wrote in the unit's own folder).
        report = returned if returned is not None and _accepted_terminal(results) else None
        if report is not None:
            self._report_files[(role, seat)] = (self._written_record(unit, before, report), type(report))
        handed_on = returned if returned is not None else self._failure_handed(role, unit, error, events)
        return TurnResult(
            role=role, unit=unit, source=self.source(role, seat), report=report, error=error,
            run_failure=self.control.fatal, events=events, receipts=self.receipts,
            tool_results=results, sent=model.sent[sent_mark:], returned=returned,
            outcome=_outcome(report is not None, error, events, unit, handed_on),
            briefs=dict(getattr(self._seat(role, seat), "filed_briefs", None) or {}) if report is not None else {},
        )

    def _failure_handed(self, role: str, unit: str, error: BaseException | None, events: list) -> Any | None:
        """What a child's turn that filed nothing handed its parent, read from what the spawn registry put
        in the parent's inbox (``inbox.put`` of kind ``report`` from ``unit``, review S2 1): the runtime's
        own record of the failure (``units.spawn.failure_record``) parsed back from the delivered text; any
        other text delivered is returned as it is (so a clause on it fails); nothing when the run ended
        instead (a run incident) or at the root (its failure ends the run)."""
        from auto_research.run_control import INBOX_PUT

        if role == "reviewer" or error is None or self.control.fatal is not None:
            return None
        puts = [e["data"] for e in events if e.get("event") == INBOX_PUT
                and e["data"].get("from") == unit and e["data"].get("kind") == "report"]
        if not puts:
            return None
        text = str(puts[-1].get("text") or "")
        marker, tail = "The runtime's record of it:\n", "\nWeigh its work as missing."
        if marker not in text or not text.endswith(tail):
            return text
        return _FailureRecord(**json.loads(text.split(marker, 1)[1][: -len(tail)]))

    def _records(self, unit: str) -> dict[Path, tuple[int, int]]:
        """The unit's report records beside the ledger (production writes each role's report into
        ``reports/<unit>/``), with their modification time and size."""
        from auto_research.sandbox.workspace import ledger_dir

        folder = ledger_dir(self.run_id) / "reports" / unit
        return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in folder.glob("*.jsonl")} if folder.is_dir() else {}

    def _changed_records(self, unit: str, before: dict[Path, tuple[int, int]]) -> list[Path]:
        """The unit's records written since ``before``, newest first."""
        now = self._records(unit)
        return sorted((p for p, stamp in now.items() if before.get(p) != stamp),
                      key=lambda p: now[p][0], reverse=True)

    def _written_record(self, unit: str, before: dict[Path, tuple[int, int]], report: Any) -> Path:
        """The record this turn wrote in the unit's own folder that holds ``report``."""
        found = [p for p in self._changed_records(unit, before) if _stored(p, type(report)) == report]
        if not found:
            raise AssertionError(f"no record {unit} wrote this turn holds the {type(report).__name__} "
                                 "it filed; the driver's reading of production is stale")
        return found[0]

    async def resume(self, role: str, script: Sequence[Any], *, text: str = "Please read this and answer.",
                     sender: str = "human", timeout: float = 120.0, seat: int = 0) -> TurnResult:
        """Deliver ``text`` to ``role``'s seat after its turn filed, as production delivers it, and
        return the resumed turn's observables, its model answering from ``script``.

        ``sender="human"``: the human's reply, delivered as the channel delivers an answer to a
        seat's query (``SeatRouter.deliver_reply``); a role name: that role's seat
        texts it through the channel (``SeatRouter.send``), which resumes it; the notice the sender
        then gets (the resumed turn ended) is taken out of its inbox, since no turn of the sender's is
        running to read it. The resumed turn runs in the channel's own task; this returns once the
        ledger records its end. ``report`` is the role's report as production holds it once the
        resumed turn ended: read back from the record its filing wrote (:meth:`report_file`), so a
        resumed turn that rewrote it shows the rewrite. ``error``: the run's failure when the
        resumed turn ended the run (ruling D6), or :class:`ResumedTurnFailed` naming the error the
        channel recorded (``channel.resume.error``).
        """
        from auto_research.hitl.router import HUMAN

        unit = self.unit(_check(role), seat)
        model = self._model(role, seat)
        model.load(script)
        sent_mark, line_mark = len(model.sent), len(self._ledger_events())
        before = self._records(unit)
        if sender == HUMAN:
            await self.router.deliver_reply(unit, text)
        else:
            reply, is_error = await self.router.send(self.unit(_check(sender)), unit, text)
            if is_error:
                raise ScriptError(f"the {sender}'s text to the {role} was refused: {reply}")
        ends = ("channel.resume.end", "channel.resume.error", "channel.resume.exhausted")

        def ended() -> dict | None:
            return next((e for e in self._ledger_events()[line_mark:]
                         if e["event"] in ends and e.get("actor") == unit), None)

        error: BaseException | None = None
        try:
            async with asyncio.timeout(timeout):
                while (end := ended()) is None:
                    await asyncio.sleep(0.01)
                # The channel task finishes the step that recorded the end; a run failure (D6)
                # cancels this task, and the cancel lands here.
                for _ in range(3):
                    await asyncio.sleep(0)
                await self._incident_cancel()
            if end["event"] == "channel.resume.error":
                error = ResumedTurnFailed(end["data"].get("error", ""))
        except asyncio.CancelledError:
            # The resumed turn exhausted its caps and failed the run (ruling D6), as in `turn`.
            if self.control.stop_requested:
                take_stop(asyncio.current_task())
                _stop_served(self.control)
                raise
            if self.control.fatal is None:
                raise
            take_stop(asyncio.current_task())
            error = self.control.fatal
        except TimeoutError as exc:
            raise ScriptError(f"the {role}'s resumed turn ran past {timeout} s") from exc
        if sender != HUMAN:
            self.control.drain_inbox(self.unit(sender))
        self._check_spent(role, model)
        events = self._ledger_events()[line_mark:]
        results = _tool_results(events, unit)
        report = None
        stored = self._report_files.get((role, seat))
        if stored is not None:
            # A record the resumed turn wrote (the filed one rewritten, or a new one) is what
            # production now holds; otherwise the filed record stands.
            written = [p for p in self._changed_records(unit, before) if _stored(p, stored[1]) is not None]
            if written:
                self._report_files[(role, seat)] = (written[0], stored[1])
            report = _stored(*self._report_files[(role, seat)])
        # The outcome is the resumed turn's own: it ended through an accepted turn_end, raising nothing.
        ended = report is not None and error is None and _accepted_terminal(results)
        return TurnResult(
            role=role, unit=unit, source=self.source(role, seat), report=report, error=error,
            run_failure=self.control.fatal, events=events, receipts=self.receipts,
            tool_results=results, sent=model.sent[sent_mark:], returned=None,
            outcome=_outcome(ended, error, events, unit, report),
        )

    def _load_aux(self, **scripts: Sequence[Any] | None) -> None:
        for name, script in scripts.items():
            if script is None:
                continue
            if not self.pipeline:
                raise ScriptError(f"a {name} script needs a run opened with pipeline=True")
            (self.coder if name == "coder" else self.aux[name]).load(script)

    def _check_spent(self, role: str, model: ScriptedProvider) -> None:
        """Every script the turn was given was spent exactly, and no faked actor's script failed."""
        actors = [*self.models.values(), *self.peer_models, *self.aux.values(),
                  *(a for a in (self.human, self.coder, self.overseer_model) if a)]
        failed = [error for actor in actors for error in actor.errors]
        for actor in actors:
            actor.errors.clear()
        if failed:
            raise ScriptError(f"a script failed during the {role}'s turn: {failed[0]}") from failed[0]
        if model.script:
            raise ScriptError(f"{len(model.script)} script item(s) left unused when the {role}'s turn "
                              f"ended: {model.script!r}")
        left = {name: m.script for name, m in self.aux.items() if m.script}
        if self.coder is not None and self.coder.script:
            left["coder"] = self.coder.script
        if left:
            raise ScriptError(f"script item(s) left unused when the {role}'s turn ended: {left!r}")

    def _entry(self, role: str, question: str, handed: Sequence[TurnResult], *, seat: int = 0,
               nudges: Sequence[str] = (), human_files: Sequence[str] = (),
               brief: str | None = None) -> Callable[[], Any]:
        """The seat kind's entry, bound as production calls it (:meth:`turn`); a human reply to another
        seat than the root is refused here. ``handed`` turns are the run's earlier ones: what reaches this
        seat of them already did (a child's report in its parent's inbox; the request's receipt, minted
        by the root's turn), so they are not handed again."""
        from auto_research.schemas import ResearchRequest

        name = self._name(role, seat)
        if (nudges or human_files) and role != "reviewer":
            raise ValueError(f"the router hands the human's reply to the root, not the {role}")
        if role == "reviewer":
            if brief is not None:
                raise ValueError("the root's turn answers the request; it takes no brief")
            if (nudges or human_files) and self.human is None:
                raise ValueError("the human replies only in a run a human attends (open_run(human=...))")
            state = self.route
            if state.started:  # the root's next turn
                state.n, state.started, state.reply = state.n + 1, False, None
            if nudges or human_files:
                state.reply = "\n\n".join(nudges)
                state.files = [*state.files, *human_files]
            self.route_router.request = ResearchRequest(question=question)
            return lambda: self.route_router.turn(state)
        return lambda: self._child_turn(PARENT_OF[role], name, brief if brief is not None else question)

    async def _child_turn(self, parent: str, name: str, brief: str) -> Any:
        """One brief's turn of the child ``name``: its parent's ``rebrief`` (production's
        ``Spawner.rebrief``, the tool's own entry), the parent held in its turn until the child's report
        or failure is delivered (``spawn.report``, or the child stopped by a run incident); returns its
        filed report, else raises what ended its turn.

        The parent is held in its turn as a run holds it (its turn lock, the one every entry running a
        turn of a seat takes, ``agents.roles._one_turn_at_a_time``), and live: a job its child asks of
        it closes a cycle and is refused (``Spawner._in_turn``), a message to it resumes nothing, and no
        turn of its own runs while the driver stands in for its model (row 6a LV2, as
        ``tests/live_team.child_turn``)."""
        child = self.spawner.children[name]
        async with _held_in_turn(self.spawner.units.get(parent) or self.units.get(parent)):
            return await self._briefed(parent, name, child, brief)

    async def _incident_cancel(self) -> None:
        """A run incident (``RunControl.fail``, ruling D6) cancels the run task (this one) only once the
        run's stop steps ran (``Spawner.close``: every child cancelled and awaited, leaf to root), which
        can take many loop turns: wait for that cancel here, so it lands in the entry the incident ended,
        as it lands in ``run_research``'s, never later in the run's own teardown. A ``/stop`` the same
        way (row TT: its steps stop the child before the run task's cancel). Nothing to wait for without
        an incident or a stop, or once the steps ended."""
        stopping = self.control.stopping
        ending = self.control.fatal is not None or self.control.stop_requested
        if ending and stopping is not None and not stopping.done():
            await asyncio.shield(stopping)

    async def _briefed(self, parent: str, name: str, child: Any, brief: str) -> Any:
        """The parent's ``rebrief`` of ``name`` and the wait for its delivery (:meth:`_child_turn`)."""
        self.control.set_live(parent, True)
        try:
            out = await self.spawner.rebrief(parent, name, brief, call=f"driver-{next(self._calls)}")
            if out.is_error:
                raise ScriptError(f"{parent}'s brief to {name} was refused: {out.text}")
            key = child.key
            while not (child.status == "stopped" or child.task.done() or any(
                    e["event"] == "spawn.report" and e["data"].get("instance") == name and e["data"].get("key") == key
                    for e in self._ledger_events())):
                await asyncio.sleep(0.01)
            for _ in range(3):
                await asyncio.sleep(0)  # the delivery's last steps (its wake) run
            await self._incident_cancel()  # a child's run incident ends the run here, as in run_research
        finally:
            self.control.set_live(parent, False)
        if child.status == "filed" and child.last_report is not None:
            return child.last_report
        if child.last_failure is not None:
            raise child.last_failure
        raise ScriptError(f"{name}'s brief {child.key} ended without a report or a failure (status {child.status})")

    async def stop(self, role: str, script: Sequence[Any], *, seat: int = 0, brief: str | None = None,
                   after: int = 1, timeout: float = 120.0) -> Stopped:
        """Brief ``role``'s seat as :meth:`turn` does (its parent's ``rebrief``, the parent held in its
        turn), its model answering from ``script`` (whose last item is the call it stalls in,
        :data:`HOLD`); once its model has been sent ``after`` calls of this turn, its parent stops it
        through production's stop (``units.spawn.Spawner.stop``, the ``stop`` tool's own entry, call id
        ``driver-<n>``): unconfirmed first, and, when that call was the warning (production recorded
        ``stop.warned`` for it), again with ``confirm=True``. Returns :class:`Stopped`, the stopped turn
        read as :meth:`turn` reads one. The script is exact (a stop before its last item is the test's
        error); a refused brief or stop, or a child turn that ends before its model was sent ``after``
        calls, is the test's error (:class:`ScriptError`)."""
        from auto_research.units.spawn import STOP_WARNED, call_segment
        from auto_research.units.run import UNIT_STOP

        if _check(role) == "reviewer":
            raise ValueError("the reviewer is the root: no parent stops it")
        if not 1 <= after <= len(script):
            raise ScriptError(f"after={after}: the stop comes once the model was sent 1..{len(script)} calls "
                              "(the script's last item, HOLD, is the call it stalls in)")
        name, parent = self._name(role, seat), PARENT_OF[role]
        child = self.spawner.children[name]
        model = self._model(role, seat)
        model.load(script)
        sent_mark, line_mark = len(model.sent), len(self._ledger_events())
        before, filed_before, failed_before = self._records(name), child.last_report, child.last_failure
        calls: list[str] = []

        async def call_stop(confirm: bool) -> Any:
            calls.append(f"driver-{next(self._calls)}")
            out = await self.spawner.stop(parent, name, call=calls[-1], confirm=confirm)
            if out.is_error:
                raise ScriptError(f"{parent}'s stop of {name} was refused: {out.text}")
            return out

        async with _held_in_turn(self.spawner.units.get(parent) or self.units.get(parent)):
            self.control.set_live(parent, True)
            try:
                out = await self.spawner.rebrief(parent, name, brief if brief is not None else QUESTION,
                                                 call=f"driver-{next(self._calls)}")
                if out.is_error:
                    raise ScriptError(f"{parent}'s brief to {name} was refused: {out.text}")
                try:
                    async with asyncio.timeout(timeout):
                        while len(model.sent) - sent_mark < after:
                            if child.status != "working" or child.task is None or child.task.done():
                                raise ScriptError(f"{name}'s turn ended (status {child.status}) before its model "
                                                  f"was sent {after} call(s); it was sent {len(model.sent) - sent_mark}")
                            await asyncio.sleep(0.01)
                except TimeoutError as exc:
                    raise ScriptError(f"{name}'s model was not sent {after} call(s) within {timeout} s") from exc
                first = await call_stop(False)
                warned = any(e["event"] == STOP_WARNED and e["data"].get("call") == call_segment(calls[0])
                             for e in self._ledger_events()[line_mark:])
                answer = (await call_stop(True)).text if warned else first.text
                for _ in range(3):
                    await asyncio.sleep(0)  # the stopped turn's last steps run
            finally:
                self.control.set_live(parent, False)
        if child.task is not None and not child.task.done():
            # Production's stop awaits the child's task (bounded, then recorded as a failed step): a turn
            # still running once it answered was not ended, whatever its lines say.
            raise AssertionError(f"{name}'s turn is still running after {parent}'s stop answered: {answer}")
        self._check_spent(role, model)
        events = self._ledger_events()[line_mark:]
        results = _tool_results(events, name)
        returned = child.last_report if child.last_report is not filed_before else None
        # Filed: an accepted turn_end in this turn (the ledger's own record), and the report production
        # then holds: the one the registry received, else the newest record the unit wrote this turn, read
        # as its report class (the registry receives nothing from a stopped unit, so it alone proves nothing).
        report = None
        if _accepted_terminal(results):
            kinds = getattr(self._seat(role, seat), "report_models", ())
            written = [(p, kind) for p in self._changed_records(name, before) for kind in kinds[:1]
                       if _stored(p, kind) is not None]
            if returned is not None:
                report = returned
                self._report_files[(role, seat)] = (self._written_record(name, before, report), type(report))
            elif written:
                report = _stored(*written[0])
                self._report_files[(role, seat)] = written[0]
        error = child.last_failure if child.last_failure is not failed_before else None
        stopped = [e["actor"] for e in events if e["event"] == UNIT_STOP
                   and e["data"].get("call") == call_segment(calls[-1])]
        return Stopped(
            turn=TurnResult(
                role=role, unit=name, source=self.source(role, seat), report=report, error=error,
                run_failure=self.control.fatal, events=events, receipts=self.receipts,
                tool_results=results, sent=model.sent[sent_mark:], returned=returned,
                outcome=_outcome(report is not None, error, events, name,
                                 returned if returned is not None else self._failure_handed(role, name, error, events)),
            ),
            warning=first.text if warned else None, answer=answer, stopped=stopped)


    # ── helpers a clause test reads ──

    def evidence_steps(self, role: str) -> list[Any]:
        """Script items through which ``role``'s seat produces evidence of its own: the worker runs a
        toolkit tool on the run's product (a ``result`` receipt), the librarian opens the source's
        paper (a ``paper`` receipt). The reviewer and the lead produce none; they cite what is handed."""
        _check(role)
        if role == "worker":
            product = str(self.product)
            # It reads the stored object the product was reduced from (a pinned record), so what it
            # returns is evidence whose chain reaches the store; the pipeline's tree has no store tool.
            read = {} if self.pipeline else {"src": dict(STORE_RECORD)}
            return [lambda sent: (tool_named(sent, "band_pa_summary"), {"csv_path": product, **read})]
        if role == "librarian":
            return [("search_literature", {"source": "arxiv", "query": QUESTION}), ("read_paper", {"hit": 1})]
        return []

    def file_script(self, role: str, *, claim: str | Callable[[Sent], str] = CLAIM,
                    tool_request: str | None = None) -> list[Any]:
        """The script of a minimal valid filing for ``role``: what its report needs first (the
        librarian's finding needs a document it opened), the report, its briefs, then ``turn_end``.
        The reviewer's report is its report to the human.

        ``claim`` may be a callable of what the write call was sent, for a claim citing a handle the
        turn's own tool results named (``handles_shown``). ``tool_request``: a tool the turn asks
        for in its ``tool_request`` brief (:func:`report_content`, :func:`brief_content`), written after
        its report."""
        write, _, end = report_tools(role)
        opened = self.evidence_steps(role) if role == "librarian" else []
        source = self.source(role)

        def report(sent: Sent) -> tuple[str, dict]:
            text = claim(sent) if callable(claim) else claim
            support = handles_shown(sent, source, "p")[-1:] if role == "librarian" else ()
            return write, {"content": report_content(role, claim=text, support=support,
                                                     tool_request=tool_request)}

        asked = [(write, {"report": "tool_request", "content": brief_content("tool_request", tool_request)})] \
            if tool_request else []
        return [*opened, report, *asked, (end, {"summary": "filed"})]

    def harness_calls(self, role: str) -> list[HarnessCall]:
        """``role``'s harness tools whose return the runtime mints as a navigation receipt, each with
        minimal valid arguments in this run (the product, its folder, a web address, a query, a
        shell command)."""
        arguments = {
            "read_file": {"path": str(self.product)},
            "web_fetch": {"url": "https://example.org/a"}, "web_search": {"query": "band ratios"},
            "text_search": {"query": "band ratios"}, "shell": {"command": "ls"}, "list_env": {}, "use_env": {},
        }
        return [HarnessCall(kind=kind, tool=tool, arguments=dict(arguments[kind]), letter=letter,
                            producer=producer)
                for kind, tool, letter, producer in _HARNESS[_check(role)]]

    def harness_call(self, role: str, kind: str) -> HarnessCall:
        """``role``'s harness tool of ``kind`` (``shell``, ``read_file``, ...); ``LookupError`` when
        the role has none."""
        found = [c for c in self.harness_calls(role) if c.kind == kind]
        if not found:
            raise LookupError(f"the {role} has no {kind} tool")
        return found[0]

    async def peer_result(self, *, seat: int = 1) -> TurnResult:
        """One real turn of worker seat ``seat`` (``workers=2`` or more): it runs a toolkit tool on
        the run's product and files a report citing that result. Its ``handles("r")`` are a peer's
        real toolkit results, minted by the runtime, for a clause on what another unit produced."""
        if not 0 < seat < self.worker_count:
            raise ScriptError(f"peer_result needs worker seat {seat}: open the run with workers={seat + 1}")
        source = self.source("worker", seat)
        claim = lambda sent: f"The band ratio is {{{{{handles_shown(sent, source, 'r')[0]}#/ratio}}}}."  # noqa: E731
        return await self.turn("worker", [*self.evidence_steps("worker"), *self.file_script("worker", claim=claim)],
                               seat=seat)

    def human_files(self, files: dict[str, bytes | str]) -> list[str]:
        """The handles of files the human sends with a reply to the reviewer's report, minted as the
        graph's human node mints them (``mint_reply_attachments``, source ``input``); pass them to the
        reviewer's next turn as ``human_files``."""
        import mimetypes

        from auto_research.hitl.attachments import mint_reply_attachments
        from auto_research.provenance.store import INPUT_SOURCE
        from auto_research.sandbox.workspace import ledger_dir
        from auto_research.schemas import HumanAttachment, HumanResponse

        folder = ledger_dir(self.run_id) / "human_replies" / f"freeze-{uuid.uuid4().hex[:6]}"
        folder.mkdir(parents=True, exist_ok=True)
        attachments = []
        for name, body in files.items():
            path = folder / name
            if isinstance(body, str):
                path.write_text(body, encoding="utf-8")
            else:
                path.write_bytes(body)
            attachments.append(HumanAttachment(path=path, filename=name,
                                               mime_type=mimetypes.guess_type(name)[0] or "application/octet-stream"))
        response = HumanResponse(query_id=f"q-{uuid.uuid4().hex[:8]}", answer="", attachments=attachments)
        return [r.handle for r in mint_reply_attachments(self.receipts, source=INPUT_SOURCE,
                                                         response=response, parent=None)]

    # ── what the run's actors were sent ──

    @property
    def root(self) -> Path:
        """The run's own folder: its runtime dir (``runtime/``), toolkit (``toolkit/``) and
        configuration (``config/``). Everything the run may write lies below it."""
        return self.tmp_path

    def workdir(self, role: str, seat: int = 0) -> Path:
        """``role``'s seat's own working folder in the run (``sandbox.workspace.agent_dir``): the one
        folder its jailed processes may write."""
        from auto_research.sandbox.workspace import agent_dir

        return agent_dir(self.run_id, self.unit(role, seat))

    def colead_calls(self) -> list[Sent]:
        """What each model call of the co-lead (the ``openai`` member) was sent, in order."""
        return list(self.aux["colead"].sent) if self.pipeline else []

    def coder_briefs(self) -> list[str]:
        """Every message the author process was sent, in order."""
        return list(self.coder.briefs) if self.coder is not None else []

    def inbox_of(self, role: str, seat: int = 0) -> list[Text]:
        """The texts waiting for ``role``'s seat (unread), or, for ``"human"``, everything the human
        was sent: each query (``kind="query"``) and each notice (``kind="notice"``), in order."""
        from auto_research.hitl.router import HUMAN

        if role == HUMAN:
            if self.human is None:
                return []
            return [Text(sender=item.asked_by, text=item.message, kind=kind) if kind == "query"
                    else Text(sender="", text=item, kind=kind) for kind, item in self.human.received]
        return [Text(sender=e.sender, text=e.text, handles=tuple(e.handles), kind=e.kind)
                for e in self.control.peek_inbox(self.unit(role, seat))]

    async def repl_writable(self, path: Path | str, *, seat: int = 0) -> bool:
        """Whether worker seat ``seat``'s REPL (the jailed process its toolkit calls run in) may
        write ``path``: the kernel's answer to ``os.access(path, W_OK)``, which honours read-only
        mounts and reads an unmounted path as not writable, asked through production's REPL call
        (``PersistentSandbox.call_tool``) with a standard-library function, so nothing is written.
        Like any call it takes the REPL's pending environment notice; probe before a turn, not
        between a turn's calls."""
        # The worker seat's own REPL (every team unit holds one since row E1, so the run's list of REPLs
        # is not the workers' alone).
        out = await self.workers[seat].sandbox.call_tool("os", "access", {"path": str(path), "mode": os.W_OK})
        if out.get("exit_code") != 0 or out.get("stdout") not in ("True", "False"):
            raise ScriptError(f"the REPL's write probe of {path} did not answer: {out!r}")
        return out["stdout"] == "True"

    async def consume(self, turn: TurnResult, script: Sequence[Any] | None = None) -> Handoff:
        """Hand ``turn``'s outcome to whom production hands it, and run that unit's turn on ``script``
        (default: its minimal filing, :meth:`file_script`).

        A child's filed report, or the runtime's record of its failure, reached its parent's inbox when
        its turn ended (``units.spawn``): the consumer is its parent (a working analyst's: the lead; the
        librarian's and the lead's: the reviewer), whose next turn reads it. A run incident (an
        account-wide failure, a runtime that cannot continue a turn) ends the run instead. The root's
        filed report goes to the human (no unit: ``turn`` is ``None``); an unfiled one ends the run."""
        consumer = self._consumer(turn)
        if consumer in (None, "human"):
            return Handoff(consumer=consumer, turn=None, ended=turn.error if consumer is None else None)
        result = await self.turn(consumer, self.file_script(consumer) if script is None else script,
                                 handed=[turn])
        return Handoff(consumer=consumer, turn=result, ended=None)

    def _consumer(self, turn: TurnResult) -> str | None:
        if turn.role == "reviewer":
            return "human" if turn.report is not None else None
        if turn.run_failure is not None:
            return None  # a run incident: nothing reaches the parent as the child's outcome
        return {"worker": "lead", "librarian": "reviewer", "lead": "reviewer"}[turn.role]

    # ── the ledger ──

    def ledger_events(self) -> list[dict]:
        """Every line of the run's ledger (``monitor.jsonl``) so far, parsed, in order."""
        if self.ledger is None or not self.ledger.is_file():
            return []
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines() if line]

    _ledger_events = ledger_events


def open_run(tmp_path: Path, **opts: Any) -> Run:
    """A :class:`Run` to open with ``async with``; ``opts`` as :class:`Run` takes them."""
    return Run(tmp_path, **opts)


async def run_turn(role: str, script: Sequence[Any] | Callable[[Run], Sequence[Any]], tmp_path: Path,
                   **opts: Any) -> TurnResult:
    """One turn of ``role`` in a fresh run. ``script`` may be a callable taking the open run, for a
    script built from it (``run.file_script``, ``run.evidence_steps``)."""
    async with open_run(tmp_path, **opts) as run:
        return await run.turn(role, script(run) if callable(script) else script)


# ── role-neutral helpers ───────────────────────────────────────────────────────────────────


def take_stop(task: Any) -> bool:
    """Production's receipt of a stop's (or a channel failure's) cancel in the run task
    (``graph.runtime.take_stop``)."""
    from auto_research.graph.runtime import take_stop as production

    return production(task)


@contextlib.asynccontextmanager
async def _held_in_turn(unit: Any):
    """``unit`` held in a turn while the driver stands in for its model: its turn lock taken, the one
    every entry running a turn of a seat takes (``agents.roles._one_turn_at_a_time``: one lock per
    event loop), so the run reads it as a unit in its turn (``Spawner._in_turn``)."""
    loop = asyncio.get_running_loop()
    lock = unit.__dict__.get("_turn_lock")
    if lock is None or lock[0] is not loop:
        lock = unit._turn_lock = (loop, asyncio.Lock())
    async with lock[1]:
        yield


def _check(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"no role {role!r}; the roles are {ROLES}")
    return role


def report_tools(role: str) -> tuple[str, str, str]:
    """``role``'s report tools: (write the whole report, edit it, end the turn)."""
    from auto_research.agents.react import EDIT_REPORT_TOOL, TURN_END_TOOL, WRITE_REPORT_TOOL

    _check(role)
    return WRITE_REPORT_TOOL, EDIT_REPORT_TOOL, TURN_END_TOOL


def report_content(role: str, *, claim: str = CLAIM, support: Sequence[str] = (),
                   tool_request: str | None = None, assign_to: str = "human") -> str:
    """The ``write_report`` text of a complete report for ``role`` whose one claim is ``claim``.

    The reviewer's is its report to the human: its rationale, title, abstract, one section and one key
    finding all ``claim`` (``assign_to``: ``human``, the only receiver since step 6a row S). The others
    declare success with ``claim`` as summary and one finding; the librarian's finding names
    ``support``. ``tool_request`` (a seat that may request a tool): the report states a failed
    outcome; the tool is asked for in the turn's ``tool_request`` brief. A brief is a report of its own
    (CLAUDE.md §9.8), never a block of this one."""
    if _check(role) == "reviewer":
        if assign_to != "human":
            raise ValueError("since step 6a row S the reviewer's report goes to its parent, the human at the "
                             "root; a child is reached by rebrief, never by an assignee")
        return (f"# accepted\ntrue\n# rationale\n{claim}\n# title\nBand ratios\n"
                f"# abstract\n{claim}\n# sections\n## Results\n{claim}\n# key_findings\n- {claim}\n")
    status = "failed" if tool_request else "succeeded"
    text = f"# summary\n{claim}\n# status\n{status}\n# findings\n- {claim}\n"
    if role == "librarian":
        text += "  support: " + ", ".join(support) + "\n"
    return text


#: The signature and the returned keys every tool brief states (user ruling 1, 2026-11-23: both are
#: required on every tool brief, the worker's request and the lead's link alike).
BRIEF_ARGUMENTS = ({"name": "csv_path", "kind": "path"}, {"name": "out_dir", "kind": "output"})
BRIEF_RETURNS = ({"key": "totals", "description": "the summed counts per band"},)


def brief_content(brief: str, text: str) -> str:
    """The ``write_report`` text of a complete brief (``report`` set to ``brief``, CLAUDE.md §9.8):
    ``tool_request`` asks for the tool named ``text``, naming :data:`VALIDATION_RECORD`."""
    if brief == "tool_request":
        return (
            f"# proposed_tool_name\n{text}\n# science_context\nTotal counts per band are the denominator "
            "of every band ratio, and no tool sums them.\n# expected_behavior\nSums each band over the "
            f"rows of a product CSV and writes them as a table.\n# arguments\n{json.dumps(BRIEF_ARGUMENTS[0])}\n"
            f"{json.dumps(BRIEF_ARGUMENTS[1])}\n# returns\n{json.dumps(BRIEF_RETURNS[0])}\n"
            f"# validation_data\n{json.dumps(VALIDATION_RECORD)}\n"
        )
    raise ValueError(f"no brief {brief!r}")


def brief_step(tool: str = NEW_TOOL, *, package: str = "demo_utils") -> tuple[str, dict]:
    """The call that briefs the coding pipeline on one tool: one link, extending ``package``."""
    link = {
        "science_context": "Total counts per band are the denominator of every band ratio.",
        "expected_behavior": (f"{tool}(csv_path, out_dir) sums each band over the rows of a product CSV "
                              "and writes the totals as a declared table."),
        "proposed_tool_name": tool, "target_domain": package, "disposition": "extend_existing",
        "validation_data": [dict(VALIDATION_RECORD)],
        "arguments": [dict(a) for a in BRIEF_ARGUMENTS], "returns": [dict(r) for r in BRIEF_RETURNS],
    }
    return "author_chain", {"links": [link], "rationale": "The analysts need the band totals."}


def submit_step() -> tuple[str, dict]:
    """The call that submits the open coding link to the gate and the co-lead's review."""
    return "submit_for_review", {}


def verdict_document(approved: bool, *, issues: Sequence[str] = (), rationale: str = "",
                     commit_summary: str = "", checks_adequate: bool = True) -> str:
    """The co-lead's verdict as the ``write_report`` document production lays out (RC3)."""
    from auto_research.agents.react import VERDICT_BLOCKS
    from auto_research.agents.report_edit import render

    return render({"approved": approved, "issues": list(issues), "checks_adequate": checks_adequate,
                   "rationale": rationale, "commit_summary": commit_summary}, VERDICT_BLOCKS)


def review_script(approved: bool, *, issue: str = "The test leaves an empty product untested.") -> list[Any]:
    """The co-lead's model calls for one review: a reading turn in prose (which files nothing, so
    the loop asks for the verdict), then one batch that writes its verdict as its report and files
    it with ``turn_end`` (RC3). Two calls, the first replaceable by a reading turn of the test's."""
    document = verdict_document(
        approved, issues=[] if approved else [issue],
        rationale="The change does what the brief asks." if approved else issue,
        commit_summary=f"Add {NEW_TOOL}" if approved else "",
    )
    return ["I read the diff and the gate report.",
            [("write_report", {"content": document}),
             ("turn_end", {"summary": "approved" if approved else "rejected"})]]


def coder_edit(*, passing: bool = True) -> Callable[[str, Path], dict[str, str | None]]:
    """A coder script item adding :data:`NEW_TOOL` to ``demo_utils``: its code, manifest entry and
    test. ``passing=False``: the code sums the wrong column, so the change's own test fails."""

    def edit(message: str, worktree: Path) -> dict[str, str | None]:
        from tests.fixtures import toolkit as fixture

        manifest = worktree / "demo_utils" / "skills" / "__init__.py"
        text = manifest.read_text(encoding="utf-8").rstrip()
        if not text.endswith("}"):
            raise ScriptError("the demo_utils manifest does not end with its dict literal")
        return {
            "demo_utils/lib/demo_totals.py": _NEW_TOOL_LIB % ("high_counts" if passing else "low_counts"),
            "demo_utils/skills/__init__.py": text[:-1] + _NEW_TOOL_ENTRY % fixture.TOOLKIT_NAME + "}\n",
            "demo_utils/tests/test_demo_totals.py": _NEW_TOOL_TEST,
        }

    return edit


#: ``shapes=True``: a tool that copies its product CSV's rows into a declared table (bytes of its own:
#: a header line is added), then returns a failure
#: (``exit_code`` 1): its result and its product are minted flagged ``failed``, and a later call that
#: reads that table descends from it. Arguments: ``csv_path`` (a path), ``out_dir`` (the runtime's).
FAILING_PRODUCT_TOOL = "copy_rows_then_fail"
#: ``shapes=True``: a tool that draws the ratio plot of ``ratios`` (data) and declares two figures:
#: the file it wrote, with a hash of other bytes (:data:`MISDECLARED_CAPTION`), and a file it never
#: wrote (:data:`ABSENT_CAPTION`).
MISDECLARED_FIGURE_TOOL = "plot_misdeclared"
MISDECLARED_CAPTION = "Band ratio per row, declared with a hash of other bytes"
ABSENT_CAPTION = "A figure declared and never written"

_SHAPES_SOURCE = '''\
"""Two tools whose returns the runtime corrects: a product of a call that failed, and figures
declared with a wrong hash or with no file."""

import hashlib
from pathlib import Path

from demo_utils.lib.demo_products import plot_band_ratio


def copy_rows_then_fail(csv_path, out_dir):
    """Copy the product's rows to ``<out_dir>/rows.csv`` under a header line of its own (so its bytes
    are its own), declare it, then report a failed check."""
    table = Path(out_dir) / "rows.csv"
    table.write_text("# copied_by=copy_rows_then_fail\\n" + Path(csv_path).read_text(encoding="utf-8"),
                     encoding="utf-8")
    return {"exit_code": 1, "stdout": "", "stderr": "The rows were copied; the check after the copy failed.",
            "products": [{"path": str(table), "caption": "The product's rows, copied before the check failed"}]}


def plot_misdeclared(ratios, save_path="misdeclared.png"):
    """Draw the ratio plot; declare it with a hash of other bytes, beside a figure never written."""
    out = plot_band_ratio(ratios, save_path)
    (figure,) = out["figures"]
    other = hashlib.sha256(b"bytes other than the figure's").hexdigest()
    return {"stdout": out["stdout"], "figures": [
        dict(figure, sha256=other, caption=%(misdeclared)r),
        dict(figure, path=str(Path(save_path).with_name("never_written.png")), caption=%(absent)r),
    ]}
''' % {"misdeclared": MISDECLARED_CAPTION, "absent": ABSENT_CAPTION}


def _add_shape_tools(root: Path) -> None:
    """Add :data:`FAILING_PRODUCT_TOOL` and :data:`MISDECLARED_FIGURE_TOOL` to the run's own copy of
    the fixture toolkit's ``demo_utils``, committed; the manifest is read and written as data."""
    import pprint

    from auto_research.sandbox.registry import manifest_literal
    from tests.fixtures import toolkit as fixture

    package = root / fixture.PKG_NAME
    manifest = package / "skills" / "__init__.py"
    entries = manifest_literal(manifest.read_text(encoding="utf-8")) or {}
    key = f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.%s"
    module = f"{fixture.PKG_NAME}.lib.demo_shapes"
    entries[key % FAILING_PRODUCT_TOOL] = {
        "module": module, "fn": FAILING_PRODUCT_TOOL,
        "description": "Copies the rows of a reduced product CSV into a table, then reports a failed check.",
        "args_schema": {"type": "object", "properties": {
            "csv_path": {"kind": "path", "type": "string", "description": "Path of the reduced product CSV."},
            "out_dir": {"kind": "output", "shape": "folder", "type": "string",
                        "description": "Folder the copy is written to."},
        }, "required": ["csv_path", "out_dir"]},
    }
    entries[key % MISDECLARED_FIGURE_TOOL] = {
        "module": module, "fn": MISDECLARED_FIGURE_TOOL,
        "description": "Bar plot of per-row band ratios, declared with a wrong hash beside a figure never written.",
        "args_schema": {"type": "object", "properties": {
            "ratios": {"kind": "data", "type": "array", "items": {"type": "number"},
                       "description": "The ratios write_band_table returned."},
            "save_path": {"kind": "output", "shape": "file", "type": "string", "default": "misdeclared.png",
                          "description": "File the PNG is written to."},
        }, "required": ["ratios"]},
    }
    manifest.write_text('"""The AI-half: a pure-data tool manifest (no domain imports)."""\n\n'
                        "TOOL_MANIFEST: dict = " + pprint.pformat(entries, sort_dicts=False) + "\n",
                        encoding="utf-8")
    (package / "lib" / "demo_shapes.py").write_text(_SHAPES_SOURCE, encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "the toolkit with the runtime-corrected shapes")


_STORED_SOURCE = '''\
"""The band summary of a product whose rows were reduced from a stored object."""

from demo_utils.lib.demo_help import summarize


def summarize_stored(csv_path, src=None, min_total_counts=0.0):
    """``summarize`` of ``csv_path``, the rows reduced from the stored object ``src``."""
    return summarize(csv_path, min_total_counts)
'''


def _read_a_record(root: Path) -> None:
    """The run's own copy of the fixture toolkit's ``band_pa_summary`` takes ``src``, the stored object
    its product's rows were reduced from (kind ``record``, optional), committed; the manifest is read
    and written as data."""
    import pprint

    from auto_research.sandbox.registry import manifest_literal
    from tests.fixtures import toolkit as fixture

    package = root / fixture.PKG_NAME
    manifest = package / "skills" / "__init__.py"
    entries = manifest_literal(manifest.read_text(encoding="utf-8")) or {}
    entry = entries[f"{fixture.TOOLKIT_NAME}.{fixture.PKG_NAME}.{fixture.TOOL_NAME}"]
    entry.update(module=f"{fixture.PKG_NAME}.lib.demo_stored", fn="summarize_stored")
    entry["args_schema"]["properties"][store_records.RECORD_ARGUMENT] = dict(store_records.RECORD_SCHEMA)
    manifest.write_text('"""The AI-half: a pure-data tool manifest (no domain imports)."""\n\n'
                        "TOOL_MANIFEST: dict = " + pprint.pformat(entries, sort_dicts=False) + "\n",
                        encoding="utf-8")
    (package / "lib" / "demo_stored.py").write_text(_STORED_SOURCE, encoding="utf-8")
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "the summary reads the stored object its rows came from")


def _drop_store_tools(root: Path) -> None:
    """Take the fixture toolkit's store tools out (``other_utils``: ``count_lines``, ``copy_record``),
    committed, so its tree has no store tool. The manifest is read and written as data."""
    import pprint

    from auto_research.sandbox.registry import manifest_literal
    from tests.fixtures import toolkit as fixture

    package = root / fixture.OTHER_PKG
    manifest = package / "skills" / "__init__.py"
    entries = manifest_literal(manifest.read_text(encoding="utf-8")) or {}
    kept = {name: spec for name, spec in entries.items() if not (
        spec.get("writes") or spec.get("reads")
        or any(arg.get("kind") == "record" for arg in spec["args_schema"]["properties"].values()))}
    if len(kept) == len(entries):
        raise ScriptError("the fixture toolkit's other_utils has no store tool to take out")
    manifest.write_text('"""The AI-half: a pure-data tool manifest (no domain imports)."""\n\n'
                        "TOOL_MANIFEST: dict = " + pprint.pformat(kept, sort_dicts=False) + "\n",
                        encoding="utf-8")
    (package / "lib" / "other_store.py").unlink()
    (package / "tests" / "test_store_tools.py").unlink()
    fixture.git(root, "add", "-A")
    fixture.git(root, "commit", "-qm", "the toolkit without store tools")


def _tool_results(events: list[dict], unit: str) -> list[ToolResultSeen]:
    """Every tool result the unit's agent was answered: the door's (``tool_result``) and, on a
    session, the runtime's own tools' (``runtime_tool_result``, logged by the driver, R3)."""
    from auto_research.harness.runtime import RUNTIME_TOOL_RESULT_EVENT

    ends = (".tool_result", f".{RUNTIME_TOOL_RESULT_EVENT}")
    return [
        ToolResultSeen(name=e["data"].get("tool", ""), text=e["data"].get("text", ""),
                       is_error=bool(e["data"].get("is_error")), call_id=e["data"].get("tool_call_id", ""))
        for e in events if e.get("actor") == unit and e["event"].endswith(ends)
    ]


def tool_named(sent: Sent, suffix: str) -> str:
    """The name of the tool declared on ``sent`` that ends with ``suffix`` (a toolkit tool's name
    carries its toolkit and package)."""
    names = [n for n in sent.tools if n.endswith(suffix)]
    if len(names) != 1:
        raise LookupError(f"{len(names)} declared tools end with {suffix!r}: {sent.tools}")
    return names[0]


def handles_in(text: str, source: str, letter: str) -> list[str]:
    """The whole receipt handles ``<source>:<letter><n>`` in ``text``, first seen first."""
    pattern = rf"(?<![\w.-]){re.escape(source)}:{letter}\d+(?!\d)"
    return list(dict.fromkeys(re.findall(pattern, text)))


def handles_shown(sent: Sent, source: str, letter: str) -> list[str]:
    """The receipt handles ``<source>:<letter><n>`` the tool results on ``sent`` name, first seen first."""
    return handles_in(sent.results_text(), source, letter)


class _FailureRecord:
    """The runtime's record of a child's turn that filed nothing, as its parent is handed it
    (``units.spawn.failure_record``): status ``failed`` and a summary of what ended it."""

    def __init__(self, status: str, summary: str) -> None:
        self.status, self.summary, self.findings = status, summary, []

    def model_dump_json(self) -> str:
        return json.dumps({"status": self.status, "summary": self.summary})


def is_evidence(receipt: Any, unit: str | None = None) -> bool:
    """Production's evidence predicate (``provenance.store.is_evidence``) for a number ``unit`` cites.
    Since step 2 it asks for a toolkit declared in the run's contract and a recorded toolkit commit;
    it is run-wide, so ``unit`` is unused (a unit calls only its own toolkits' tools, and citing is
    scoped by ``ScopedLookup``). A per-unit predicate would change only this function."""
    from auto_research.provenance.store import is_evidence as production

    return production(receipt)


#: What :func:`writability_probe` prints: a line holding exactly one of these.
WRITABLE, NOT_WRITABLE = "FREEZE_WRITABLE", "FREEZE_NOT_WRITABLE"


def writability_probe(path: Path | str) -> str:
    """A shell command that writes nothing and prints whether its shell may write ``path`` (the
    kernel's ``test -w``: read-only mounts and unmounted paths read as not writable). For the
    worker's shell: ``run.harness_call("worker", "shell").step(command=writability_probe(p))``.
    The markers are split by quotes in the command, so only its output carries them whole."""
    import shlex

    head, tail = WRITABLE.split("_", 1), NOT_WRITABLE.split("_", 1)
    return (f'if [ -w {shlex.quote(str(path))} ]; then echo {head[0]}_"{head[1]}"; '
            f'else echo {tail[0]}_"{tail[1]}"; fi')


def probed_writable(text: str) -> bool:
    """What a :func:`writability_probe`'s output says; ``AssertionError`` when it holds neither
    marker (the probe did not run), so a shell that never answered is never read as read-only."""
    lines = {line.strip() for line in text.splitlines()}
    if (WRITABLE in lines) == (NOT_WRITABLE in lines):
        raise AssertionError(f"the writability probe's output holds no single answer: {text!r}")
    return WRITABLE in lines


#: The repository this suite lives in.
REPO = Path(__file__).resolve().parents[2]
#: Folders a snapshot passes over: version control, the test runner's cache, and the editors' and
#: agents' own session folders.
_SNAPSHOT_SKIP = frozenset({".git", ".pytest_cache", ".claude", ".codex", ".agents"})
#: Cache folders a snapshot passes over, relative to each walked root: Vitest rewrites its results there
#: at each run of the web suite (the rest of ``node_modules`` stays in view).
_SNAPSHOT_CACHES = (Path("ui", "web", "node_modules", ".vite"),)


def tree_snapshot(*roots: Path | str) -> dict[str, tuple[int, ...]]:
    """Every entry below ``roots`` (default: :data:`REPO` and this interpreter's ``sys.prefix``, the
    run's analysis environment), links not followed: each file and link with its inode, size,
    modification and change times; each folder by its presence. Passed over: bytecode files and
    their ``__pycache__`` folders' presence (the test process writes them), :data:`_SNAPSHOT_SKIP`
    except the repository's ``.git/config`` and ``.git/hooks/``, :data:`_SNAPSHOT_CACHES` (Vite's cache
    under ``ui/web/node_modules``, which Vitest rewrites), and the repository's ``logs/`` and
    ``tmp_*`` working files (written by the developers' own tools). Compare with :func:`tree_changes`."""
    found: dict[str, tuple[int, ...]] = {}

    def stamp(path: str, folder: bool = False) -> None:
        try:
            st = os.lstat(path)
        except OSError:
            return  # removed while the walk ran
        found[path] = () if folder and not os.path.islink(path) else (
            st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    walks = [Path(r) for r in roots] or [REPO, Path(sys.prefix)]
    if not roots:
        walks.append(REPO / ".git" / "hooks")
        stamp(str(REPO / ".git" / "config"))
    for root in walks:
        caches = {os.path.join(root, c) for c in _SNAPSHOT_CACHES}
        for folder, dirs, files in os.walk(root):
            top = Path(folder) == REPO
            dirs[:] = [d for d in dirs if d == "__pycache__" or d not in _SNAPSHOT_SKIP
                       and not (top and (d == "logs" or d.startswith("tmp_")))
                       and os.path.join(folder, d) not in caches]
            for name in dirs:
                if name != "__pycache__":
                    stamp(os.path.join(folder, name), folder=True)
            for name in files:
                if name.endswith(".pyc") or (top and name.startswith("tmp_")):
                    continue
                stamp(os.path.join(folder, name))
    return found


def tree_changes(before: dict[str, tuple[int, ...]], after: dict[str, tuple[int, ...]]) -> list[str]:
    """The files added (``+``), removed (``-``) or changed (``~``) between two :func:`tree_snapshot`s."""
    return sorted([*(f"+ {p}" for p in after.keys() - before.keys()),
                   *(f"- {p}" for p in before.keys() - after.keys()),
                   *(f"~ {p}" for p in before.keys() & after.keys() if before[p] != after[p])])


def _stored(path: Path, report_type: type) -> Any | None:
    """The report a report record holds (its last line), or ``None`` when it holds none."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        return report_type.model_validate_json(lines[-1]) if lines else None
    except (OSError, ValueError):
        return None


# ── the coding chain, end to end ───────────────────────────────────────────────────────────


@dataclass
class Chain:
    """One link of the lead's coding pipeline driven to its end, and what the toolkit's repository
    holds after the run closed. Shared between tests (``approved_chain``): read it, never change it."""

    run: Run
    """The closed run: its receipts (``run.receipts``), its faked actors' records (``run.coder``), its toolkit (``run.toolkit_root``)."""
    worker: TurnResult
    """The worker's turn that asked for :data:`NEW_TOOL`."""
    lead: TurnResult
    """The lead's turn: the brief, the submissions, its filing."""
    head: str
    """The authoring branch's tip before the lead's turn."""
    log: list[str]
    """``<sha> <subject>`` of each commit on the checked-out branch since ``head``."""
    status: str
    """``git status --porcelain`` of the toolkit after the run."""
    branch: str
    """The toolkit's checked-out branch after the run."""
    tips: dict[str, str]
    """Every branch of the toolkit's repository and its tip after the run (:data:`TRUSTED_BRANCH` too)."""
    providers: tuple[str, str | None]
    """The coder's vendor, and the vendor of the co-lead member whose provider network answered a
    review (``None`` when no review ran)."""
    colead_members: tuple[str, ...]
    """The vendors of the co-lead group's members, in order (``pipeline_colead``)."""
    holder: str = "lead"
    """The role whose seat held the grant and drove the link (``run_chain(holder=)``); with another
    role than the lead, ``worker`` and ``lead`` are both its one turn."""

    @property
    def root(self) -> Path:
        return self.run.toolkit_root


async def run_chain(tmp_path: Path, *, passing: bool = True, approved: bool | None = True,
                    colead: Sequence[Any] | None = None, submits: int | None = None,
                    colead_members: Sequence[str] = ("openai",), holder: str = "lead",
                    config: Mapping[str, Any] | None = None) -> Chain:
    """Run one coding link of the lead's pipeline (``pipeline=True``, submission cap one): a worker
    asks for :data:`NEW_TOOL`; the lead briefs it, submits, and files; the coder writes it
    (``passing=False``: its own test fails); the co-lead reviews what the gate passed (``approved``,
    or the script ``colead``). ``submits``: how many submissions the lead's script makes (default:
    one when the link commits, two otherwise, the second closing the link at the cap).
    ``colead_members``: the co-lead group's vendors (``Run``'s ``pipeline_colead``). ``holder``: the
    role whose seat holds the grant (``Run``'s ``holder``, row K6); another role than the lead opens the
    chain itself in one turn of its own, unprompted, with no worker's request before it. ``config``: settings
    over the run's (``orchestration.yaml``), the submission cap of one included."""
    from tests.fixtures.toolkit import git

    commits = passing and bool(approved)
    async with open_run(tmp_path, pipeline=True, config={"tool_author_submit_cap": 1, **(config or {})},
                        pipeline_colead=colead_members, holder=holder) as run:
        count = submits if submits is not None else (1 if commits else 2)
        scripts = dict(
            coder=[coder_edit(passing=passing)],
            colead=colead if colead is not None else (review_script(bool(approved)) if passing else []),
        )
        if run.holder == "lead":
            worker = await run.turn("worker", run.file_script("worker", tool_request=NEW_TOOL))
            head = git(run.toolkit_root, "rev-parse", "HEAD").strip()
            lead = await run.turn(
                "lead", [brief_step(), *(submit_step() for _ in range(count)), *run.file_script("lead")],
                handed=[worker], **scripts)
        else:
            head = git(run.toolkit_root, "rev-parse", "HEAD").strip()
            worker = lead = await run.turn(
                run.holder, [brief_step(), *(submit_step() for _ in range(count)), *run.file_script(run.holder)],
                **scripts)
        from auto_research.models import resolve

        # The co-lead's script serves only the openai member; any other member's call fails the turn.
        providers = (resolve("coder").handles[0].config.provider, "openai" if run.colead_calls() else None)
    root = run.toolkit_root
    return Chain(
        run=run, worker=worker, lead=lead, head=head,
        log=git(root, "log", "--format=%H %s", f"{head}..HEAD").strip().splitlines(),
        status=git(root, "status", "--porcelain").strip(),
        branch=git(root, "rev-parse", "--abbrev-ref", "HEAD").strip(),
        tips=run.branch_tips(), providers=providers, colead_members=run.pipeline_colead, holder=run.holder,
    )
