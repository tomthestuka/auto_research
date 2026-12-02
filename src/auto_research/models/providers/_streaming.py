"""What every streaming chat adapter shares: its two time limits and the stream's own failures.

Every adapter (Anthropic and the Responses dialect) streams its call, so a long-thinking answer
arrives as events and a dead connection shows as silence, never as a cut-off request. Two limits
bound one attempt (``env.model_call_timeouts``, config ``orchestration.yaml``):

- **silence**: the HTTP client's timeout, applied to every phase (connect, send, each read), so a
  stream that sends no byte for that long raises the SDK's timeout error;
- **attempt**: a backstop on the whole attempt (:func:`within_attempt`), raising
  :class:`AttemptTimeout`.

Both, and a stream that closes before its terminal event (:class:`StreamInterrupted`), are
transient for ``models.retry``. An error the vendor sends *inside* a stream that opened with HTTP
200 is a :class:`StreamErrorEvent` carrying the status its error type stands for in that vendor's
documentation, so the retry policy classifies it as it would the same error before the stream.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

_T = TypeVar("_T")


class StreamErrorEvent(Exception):
    """A vendor's ``error`` event (or failed terminal event) inside a stream that opened with 200.

    ``status_code`` is the HTTP status the vendor documents for that error type, ``None`` when it
    documents none (then not transient); ``type`` and ``code`` are the vendor's own words, read by
    the key-scoped rules in ``models.retry``.
    """

    def __init__(self, message: str, *, status_code: int | None, type: str | None = None,
                 code: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.type = type
        self.code = code


class StreamInterrupted(ConnectionError):
    """The stream ended before the vendor's terminal event: a dropped connection (transient)."""


class AttemptTimeout(TimeoutError):
    """One streamed attempt ran past ``model_attempt_timeout_s`` (transient)."""


def timeouts() -> tuple[float, float]:
    """``(silence_s, attempt_s)`` read per call, so a test or a config edit takes effect at once."""
    from auto_research.env import model_call_timeouts

    limits = model_call_timeouts()
    return limits.silence_s, limits.attempt_s


def bill_partial(exc: BaseException, usage: object) -> None:
    """Put the usage a failed attempt's stream reported on ``exc`` as ``billed_usage``, which
    ``observability.traced_model_call`` books on the ledger as a failed attempt (user ruling
    2026-12-02). An exception that already carries one keeps it."""
    if usage is not None and getattr(exc, "billed_usage", None) is None:
        try:
            exc.billed_usage = usage  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — an exception that takes no attribute books nothing
            pass


async def within_attempt(attempt_s: float, run: Callable[[], Awaitable[_T]]) -> _T:
    """Await ``run()`` under the per-attempt backstop; past it, :class:`AttemptTimeout`."""
    deadline = asyncio.timeout(attempt_s)
    try:
        async with deadline:
            return await run()
    except TimeoutError as exc:
        if not deadline.expired():
            raise
        raise AttemptTimeout(
            f"one model call attempt ran past {attempt_s:.0f} s (model_attempt_timeout_s)"
        ) from exc
