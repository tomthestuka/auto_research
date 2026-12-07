"""WhatsApp human handler over Twilio (CLAUDE.md §9.8) — **DEPRECATED**.

Two-way without a public webhook: send the query via the Twilio REST API, then **poll**
``messages.list`` for the human's inbound reply (decision #2 in the step-5 plan). A blocking
``HumanHandler`` — it hangs-and-waits up to ``timeout_s``.

**Deprecated:** Twilio bills per message, which is a poor fit for an agent HITL channel that
may raise many clarifications in a run. Prefer ``human_channel='slack'`` (free, richer
rendering) or ``'cli'`` (attended terminal). Kept functional for now; it sends the query's
Markdown ``message`` body as-is (WhatsApp renders a near-subset of Markdown), with no per-
channel polish. See CLAUDE.md §13.

The Twilio ``Client`` is injectable so the send/poll logic is unit-testable with a fake
(no network, no ``twilio`` dependency in tests).
"""

from __future__ import annotations

import asyncio
import os
import warnings
from datetime import UTC, datetime, timedelta
from typing import Any

from auto_research.hitl.resolve import response_timeout_s
from auto_research.schemas import HumanQuery, HumanResponse


def _wa(number: str) -> str:
    """Ensure a number carries the Twilio ``whatsapp:`` channel prefix."""
    number = number.strip()
    return number if number.startswith("whatsapp:") else f"whatsapp:{number}"


class WhatsAppHandler:
    """A ``HumanHandler`` that asks over WhatsApp and polls Twilio for the reply."""

    #: The environment variables the connector reads (the numbers it sends from and to, the Twilio
    #: account and API key): the one list its reads and ``run_access.channels`` name.
    FROM_ENV = "TWILIO_WHATSAPP_FROM"
    TO_ENV = "WHATSAPP_TO"
    ACCOUNT_ENV = "TWILIO_ACCOUNT_SID"
    KEY_SID_ENV = "TWILIO_API_KEY_SID"
    KEY_SECRET_ENV = "TWILIO_API_KEY_SECRET"
    ENV_VARS = (FROM_ENV, TO_ENV, ACCOUNT_ENV, KEY_SID_ENV, KEY_SECRET_ENV)

    def __init__(
        self,
        *,
        client: Any | None = None,
        from_number: str | None = None,
        to_number: str | None = None,
        timeout_s: float | None = None,
        poll_interval_s: float = 5.0,
    ) -> None:
        from_number = from_number or os.environ.get(self.FROM_ENV)
        to_number = to_number or os.environ.get(self.TO_ENV)
        if not from_number or not to_number:
            raise RuntimeError(
                f"WhatsApp connector needs {self.FROM_ENV} and {self.TO_ENV} "
                f"(and {self.ACCOUNT_ENV} / {self.KEY_SID_ENV} / {self.KEY_SECRET_ENV} for the "
                "Twilio client — API-key auth, not the root Auth Token)."
            )
        warnings.warn(
            "The WhatsApp/Twilio HITL connector is deprecated (it bills per message); prefer "
            "human_channel='slack' or 'cli'. See CLAUDE.md §13.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.from_number = _wa(from_number)
        self.to_number = _wa(to_number)
        # Default to the shared cross-channel human-response window (orchestration.yaml).
        self.timeout_s = timeout_s if timeout_s is not None else response_timeout_s()
        self.poll_interval_s = poll_interval_s
        self.client = client if client is not None else _build_twilio_client()

    def _body(self, query: HumanQuery) -> str:
        head = f"[auto_research · {query.kind} · {query.sender_label}]"
        return f"{head}\n\n{query.message}\n\n(reply to this message)"

    async def __call__(self, query: HumanQuery) -> HumanResponse:
        # A small back-dated cutoff avoids clock-skew dropping a fast reply.
        sent_at = datetime.now(UTC) - timedelta(seconds=2)
        try:
            await asyncio.to_thread(
                self.client.messages.create,
                from_=self.from_number,
                to=self.to_number,
                body=self._body(query),
            )
        except Exception as exc:  # noqa: BLE001 — translate Twilio/transport errors into a directive
            status = getattr(exc, "status", None) or getattr(exc, "code", None)
            if status == 401:
                fix = (
                    "Twilio rejected the credentials (HTTP 401). The Twilio API Key SID is sent as "
                    "the auth username — verify TWILIO_API_KEY_SID, TWILIO_API_KEY_SECRET and "
                    "TWILIO_ACCOUNT_SID in .env (a present-but-wrong value still 401s)"
                )
            else:
                fix = (
                    f"verify the Twilio credentials and that TWILIO_WHATSAPP_FROM "
                    f"({self.from_number!r}) and WHATSAPP_TO ({self.to_number!r}) are valid "
                    "WhatsApp-enabled numbers, plus network connectivity"
                )
            raise RuntimeError(
                f"WhatsApp message could not be sent via Twilio: {fix}. Or run without WhatsApp: "
                "human_channel='cli' (attended terminal) or 'none' (headless)."
            ) from exc

        deadline = asyncio.get_event_loop().time() + self.timeout_s
        while asyncio.get_event_loop().time() < deadline:
            reply = await asyncio.to_thread(self._latest_inbound, sent_at)
            if reply is not None:
                return HumanResponse(query_id=query.id, answer=reply)
            await asyncio.sleep(self.poll_interval_s)
        raise TimeoutError(
            f"no WhatsApp reply from {self.to_number} within {self.timeout_s:.0f}s"
        )

    def _latest_inbound(self, after: datetime) -> str | None:
        """Return the body of the newest inbound message after ``after``, if any."""
        # Inbound = sent by the human (their number is our ``to_number``) to our Twilio
        # number (``from_number``). ``date_sent_after`` is a coarse server-side filter.
        messages = self.client.messages.list(
            from_=self.to_number, to=self.from_number, date_sent_after=after, limit=20
        )
        best: tuple[datetime, str] | None = None
        for msg in messages:
            if getattr(msg, "direction", "inbound") not in ("inbound", "incoming"):
                continue
            when = getattr(msg, "date_created", None) or getattr(msg, "date_sent", None)
            if when is not None and when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            if when is None or when < after:
                continue
            body = (getattr(msg, "body", "") or "").strip()
            if body and (best is None or when > best[0]):
                best = (when, body)
        return best[1] if best else None


def _build_twilio_client() -> Any:
    from twilio.rest import Client  # imported lazily — optional dependency

    # API-key auth (preferred over the root Auth Token): a leaked key is revoked on its own
    # without rotating the account credential. The key still needs its owning Account SID.
    account_sid = os.environ.get(WhatsAppHandler.ACCOUNT_ENV)
    key_sid = os.environ.get(WhatsAppHandler.KEY_SID_ENV)
    key_secret = os.environ.get(WhatsAppHandler.KEY_SECRET_ENV)
    if not account_sid or not key_sid or not key_secret:
        raise RuntimeError(
            f"WhatsApp connector needs {WhatsAppHandler.ACCOUNT_ENV}, {WhatsAppHandler.KEY_SID_ENV} and "
            f"{WhatsAppHandler.KEY_SECRET_ENV}."
        )
    return Client(key_sid, key_secret, account_sid)
