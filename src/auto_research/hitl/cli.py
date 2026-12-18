"""Attended-terminal human handler (CLAUDE.md §9.8).

The stdin connector for a CLI/interactive run. ``run_research`` and the CLI never read the terminal
themselves — only this handler does, behind the ``HumanHandler`` interface.

The query body is Markdown (the raising LLM composes it); ``rich`` renders it to the
terminal so headings, bullet lists, and fenced code read cleanly. ``rich`` degrades to
plain text on a non-tty (captured streams, tests), so it never garbles a redirected log.

The answer is read by prompt_toolkit's prompt (``PromptSession.prompt_async``) on the run's event loop: it is
cancellable, and its buffer tells whether typing has begun (user ruling 2026-12-17: a typed line answers only the
question shown when its typing began). No thread reads the terminal, so a prompt nobody answers holds nothing at
the process's exit.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import weakref
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import create_output
from rich.console import Console
from rich.markdown import Markdown
from rich.rule import Rule

from auto_research.hitl.resolve import response_timeout_s
from auto_research.schemas import HumanQuery, HumanResponse

logger = logging.getLogger(__name__)


def _render(query: HumanQuery) -> None:
    """Render the query to stderr as a titled, Markdown-formatted block."""
    console = Console(stderr=True)
    console.print(Rule(f"HUMAN INPUT NEEDED · {query.kind} · from {query.sender_label}"))
    console.print(Markdown(query.message))
    console.print(Rule())


#: The terminal's turn, one per event loop (made lazily in the running loop; an ``asyncio.Lock`` serves one
#: loop): the questions open at once are shown and answered one at a time, in the order asked.
_turns: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _turn() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _turns.get(loop)
    if lock is None:
        lock = _turns[loop] = asyncio.Lock()
    return lock


#: The prompt's raw mode makes Ctrl-C a keystroke; it interrupts the run as it does at the terminal otherwise.
_keys = KeyBindings()
_keys.add("c-c")(lambda event: signal.raise_signal(signal.SIGINT))


class TerminalHandler:
    """The attended terminal's ``HumanHandler``: ``await handler(query) -> HumanResponse`` (source ``cli``).

    One question at a time (main's ruling, 2026-12-17): a question waits for the terminal's turn (:func:`_turn`,
    first come first served), then is shown and prompted for; the line entered answers it. It waits at most
    ``response_timeout_s()`` from when it is shown, then raises ``TimeoutError``. A question that closes while
    shown (answered from the UI: the edge cancels this call; or timed out): with nothing typed, the prompt ends
    and the terminal goes to the next question; with typing begun, the prompt stays, and the line, once entered,
    answers no question: it goes to the closed question's asker as a steer (:meth:`_pass_on`); only then is the
    next question shown.
    """

    def __init__(self) -> None:
        self._ctx: Any = None
        self._lines: set[asyncio.Task] = set()  # lines typed for a closed question, waiting for their Enter

    def attach_commands(self, ctx: Any) -> None:
        """Wire the run-scoped command context: a line typed for a closed question steers its asker."""
        self._ctx = ctx

    async def __call__(self, query: HumanQuery) -> HumanResponse:
        turn = _turn()
        await turn.acquire()
        prompt: asyncio.Future[str] | None = None
        try:
            # The prompt shows where the question is (stderr), so a redirected stdout stays the run's own.
            session: PromptSession[str] = PromptSession(key_bindings=_keys, output=create_output(sys.stderr))
            _render(query)
            prompt = asyncio.ensure_future(session.prompt_async(
                "> ", handle_sigint=False, set_exception_handler=False))  # the run's own, left in place
            answer = await asyncio.wait_for(asyncio.shield(prompt), timeout=response_timeout_s())
        except (asyncio.CancelledError, TimeoutError):
            if prompt is not None and session.default_buffer.text:  # typing began: the line keeps the turn
                line = asyncio.ensure_future(self._closed_line(prompt, query, turn))
                self._lines.add(line)
                line.add_done_callback(self._line_done)
                prompt = turn = None
            raise
        finally:
            if turn is not None:
                await _end(prompt, turn)
        return HumanResponse(query_id=query.id, answer=answer.strip(), source="cli")

    async def _closed_line(self, prompt: asyncio.Future[str], query: HumanQuery, turn: asyncio.Lock) -> None:
        """Wait for the line typed for ``query`` (closed meanwhile) at most ``response_timeout_s()`` from the close,
        pass it on, then free the terminal. A line not entered within the window, or still held when the run
        closes (:meth:`aclose`), is not sent, and the terminal says so."""
        window = response_timeout_s()
        try:
            text = (await asyncio.wait_for(asyncio.shield(prompt), timeout=window)).strip()
        except TimeoutError:
            print(f"That line was not sent: its question was closed and the line was not entered within "
                  f"{window:g} s.", file=sys.stderr, flush=True)
            await _end(prompt, turn)
            return
        except asyncio.CancelledError:
            print("That line was not sent: the run ended.", file=sys.stderr, flush=True)
            await _end(prompt, turn)
            raise
        try:
            await self._pass_on(text, query.asked_by)
        finally:
            await _end(prompt, turn)

    async def _pass_on(self, text: str, asker: str) -> None:
        """A line typed for a closed question: to its asker as a steer (``hitl.commands.steer_command``, as a
        Telegram reply-to a closed question), the run's reply printed; before the run attached its commands,
        refused with a notice."""
        if self._ctx is None:
            print("That line reached nobody: its question was closed meanwhile and the run is not taking "
                  "messages yet.", file=sys.stderr, flush=True)
            return
        from auto_research.hitl.commands import steer_command

        reply = await steer_command(self._ctx, asker, text, source="cli")
        print(str(reply), file=sys.stderr, flush=True)

    async def aclose(self) -> None:
        """The run ends (``graph.runtime._close_connector``): a line still held for a closed question is not sent;
        its prompt ends and the terminal is freed."""
        held = list(self._lines)
        for line in held:
            line.cancel()
        await asyncio.gather(*held, return_exceptions=True)

    def _line_done(self, task: asyncio.Task) -> None:
        """Forget a finished line; one that failed is logged, never silent."""
        self._lines.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("terminal line not passed on: %r", task.exception())


async def _end(prompt: asyncio.Future[str] | None, turn: asyncio.Lock) -> None:
    """End ``prompt`` (a no-op once it returned) and wait for prompt_toolkit to restore the terminal, then free
    the terminal's turn."""
    try:
        if prompt is not None:
            prompt.cancel()
            await asyncio.gather(prompt, return_exceptions=True)
    finally:
        turn.release()

