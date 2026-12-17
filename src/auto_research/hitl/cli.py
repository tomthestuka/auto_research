"""Attended-terminal human handler (CLAUDE.md §9.8).

The stdin connector for a CLI/interactive run. ``run_research`` and the CLI never call
``input()`` themselves — only this handler does, behind the ``HumanHandler`` interface.

The query body is Markdown (the raising LLM composes it); ``rich`` renders it to the
terminal so headings, bullet lists, and fenced code read cleanly. ``rich`` degrades to
plain text on a non-tty (captured streams, tests), so it never garbles a redirected log.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import sys
import threading
import weakref

from rich.console import Console
from rich.markdown import Markdown
from rich.rule import Rule

from auto_research.hitl.resolve import response_timeout_s
from auto_research.schemas import HumanQuery, HumanResponse


def _render(query: HumanQuery) -> None:
    """Render the query to stderr as a titled, Markdown-formatted block."""
    console = Console(stderr=True)
    console.print(Rule(f"HUMAN INPUT NEEDED · {query.kind} · from {query.sender_label}"))
    console.print(Markdown(query.message))
    console.print(Rule())
    print("> ", end="", file=sys.stderr, flush=True)


#: The one read of the terminal in flight, shared by every question (step 6b row H review, finding 3): a
#: question the UI answered leaves its read waiting, and the next question takes that read's line instead
#: of starting a second reader that would lose the person's next answer to the first.
_line_read: concurrent.futures.Future | None = None
_line_lock = threading.Lock()


def _stdin_read() -> concurrent.futures.Future:
    """The read in flight, or a new one: ``input()`` on a daemon thread, its line (or error) on the future."""
    global _line_read
    with _line_lock:
        if _line_read is None or _line_read.done():
            read: concurrent.futures.Future = concurrent.futures.Future()

            def _read() -> None:
                try:
                    read.set_result(input())
                except BaseException as exc:  # noqa: BLE001 — handed to whoever waits on the read
                    read.set_exception(exc)

            threading.Thread(target=_read, name="hitl-stdin", daemon=True).start()
            _line_read = read
        return _line_read


async def _read_stdin_line() -> str:
    """Read one line from the terminal on a thread the interpreter will abandon at exit.

    ``asyncio.to_thread`` would put this on the **default executor**, whose workers are non-daemon
    and which ``concurrent.futures.thread._python_exit`` joins with no timeout and no daemon check
    (bpo-39812). The timeout below then fired correctly and the process still hung forever on the
    orphaned ``input()`` — measured 2026-09-12, the same class of defect as the Codex coder's
    notification poll (CLAUDE.md §13).

    Nothing can interrupt a thread parked in a read on stdin: closing the descriptor from another
    thread is not guaranteed to wake the reader and risks the number being reused underneath it,
    ``dup2`` does not touch a reader already inside ``read()``, and PEP 475 retries a signalled
    syscall. So this does not try to reach the thread — it stops depending on it. A daemon thread
    is abandoned at exit rather than joined, so an unanswered prompt costs nothing after the
    timeout returns. A read a timed-out or UI-answered question left waiting serves the next
    question (:func:`_stdin_read`); a line typed while no question waits is dropped.
    """
    loop = asyncio.get_running_loop()
    answered: asyncio.Future[str] = loop.create_future()

    def _settle(read: concurrent.futures.Future) -> None:
        # The timeout (or the UI's answer) cancels this future while the read is still waiting, so a
        # line arriving afterwards must land on a no-op rather than an InvalidStateError.
        if answered.done():
            return
        exc = read.exception()
        if exc is not None:
            answered.set_exception(exc)
        else:
            answered.set_result(read.result())

    def _hand_over(read: concurrent.futures.Future) -> None:
        try:
            loop.call_soon_threadsafe(_settle, read)
        except RuntimeError:
            # The loop is gone (the run ended while this prompt was unanswered). Nothing to tell.
            return

    _stdin_read().add_done_callback(_hand_over)
    return await answered


#: The terminal's turn, one per event loop (made lazily in the running loop; an ``asyncio.Lock`` serves one
#: loop): the questions open at once are shown and answered one at a time, in the order asked.
_turns: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _turn() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _turns.get(loop)
    if lock is None:
        lock = _turns[loop] = asyncio.Lock()
    return lock


async def cli_stdin_handler(query: HumanQuery) -> HumanResponse:
    """Prompt the attended terminal for an answer and return it (blocking, off-thread).

    One question at a time (main's ruling, 2026-12-17): a question waits for the terminal's turn
    (:func:`_turn`, first come first served), then is shown, and a line answers only the question
    shown; a question that ends (answered, from the UI too: the edge cancels this call; timed out)
    frees the terminal for the next. Waits at most ``response_timeout_s()`` (shared across all HITL
    channels) from when it is shown before raising ``TimeoutError`` — so even an attended terminal
    no longer hangs the run forever, and since 2026-09-12 a timed-out prompt no longer hangs the
    **process** either (see :func:`_read_stdin_line`).
    """
    async with _turn():
        _render(query)
        answer = await asyncio.wait_for(_read_stdin_line(), timeout=response_timeout_s())
    return HumanResponse(query_id=query.id, answer=answer.strip(), source="cli")
