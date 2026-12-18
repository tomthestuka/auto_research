"""Module small_defects, row 4 (user ruling 2026-12-17; main's ruling: option 1, prompt_toolkit): the attended
terminal answers only the question that was shown when a line's typing began. The terminal reads through
prompt_toolkit's prompt (its buffer tells whether typing has begun); a question closed meanwhile (answered from the
browser) hands the terminal on: with nothing typed, the next question is shown at once and the next line answers it;
with typing begun, the line, once entered, reaches the closed question's asker as a steer (``steer_command``, as a
Telegram reply-to a closed question does, main's ruling (b)) with the run's reply printed, and only then is the next
question shown fresh. Before the run takes commands such a line is refused with a notice.

The person's keystrokes come through prompt_toolkit's own test seam (``create_pipe_input`` in an app session with a
``DummyOutput``); the questions go through production's ``HumanEdge``, the UI's answer through ``HumanEdge.answer``;
the steer's recipient is a real ``RunControl`` inbox. On today's code (a blocking ``input()``) the keystrokes never
reach the terminal's read, so each test fails: that read is the defect's cause."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import pytest

from auto_research.run_control import RunControl
from auto_research.schemas import HumanQuery
from tests.test_hitl_announce import _context, _kinds


def _terminal(run: Callable, monkeypatch) -> tuple:
    """Run ``run(handler, keys, shown)`` (a coroutine function) with the person's keyboard a prompt_toolkit pipe:
    ``keys(text)`` types ``text`` (``\\r`` is Enter), ``shown`` lists each question's message as the terminal shows
    it (``cli._render``)."""
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from auto_research.hitl import cli

    shown: list[str] = []
    real = cli._render
    monkeypatch.setattr(cli, "_render", lambda query: (shown.append(query.message), real(query)))
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        return asyncio.run(run(cli.TerminalHandler(), pipe.send_text, shown))


async def _until(condition: Callable[[], bool], what: str) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never: {what}")


def _questions():
    return (HumanQuery(message="Q1: which band?", asked_by="a1"),
            HumanQuery(message="Q2: which model?", asked_by="reviewer"))


def test_a_typed_line_answers_the_question_shown(monkeypatch):
    """One question, one line: the line answers it, from the terminal."""
    async def run(handler, keys, shown):
        from auto_research.hitl.edge import HumanEdge

        edge = HumanEdge(handler)
        task = asyncio.create_task(edge(HumanQuery(message="Q1: which band?", asked_by="a1")))
        await _until(lambda: shown == ["Q1: which band?"], "the question shown")
        keys("2-8 keV\r")
        return await asyncio.wait_for(task, 5)

    response = _terminal(run, monkeypatch)
    assert (response.answer, response.source) == ("2-8 keV", "cli")


def test_a_question_answered_from_the_browser_before_any_typing_hands_the_terminal_to_the_next(monkeypatch):
    """Nothing typed when the browser answers the shown question: the next question is shown at once and the next
    line answers it; no agent's inbox receives anything."""
    async def run(handler, keys, shown):
        from auto_research.hitl.edge import HumanEdge

        control = RunControl()
        handler.attach_commands(_context(control))
        edge = HumanEdge(handler)
        q1, q2 = _questions()
        one = asyncio.create_task(edge(q1))
        await _until(lambda: shown == [q1.message], "the first question shown")
        two = asyncio.create_task(edge(q2))
        assert edge.answer(q1.id, "from the browser") == (True, "")
        first = await asyncio.wait_for(one, 5)
        await _until(lambda: shown == [q1.message, q2.message], "the second question shown at once")
        keys("a power law\r")
        second = await asyncio.wait_for(two, 5)
        return first, second, _kinds(control)

    first, second, inboxes = _terminal(run, monkeypatch)
    assert (first.answer, first.source) == ("from the browser", "ui")
    assert (second.answer, second.source) == ("a power law", "cli")
    assert all(entries == [] for entries in inboxes.values()), inboxes


def test_a_line_whose_typing_began_before_the_browser_answered_reaches_that_asker_as_a_steer(monkeypatch, capsys):
    """The person is typing for Q1 when the browser answers it: the line, once entered, answers no question; it
    reaches Q1's asker as a steer, and the run's reply is printed; only then is Q2 shown, fresh, and the next line
    answers Q2."""
    async def run(handler, keys, shown):
        from auto_research.hitl.edge import HumanEdge

        control = RunControl()
        handler.attach_commands(_context(control))
        edge = HumanEdge(handler)
        q1, q2 = _questions()
        one = asyncio.create_task(edge(q1))
        await _until(lambda: shown == [q1.message], "the first question shown")
        two = asyncio.create_task(edge(q2))
        keys("use the 2-8")  # typing began, no Enter yet
        await asyncio.sleep(0.2)
        assert edge.answer(q1.id, "from the browser") == (True, "")
        await asyncio.wait_for(one, 5)
        await asyncio.sleep(0.2)
        before_enter = list(shown)
        keys(" keV band\r")
        await _until(lambda: control.peek_inbox("a1"), "the steer put in a1's inbox")
        await _until(lambda: shown == [q1.message, q2.message], "the second question shown after the line")
        keys("a power law\r")
        second = await asyncio.wait_for(two, 5)
        return before_enter, second, _kinds(control)

    before_enter, second, inboxes = _terminal(run, monkeypatch)
    assert before_enter == ["Q1: which band?"], before_enter  # Q2 waits for the line typed for Q1
    assert inboxes["a1"] == [("steer", "use the 2-8 keV band")], inboxes
    assert inboxes["reviewer"] == inboxes["analyst_lead"] == [], inboxes
    assert (second.answer, second.source) == ("a power law", "cli")
    told = capsys.readouterr().err
    assert "a1" in told and "steer" in told.lower(), told


def test_such_a_line_before_the_run_takes_commands_is_refused_with_a_notice(monkeypatch, capsys):
    """The same line before the run attached its commands (the launch ping is asked then): it reaches nobody, the
    terminal says so, and the next question is shown and answered by the next line."""
    async def run(handler, keys, shown):
        from auto_research.hitl.edge import HumanEdge

        edge = HumanEdge(handler)
        q1, q2 = _questions()
        one = asyncio.create_task(edge(q1))
        await _until(lambda: shown == [q1.message], "the first question shown")
        two = asyncio.create_task(edge(q2))
        keys("use the 2-8")
        await asyncio.sleep(0.2)
        assert edge.answer(q1.id, "from the browser") == (True, "")
        await asyncio.wait_for(one, 5)
        keys(" keV band\r")
        await _until(lambda: shown == [q1.message, q2.message], "the second question shown after the line")
        keys("a power law\r")
        return await asyncio.wait_for(two, 5)

    second = _terminal(run, monkeypatch)
    assert (second.answer, second.source) == ("a power law", "cli")
    assert "reached nobody" in capsys.readouterr().err


def test_a_question_that_times_out_frees_the_terminal_for_the_next(monkeypatch):
    """The response window still bounds a shown question (``response_timeout_s``): it raises ``TimeoutError`` and the
    next question is shown and answered."""
    from auto_research.hitl import cli

    monkeypatch.setattr(cli, "response_timeout_s", lambda: 0.3)

    async def run(handler, keys, shown):
        q1, q2 = _questions()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(handler(q1), 5)
        task = asyncio.create_task(handler(q2))
        await _until(lambda: shown == [q1.message, q2.message], "the second question shown")
        keys("a power law\r")
        return await asyncio.wait_for(task, 5)

    response = _terminal(run, monkeypatch)
    assert response.answer == "a power law"


def test_a_line_left_unentered_for_a_closed_question_is_not_sent_after_the_window(monkeypatch, capsys):
    """Review F1 (main's ruling): the person types for Q1 and walks away; the browser answers Q1. The held line waits
    at most ``response_timeout_s`` from the close; then it is not sent (the terminal says so, no inbox receives
    it) and Q2 is shown, so a half-typed line never holds the terminal for ever."""
    from auto_research.hitl import cli

    monkeypatch.setattr(cli, "response_timeout_s", lambda: 0.5)

    async def run(handler, keys, shown):
        from auto_research.hitl.edge import HumanEdge

        control = RunControl()
        handler.attach_commands(_context(control))
        edge = HumanEdge(handler)
        q1, q2 = _questions()
        one = asyncio.create_task(edge(q1))
        await _until(lambda: shown == [q1.message], "the first question shown")
        two = asyncio.create_task(edge(q2))
        keys("use the 2-8")  # typing began; Enter never comes
        await asyncio.sleep(0.2)
        assert edge.answer(q1.id, "from the browser") == (True, "")
        await asyncio.wait_for(one, 5)
        closed = time.monotonic()
        await _until(lambda: shown == [q1.message, q2.message], "the second question shown")
        waited = time.monotonic() - closed
        keys("a power law\r")
        second = await asyncio.wait_for(two, 5)
        return waited, second, _kinds(control)

    waited, second, inboxes = _terminal(run, monkeypatch)
    assert waited < 3, waited  # the window (0.5 s) and the prompt's teardown, not for ever
    assert all(entries == [] for entries in inboxes.values()), inboxes
    assert (second.answer, second.source) == ("a power law", "cli")
    assert "That line was not sent" in capsys.readouterr().err


def test_the_runs_close_ends_a_held_line_unsent_with_a_notice(monkeypatch, capsys):
    """Review F3 (main's ruling): a line typed for a closed question is still held when the run closes its human
    channel (production's close, ``graph.runtime._close_connector``): it is not sent, the terminal says so, and an
    Enter afterwards reaches no inbox."""
    async def run(handler, keys, shown):
        from auto_research.graph.runtime import _close_connector
        from auto_research.hitl.edge import HumanEdge

        control = RunControl()
        handler.attach_commands(_context(control))
        edge = HumanEdge(handler)
        q1, _ = _questions()
        one = asyncio.create_task(edge(q1))
        await _until(lambda: shown == [q1.message], "the question shown")
        keys("use the 2-8")
        await asyncio.sleep(0.2)
        assert edge.answer(q1.id, "from the browser") == (True, "")
        await asyncio.wait_for(one, 5)
        await _close_connector(edge, None)
        keys(" keV band\r")
        await asyncio.sleep(0.3)
        return _kinds(control)

    inboxes = _terminal(run, monkeypatch)
    assert all(entries == [] for entries in inboxes.values()), inboxes
    assert "That line was not sent: the run ended" in capsys.readouterr().err
