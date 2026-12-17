"""Telegram human handler over long polling (CLAUDE.md §9.8).

The recommended reliable two-way connector: post the query to a chat and await the human's
reply via ``getUpdates`` long polling — an **outbound-only** channel (no public URL, no inbound
endpoint), so it fits a shared cluster's network policy. Telegram retains undelivered updates
server-side for up to 24 h, so a poll gap / reconnect is lossless (unlike Slack Socket Mode).

Design mirrors :mod:`auto_research.hitl.slack`:

* **Multi-question ready** — each query's message(s) are posted and the human's reply is matched
  by Telegram's native **reply-to** (``reply_to_message.message_id`` → the pending Future), and only
  a reply-to answers (user ruling 2026-12-17): a reply-to a closed question reaches its asker as a
  steer, any other message is the human's announcement to the whole team. This keeps concurrent raises (future parallel analysts) routable without a protocol change.
* **Rich messages first** — Bot API 10.1 ``sendRichMessage`` renders the agents' Markdown natively
  (headings, tables, ``$…$`` math, details; 32768 chars / 500 blocks), sent through
  ``Bot.do_api_request`` because python-telegram-bot 22.8 does not wrap it yet
  (``orchestration.yaml: telegram_rich_messages``, default on).
* **HTML fallback** — when a rich send is refused, the Markdown is chunked at block boundaries (a
  heading stays with its section, a fence or table is never cut) and converted to Telegram's small
  HTML subset; tables become an aligned ``<pre>`` block, or a bullet list when too wide for a phone.
  A parse rejection falls back to plain text so a message always sends.
* **Attachments** — a query's files go inside its rich message (Bot API 10.2 ``media`` with
  ``tg://photo?id=`` / ``tg://document?id=`` links, each uploaded as its own multipart field); when
  the rich send is refused they follow the text as photo/document replies to it. A reply to any of
  a query's messages answers it. The human may answer with a photo, a document or an album; the
  connector downloads them into the query's ``reply_dir``.
* **Edits** — an edited message is routed on its own, so editing a command never re-runs it; an edit
  to a reply already taken as the answer, or to a message already announced, gets a notice asking for
  a new message.
* The ``python-telegram-bot`` ``Application`` is injectable so the send + reply-resolution logic is
  unit-testable without the library installed or any network. The library is imported lazily (only
  in ``start``/``_build_telegram_app``) so importing this module never hard-requires it.
"""

from __future__ import annotations

import asyncio
import html as _html
import logging
import mimetypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from auto_research.hitl.resolve import CHANNELS, response_timeout_s
from auto_research.schemas import HumanAttachment, HumanQuery, HumanResponse

# Telegram caps a message at 4096 chars; chunk the Markdown *before* rendering so each posted
# message is self-contained valid HTML (a cut never splits a tag). Room left for header/hint.
_TG_MSG_LIMIT = 4096
logger = logging.getLogger(__name__)

_CHUNK = 3000  # headroom under the 4096 cap for HTML-tag expansion + header/hint
# Rich messages: 32768 chars and 500 blocks per message (Bot API "Rich Message Limits"). A
# non-blank line is at most one block, so capping lines keeps a part under the block limit.
_RICH_CHUNK = 30000
_RICH_MAX_LINES = 400
_TABLE_PRE_WIDTH = 60  # the widest aligned table row that still reads on a phone
_ANSWERED_KEEP = 200  # message ids (answers, announcements) and albums remembered for their notices
# Media limits, all from the Bot API docs: sendPhoto (10 MB; width + height <= 10000; ratio <= 20),
# sendDocument (50 MB), getFile (bots download up to 20 MB), captions (1024), rich messages (50 media).
_PHOTO_MAX_BYTES = 10 * 1024 * 1024
_PHOTO_MAX_SIDES = 10000
_PHOTO_MAX_RATIO = 20
_PHOTO_MIME_TYPES = ("image/png", "image/jpeg")
_DOCUMENT_MAX_BYTES = 50 * 1024 * 1024
_DOWNLOAD_MAX_BYTES = 20 * 1024 * 1024
_CAPTION_LIMIT = 1024
_RICH_MAX_MEDIA = 50
# An album arrives as one update per item; wait this long after the last item before answering.
_ALBUM_SETTLE_S = 1.5


@dataclass
class _Reply:
    """What resolves a pending question: the human's words and the files they sent."""

    text: str
    attachments: list[HumanAttachment] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _rich_messages_enabled() -> bool:
    from auto_research.hitl.resolve import _orchestration_config

    return bool(_orchestration_config().get("telegram_rich_messages", True))


class TelegramHandler:
    """A ``HumanHandler`` that asks in a Telegram chat and awaits the human's reply."""

    #: The environment variables the connector reads (its bot token, the chat it asks in): its entry's in the
    #: one channel table (``hitl.resolve.CHANNELS``), the same tuple.
    ENV_VARS = CHANNELS["telegram"].env_vars
    TOKEN_ENV, CHAT_ENV = ENV_VARS

    def __init__(
        self,
        *,
        app: Any | None = None,
        token: str | None = None,
        chat_id: str | int | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self.chat_id = str(chat_id if chat_id is not None else os.environ.get(self.CHAT_ENV, "")).strip()
        if not self.chat_id:
            raise RuntimeError(f"Telegram connector needs {self.CHAT_ENV}.")
        self._token = token or os.environ.get(self.TOKEN_ENV)
        self.timeout_s = timeout_s if timeout_s is not None else response_timeout_s()
        self._started = False
        # How far `start` got, so `aclose` stops and shuts down exactly what it started (D1b).
        self._steps: set[str] = set()
        # Map every posted message_id -> the Future awaiting its reply. All chunks of one query
        # point at the same Future, so a reply-to any chunk resolves it.
        self._pending: dict[int, asyncio.Future[Any]] = {}
        # Each open question's reply_dir (keyed by its Future), and albums still arriving.
        self._reply_dirs: dict[asyncio.Future[Any], Path | None] = {}
        self._albums: dict[str, dict[str, Any]] = {}
        # Albums whose first item replied to no open question (announced and noticed once, the rest
        # ignored), and the announcements of the synchronous text path, each in its own task (kept so
        # it is not collected; ``aclose`` cancels what is left).
        self._unrouted_albums: dict[str, None] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        # Message ids of replies that resolved a question (insertion-ordered, bounded), so an
        # edit to one can be answered with a notice instead of being silently dropped.
        self._answered: dict[int, None] = {}
        # Message ids of messages passed on (announced, or a late reply steered to its asker; bounded
        # likewise), so an edit to one gets a notice.
        self._passed_on: dict[int, None] = {}
        # Each closed question's message ids (every chunk and file message) → the agent that asked it
        # (bounded likewise), so a late reply-to reaches its asker (main's ruling (b), 2026-12-17).
        self._closed: dict[int, str] = {}
        # False once the server or library lacks sendRichMessage, so later sends skip straight
        # to HTML instead of paying a refused call each time.
        self._rich = True
        # HITL slash-command context (§12 Stage 3), wired by run_research via attach_commands.
        # When set, a leading-'/' message is dispatched as a command (never a reply), and a
        # pending ask is released when /stop fires.
        self._cmd_ctx: Any | None = None
        # Command and button handlers in flight, each in its own task (ruling D8).
        self._command_tasks: set[asyncio.Task] = set()
        self._command_names: dict[asyncio.Task, str] = {}  # task → its command word

        # Defer library construction to start() (Application.initialize needs a running loop); the
        # handler itself is built synchronously in resolve_handler. An injected app (tests) wires now.
        self.app = app
        if self.app is not None:
            self._register_listener()

    def _register_listener(self) -> None:
        from telegram.ext import CallbackQueryHandler, MessageHandler, filters

        # Replies (plain text, NOT commands) resolve pending queries; slash-commands are a
        # separate handler — so a command is structurally never taken as a reply to an LLM.
        # A button tap arrives as a callback query, a third channel again distinct from both.
        # `filters.TEXT` alone also matches EDITED messages, which re-ran an edited command;
        # new messages and edits are therefore routed separately.
        new = filters.UpdateType.MESSAGE
        self.app.add_handler(MessageHandler(new & filters.TEXT & ~filters.COMMAND, self._on_update))
        self.app.add_handler(MessageHandler(new & (filters.PHOTO | filters.Document.ALL), self._on_media))
        self.app.add_handler(MessageHandler(new & filters.COMMAND, self._on_command))
        self.app.add_handler(MessageHandler(filters.UpdateType.EDITED_MESSAGE, self._on_edit))
        self.app.add_handler(CallbackQueryHandler(self._on_callback))

    async def _on_update(self, update: Any, context: Any = None) -> None:  # pragma: no cover - wiring
        self.on_message(update)

    async def _on_media(self, update: Any, context: Any = None) -> None:  # pragma: no cover - wiring
        await self.handle_media(update)

    async def _on_command(self, update: Any, context: Any = None) -> None:
        # Run in its own task (ruling D8): the library processes updates one at a time, so a
        # `/stop` sent while `/status` waits on its model would otherwise queue behind it.
        self._spawn(self.handle_command(update), _command_word(update))

    async def _on_callback(self, update: Any, context: Any = None) -> None:
        self._spawn(self.handle_callback(update), "a button")

    def in_flight_commands(self) -> list[str]:
        """The commands whose handlers are still running (each named once), for the /stop
        checklist: a channel close cancels them, and the human is told which (D8)."""
        current = asyncio.current_task()
        names = [
            self._command_names.get(task, "a command") for task in self._command_tasks
            if task is not current and not task.done()
            and self._command_names.get(task) != "/stop"
        ]
        return list(dict.fromkeys(names))

    def _spawn(self, coro: Any, name: str = "a command") -> asyncio.Task:
        """Run a command or button handler beside the others; ``aclose`` cancels what is left."""
        task = asyncio.create_task(coro)
        self._command_tasks.add(task)
        self._command_names[task] = name
        task.add_done_callback(self._command_done)
        return task

    def _command_done(self, task: asyncio.Task) -> None:
        self._command_tasks.discard(task)
        self._command_names.pop(task, None)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Telegram command handler failed: %r", task.exception())

    async def _on_edit(self, update: Any, context: Any = None) -> None:  # pragma: no cover - wiring
        await self.handle_edit(update)

    async def handle_edit(self, update: Any) -> None:
        """Answer an edit to a reply that was already taken as an answer, or to a message announced to the
        team; ignore every other edit.

        The answer was consumed the moment the original reply arrived, so the edit cannot change
        it; the notice tells the human to send a new message instead. Edits to commands and to
        unrelated messages do nothing."""
        msg = getattr(update, "edited_message", None) or getattr(update, "effective_message", None)
        if msg is None:
            return
        chat = getattr(update, "effective_chat", None) or getattr(msg, "chat", None)
        chat_id = str(getattr(chat, "id", "") or "")
        if self.chat_id and chat_id and chat_id != self.chat_id:
            return
        if getattr(msg, "message_id", None) in self._answered:
            await self._send(
                "<i>That reply was already taken as the answer before the edit. "
                "Send a new message to amend it.</i>"
            )
        elif getattr(msg, "message_id", None) in self._passed_on:
            await self._send("<i>Edits are not passed on; send a new message.</i>")

    def attach_commands(self, ctx: Any) -> None:
        """Wire the run-scoped HITL command context (§12 Stage 3); enables /help,/status,/steer,/stop."""
        self._cmd_ctx = ctx

    async def handle_command(self, update: Any) -> None:
        """Dispatch a slash-command message and post the reply. Ignores other chats / non-'/' text /
        commands arriving before the run wired its context. Separated from the handler for testing."""
        if self._cmd_ctx is None:
            return
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is None:
            return
        chat = getattr(update, "effective_chat", None) or getattr(msg, "chat", None)
        chat_id = str(getattr(chat, "id", "") or "")
        if self.chat_id and chat_id and chat_id != self.chat_id:
            return  # only our chat
        text = (getattr(msg, "text", None) or "").strip()
        if not text.startswith("/"):
            return
        from auto_research.hitl.commands import dispatch_command

        reply = await dispatch_command(text, self._cmd_ctx, ack=self._send_md)
        if str(reply):
            await self._send_md(str(reply), buttons=getattr(reply, "buttons", ()))

    async def handle_callback(self, update: Any) -> None:
        """Handle a button tap: run the action, acknowledge it, and post the result.

        Telegram delivers the button's hidden payload rather than a chat message, so a tap is
        never mistaken for a reply to an agent. Separated from the handler wiring for testing.
        """
        if self._cmd_ctx is None:
            return
        query = getattr(update, "callback_query", None)
        if query is None:
            return
        data = getattr(query, "data", "") or ""
        from auto_research.hitl.commands import dispatch_callback

        reply = await dispatch_callback(data, self._cmd_ctx)
        # Answer the tap first so the client's spinner stops even if sending the result is slow.
        try:
            await query.answer()
        except Exception:  # noqa: BLE001 — an un-answered tap must not lose the action
            pass
        await self._send_md(str(reply))

    def on_message(self, update: Any) -> None:
        """Resolve a pending Future from a human reply.

        Routes a **reply-to** one of a query's posted messages to that query's Future
        (unambiguous even with several questions open). Any other text answers nothing (user ruling
        2026-12-17: only an explicit reply answers) and is passed on in its own task (:meth:`_pass_on`):
        a reply-to a closed question to its asker as a steer, anything else announced to the whole
        team. Ignores other chats, the bot's own messages, and empty text.
        Separated from the handler wiring so tests can drive it with a fake update.
        """
        msg = self._human_message(update)
        if msg is None:
            return
        text = (getattr(msg, "text", None) or "").strip()
        if not text:
            return
        fut = self._route(msg)
        if fut is not None:
            self._resolve(fut, _Reply(text), [msg])
            return
        try:
            task = asyncio.get_running_loop().create_task(self._pass_on(text, msg))
        except RuntimeError:  # no running loop (a synchronous test drive): nothing to pass on
            return
        self._tasks.add(task)
        task.add_done_callback(self._pass_on_done)

    def _pass_on_done(self, task: asyncio.Task) -> None:
        """Forget a finished task passing a message on; one that failed is logged, never silent."""
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("Telegram message not passed on: %r", task.exception())

    def _human_message(self, update: Any) -> Any | None:
        """The update's message when it is a human's message in our chat, else ``None``."""
        msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
        if msg is None:
            return None
        chat = getattr(update, "effective_chat", None) or getattr(msg, "chat", None)
        chat_id = str(getattr(chat, "id", "") or "")
        if self.chat_id and chat_id and chat_id != self.chat_id:
            return None  # only our chat
        if getattr(getattr(msg, "from_user", None), "is_bot", False):
            return None  # our own posts
        return msg

    def _route(self, msg: Any) -> asyncio.Future[Any] | None:
        """The open question ``msg`` answers: the one its reply-to names (any chunk of it), else
        ``None`` (user ruling 2026-12-17: only an explicit reply answers a question)."""
        fut = self._pending.get(_reply_to_id(msg))
        return fut if fut is not None and not fut.done() else None

    async def _pass_on(self, text: str, msg: Any) -> None:
        """Pass on ``text`` (the words of ``msg``, which answer no open question) and post the outcome: a reply-to
        a closed question (answered, from the UI too, or timed out; :attr:`_closed`) goes to the agent that
        asked it as a steer (``hitl.commands.steer_command``; its refusal posted as is: an asker off the roster,
        the coder or the launch ping, or one a parent stopped); anything else is announced to the whole team
        (``hitl.commands.announce_command``; main's ruling (b), 2026-12-17). An edit to ``msg`` later gets a
        notice (:meth:`handle_edit`). Before the run wired its commands, tell the human the words reached
        nobody: with a question open (the launch ping is asked then), that the question is answered by a reply
        to it; else to send the words again shortly."""
        if self._cmd_ctx is None:
            if any(not fut.done() for fut in self._pending.values()):
                await self._send("<i>That message reached nobody: it replied to no question. To answer the "
                                 "question above, reply to its message (long-press it, then Reply).</i>")
            else:
                await self._send("<i>That message reached nobody: the run is not taking messages yet. "
                                 "Send it again shortly.</i>")
            return
        from auto_research.hitl.commands import announce_command, steer_command

        asker = self._closed.get(_reply_to_id(msg))
        if asker is None:
            reply = await announce_command(self._cmd_ctx, text, source="telegram")
        else:
            reply = await steer_command(self._cmd_ctx, asker, text, source="telegram")
        if reply.accepted:
            _remember(self._passed_on, getattr(msg, "message_id", None))
        await self._send_md(str(reply))

    async def _unrouted_files(self, msg: Any) -> None:
        """Files sent as no reply to an open question: the caption, if any, is passed on as a text is
        (:meth:`_pass_on`); the human is told files reach an agent only as a reply to its question (they
        become receipts of the asker's reply)."""
        caption = (getattr(msg, "caption", None) or "").strip()
        if caption:
            await self._pass_on(caption, msg)
        await self._send("<i>Files reach an agent only as a reply to its question (long-press the "
                         "question, then Reply); these files were not passed on.</i>")

    def _resolve(self, fut: asyncio.Future[Any], reply: _Reply, msgs: list[Any]) -> None:
        if fut.done():
            return
        fut.set_result(reply)
        for msg in msgs:
            _remember(self._answered, getattr(msg, "message_id", None))

    async def handle_media(self, update: Any) -> None:
        """Answer an open question with the photo or document the human sent (caption = words).

        An album arrives as one update per item sharing a ``media_group_id``: its first item picks
        the question, and the whole album answers it once no new item has come for
        ``_ALBUM_SETTLE_S``. Files sent as no reply to an open question are :meth:`_unrouted_files`
        (an album once). Separated from the handler wiring so tests can drive it."""
        msg = self._human_message(update)
        if msg is None:
            return
        group = getattr(msg, "media_group_id", None)
        if group is None:
            fut = self._route(msg)
            if fut is not None:
                self._resolve(fut, await self._collect(fut, [msg]), [msg])
            else:
                await self._unrouted_files(msg)
            return
        if group in self._unrouted_albums:
            return  # the album's first item was announced and noticed
        album = self._albums.get(group)
        if album is None:
            fut = self._route(msg)
            if fut is None:
                _remember(self._unrouted_albums, group)
                await self._unrouted_files(msg)
                return
            album = self._albums[group] = {"fut": fut, "msgs": [], "timer": None}
        album["msgs"].append(msg)
        if album["timer"] is not None:
            album["timer"].cancel()
        album["timer"] = asyncio.ensure_future(self._settle_album(group))

    async def _settle_album(self, group: str) -> None:
        await asyncio.sleep(_ALBUM_SETTLE_S)
        album = self._albums.pop(group, None)
        if album is not None and not album["fut"].done():
            self._resolve(album["fut"], await self._collect(album["fut"], album["msgs"]), album["msgs"])

    async def _collect(self, fut: asyncio.Future[Any], msgs: list[Any]) -> _Reply:
        """Download the files in ``msgs`` into the question's ``reply_dir``; captions are the words."""
        reply_dir = self._reply_dirs.get(fut)
        words = [(getattr(m, "caption", None) or getattr(m, "text", None) or "").strip() for m in msgs]
        reply = _Reply(text="\n\n".join(w for w in words if w))
        for msg in msgs:
            mid = getattr(msg, "message_id", 0)
            doc = getattr(msg, "document", None)
            photos = getattr(msg, "photo", None) or ()
            if doc is not None:
                name = getattr(doc, "file_name", None) or f"document_{mid}"
                mime = getattr(doc, "mime_type", None) or mimetypes.guess_type(name)[0]
                item = doc
            elif photos:
                item, name, mime = photos[-1], f"photo_{mid}.jpg", "image/jpeg"  # the largest size
            else:
                continue
            size = getattr(item, "file_size", None) or 0
            if reply_dir is None:
                reply.notes.append(f"The human sent {name}; this question had nowhere to store files, so it was not saved.")
                continue
            if size > _DOWNLOAD_MAX_BYTES:
                reply.notes.append(
                    f"The human sent {name} ({size / 1e6:.1f} MB); bots can download at most 20 MB, so it was not saved."
                )
                continue
            dest = Path(reply_dir) / f"{mid}_{_safe_filename(name)}"
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                tg_file = await self.app.bot.get_file(item.file_id)
                await tg_file.download_to_drive(dest)
            except Exception as exc:  # noqa: BLE001 — a failed download is reported, never fatal
                reply.notes.append(f"The human sent {name}, but downloading it failed ({type(exc).__name__}).")
                continue
            reply.attachments.append(HumanAttachment(
                path=dest, filename=name, mime_type=mime or "application/octet-stream",
                caption=(getattr(msg, "caption", None) or "").strip(),
            ))
        return reply

    async def start(self) -> None:
        if self._started:
            return
        # Telegram's API embeds the bot token in every request URL, and httpx logs full
        # URLs at INFO ("HTTP Request: POST https://api.telegram.org/bot<token>/…") —
        # which would write the credential into every backend log. Keep httpx/httpcore
        # at WARNING for the whole process while a Telegram connector is in use.
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
        if self.app is None:  # real connector: build the Application inside the running loop
            self.app = _build_telegram_app(self._token)
            self._register_listener()
        self._steps.add("initializing")  # the bot opens its HTTP clients before `getMe` answers
        await self.app.initialize()
        self._steps.add("initialized")
        await self.app.start()
        self._steps.add("started")
        # drop_pending_updates: ignore messages that predate this run's polling start, on a fresh
        # run and a resumed one alike (ruling 2026-11-23: a message sent while the run is down
        # reaches nothing; a question left open is told to its asker, hitl.router.tell_unanswered).
        await self.app.updater.start_polling(drop_pending_updates=True)
        self._steps.add("polling")
        await self._publish_command_menu()
        self._started = True

    async def _publish_command_menu(self) -> None:
        """Register the commands with Telegram so they autocomplete in the client's menu.

        This is the platform's own discovery mechanism, and the reason the surface is verbs with a
        numbered roster rather than flags: a command the client offers cannot be misremembered,
        while a flag is invisible until someone reads the source. Best-effort — a failed
        registration costs discoverability, never the channel."""
        from auto_research.hitl.commands import menu_commands

        try:
            from telegram import BotCommand

            await self.app.bot.set_my_commands(
                [BotCommand(name, description) for name, description in menu_commands()]
            )
        except Exception:  # noqa: BLE001
            pass

    async def aclose(self) -> None:
        current = asyncio.current_task()
        for task in [*self._command_tasks, *self._tasks]:
            if task is not current:
                task.cancel()
        if self._steps and self.app is not None:
            # Whatever `start` got through, a half-finished start included (D1b): polling, then
            # the app, then what `initialize` opened.
            steps, self._steps = self._steps, set()
            try:
                if "polling" in steps and getattr(self.app, "updater", None) is not None:
                    await self.app.updater.stop()
            finally:
                try:
                    if "started" in steps:
                        await self.app.stop()
                finally:
                    self._started = False
                    if "initialized" in steps:
                        await self.app.shutdown()
                    elif callable(getattr(self.app.bot, "shutdown", None)):
                        # `initialize` failed after the bot opened its clients (a `getMe` that
                        # timed out): the app's shutdown skips an uninitialized app, the bot's
                        # closes them.
                        await self.app.bot.shutdown()

    async def _send(self, text_html: str, *, buttons: tuple = (), silent: bool = False) -> Any:
        """Send one message as HTML; on a parse rejection, retry as plain text (tags stripped)
        so a malformed-render never blocks the human channel.

        ``buttons`` (``(label, callback_data)`` pairs) attach an inline keyboard to this message —
        a tap sends the payload back without posting anything in the chat, which is how the
        escalations on a steer ack need no typing and cannot be mistyped."""
        try:
            from telegram.error import BadRequest
        except Exception:  # noqa: BLE001 - library absent in unit tests
            BadRequest = ()  # type: ignore[assignment]
        extra: dict[str, Any] = {"reply_markup": _inline_keyboard(buttons)} if buttons else {}
        if silent:
            extra["disable_notification"] = True
        try:
            return await self.app.bot.send_message(
                chat_id=self.chat_id, text=text_html, parse_mode="HTML", **extra
            )
        except BadRequest:
            plain = _html.unescape(re.sub(r"<[^>]+>", "", text_html))
            return await self.app.bot.send_message(chat_id=self.chat_id, text=plain, **extra)

    async def _send_rich(
        self, md: str, *, buttons: tuple = (), attachments: tuple = (), silent: bool = False
    ) -> Any | None:
        """Send ``md`` as one rich message; return the sent message, or ``None`` when refused.

        ``attachments`` are embedded after the text: each is a ``tg://photo?id=`` or
        ``tg://document?id=`` link named in ``rich_message.media`` and uploaded as its own multipart
        field (python-telegram-bot uploads only top-level ``InputFile`` arguments, so the media entry
        names its field by ``attach://``).

        A refusal (content the rich parser rejects, or a server/library without the method)
        returns ``None`` so the caller falls back to HTML; any other error propagates exactly
        as a plain send's would."""
        if not (self._rich and _rich_messages_enabled()):
            return None
        try:
            from telegram import Message
            from telegram.error import BadRequest, EndPointNotFound
        except Exception:  # noqa: BLE001 - library absent in unit tests
            return None
        rich: dict[str, Any] = {"markdown": md}
        kwargs: dict[str, Any] = {"chat_id": self.chat_id, "rich_message": rich}
        if silent:
            kwargs["disable_notification"] = True
        if attachments:
            from telegram import InputFile

            links, media = [], []
            for i, att in enumerate(attachments, 1):
                kind = "photo" if _is_photo(att) else "document"
                links.append(f'![](tg://{kind}?id=a{i} "{_rich_title(_caption(att))}")')
                media.append({"id": f"a{i}", "media": {"type": kind, "media": f"attach://a{i}"}})
                kwargs[f"a{i}"] = InputFile(Path(att.path).read_bytes(), filename=att.filename)
            rich["markdown"] = md.rstrip() + "\n\n**Attachments**\n\n" + "\n\n".join(links)
            rich["media"] = media
        markup = _inline_keyboard(buttons) if buttons else None
        if markup is not None:
            kwargs["reply_markup"] = markup.to_dict()
        try:
            return await self.app.bot.do_api_request(
                "sendRichMessage", api_kwargs=kwargs, return_type=Message
            )
        except (AttributeError, EndPointNotFound):
            self._rich = False
            return None
        except BadRequest:
            return None

    async def _send_md(
        self, md: str, *, buttons: tuple = (), on_posted: Any = None, attachments: tuple = (),
        silent: bool = False,
    ) -> list[Any]:
        """Send Markdown as rich message(s), falling back to HTML chunks part by part.

        ``on_posted(message)`` runs the instant each message exists, so a fast reply can resolve
        a question while later parts are still being sent ([E4]). Buttons ride on the last message.
        ``attachments`` ride inside the last rich part; when that part falls back to HTML they
        follow it as photo/document messages replying to its first message."""
        parts = _chunk_md(md, _RICH_CHUNK, max_lines=_RICH_MAX_LINES) if self._rich else [md]
        embed = tuple(attachments) if len(attachments) <= _RICH_MAX_MEDIA else ()
        posted_all: list[Any] = []
        for p_i, part in enumerate(parts):
            last_part = p_i == len(parts) - 1
            posted = await self._send_rich(
                part, buttons=buttons if last_part else (), attachments=embed if last_part else (),
                silent=silent,
            )
            if posted is not None:
                sent = [posted]
            else:
                sent = []
                html_chunks = _html_chunks(part)
                for c_i, chunk in enumerate(html_chunks):
                    last = last_part and c_i == len(html_chunks) - 1
                    sent.append(await self._send(chunk, buttons=buttons if last else (), silent=silent))
                    if on_posted is not None:
                        on_posted(sent[-1])
                if last_part and attachments:
                    sent.extend(await self._send_files(attachments, sent[0], on_posted))
                posted_all.extend(sent)
                continue
            if on_posted is not None:
                on_posted(posted)
            if last_part and attachments and not embed:
                sent.extend(await self._send_files(attachments, posted, on_posted))
            posted_all.extend(sent)
        return posted_all

    async def notify(self, text: str) -> None:
        """Post ``text`` (Markdown) as a read-only notice: delivered silently, answering nothing.

        The seat-to-seat mirror (``orchestration.yaml: channel_mirror``) calls this for every text
        one seat sends another. It registers no pending question, so a reply to it is not taken as
        an answer (it is announced, as any message that replies to no open question)."""
        await self.start()
        await self._send_md(text, silent=True)

    async def _send_files(self, attachments: tuple, reply_to: Any, on_posted: Any = None) -> list[Any]:
        """Send each attachment as its own photo/document message, replying to ``reply_to``.

        A photo Telegram rejects (dimensions it will not accept) is re-sent as a document, which
        also keeps the original bytes."""
        try:
            from telegram import InputFile, ReplyParameters
            from telegram.error import BadRequest
        except Exception:  # noqa: BLE001 - library absent in unit tests
            InputFile = ReplyParameters = None  # type: ignore[assignment]
            BadRequest = ()  # type: ignore[assignment]
        reply = {}
        rid = getattr(reply_to, "message_id", None)
        if rid is not None and ReplyParameters is not None:
            reply = {"reply_parameters": ReplyParameters(message_id=rid)}
        sent: list[Any] = []
        for att in attachments:
            data = Path(att.path).read_bytes()
            upload = InputFile(data, filename=att.filename) if InputFile is not None else data
            caption = _caption(att)[:_CAPTION_LIMIT]
            posted = None
            if _is_photo(att):
                try:
                    posted = await self.app.bot.send_photo(
                        chat_id=self.chat_id, photo=upload, caption=caption, **reply
                    )
                except BadRequest:
                    upload = InputFile(data, filename=att.filename) if InputFile is not None else data
            if posted is None:
                posted = await self.app.bot.send_document(
                    chat_id=self.chat_id, document=upload, caption=caption, **reply
                )
            sent.append(posted)
            if on_posted is not None:
                on_posted(posted)
        return sent

    async def __call__(self, query: HumanQuery) -> HumanResponse:
        await self.start()
        loop = asyncio.get_event_loop()
        fut: asyncio.Future[str] = loop.create_future()
        ids: list[int] = []

        # Register each message_id -> Future the instant its message exists, so a fast reply-to
        # arriving mid-send, to any of its chunks, resolves the query rather than being
        # dropped — which would otherwise block the run to the full response timeout ([E4]).
        def _register(posted: Any) -> None:
            self._pending[posted.message_id] = fut
            ids.append(posted.message_id)

        sendable, notes = _sendable(query.attachments)
        self._reply_dirs[fut] = query.reply_dir
        from auto_research.hitl.commands import wait_reply_or_stop

        rc = getattr(self._cmd_ctx, "run_control", None)
        try:
            await self._send_md(
                _query_markdown(query, notes), on_posted=_register, attachments=tuple(sendable)
            )
            reply = await wait_reply_or_stop(fut, rc, self.timeout_s)
        finally:
            for mid in ids:
                self._pending.pop(mid, None)
                _remember(self._closed, mid, query.asked_by)
            self._reply_dirs.pop(fut, None)
        if not isinstance(reply, _Reply):  # the /stop sentinel, or a bare text answer
            reply = _Reply(str(reply))
        return HumanResponse(
            query_id=query.id, answer=reply.text, attachments=reply.attachments,
            notes=notes + reply.notes, source="telegram",
        )


def _remember(ids: dict[Any, Any], key: Any, value: Any = None) -> None:
    """Add ``key`` (mapped to ``value``) to the insertion-ordered ``ids``, keeping the newest ``_ANSWERED_KEEP``."""
    if key is None:
        return
    ids[key] = value
    while len(ids) > _ANSWERED_KEEP:
        ids.pop(next(iter(ids)))


def _reply_to_id(msg: Any) -> int | None:
    """The message id ``msg`` replies to, or ``None``."""
    return getattr(getattr(msg, "reply_to_message", None), "message_id", None)


def _command_word(update: Any) -> str:
    """The command an update carries (``/status`` from ``/status what now?``)."""
    msg = getattr(update, "effective_message", None) or getattr(update, "message", None)
    text = (getattr(msg, "text", None) or "").strip()
    word = text.split()[0].split("@", 1)[0] if text else ""
    return word or "a command"


def _inline_keyboard(buttons: tuple) -> Any:
    """Build a one-row inline keyboard from ``(label, callback_data)`` pairs.

    Returns ``None`` when the library is absent (unit tests) so the message still sends as text —
    a missing button layer never costs the human the reply itself.
    """
    try:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    except Exception:  # noqa: BLE001
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=data) for label, data in buttons]]
    )


#: Seconds a Bot API call may take to answer before python-telegram-bot raises ``TimedOut``. The
#: library's default is 5 s; on 2026-11-04 the API answered one launch ping in 26.6 s (the next in
#: 0.45 s), so the default failed the preflight on a transient delay (D2).
_READ_TIMEOUT_S = 30.0


def _build_telegram_app(token: str | None = None) -> Any:
    from telegram.ext import ApplicationBuilder

    tok = token or os.environ.get(TelegramHandler.TOKEN_ENV)
    if not tok:
        raise RuntimeError(f"Telegram connector needs {TelegramHandler.TOKEN_ENV}.")
    # The library's own setting; long polling keeps its separate `get_updates_read_timeout`.
    return ApplicationBuilder().token(tok).read_timeout(_READ_TIMEOUT_S).build()


# ── Markdown → Telegram HTML ──────────────────────────────────────────────────────────────
# Telegram's HTML parse mode renders only a small tag set (<b> <i> <u> <s> <code> <pre> <a>
# <blockquote>); there is no heading/table/list tag, and unknown tags are rejected. So this maps
# the Markdown our roles write onto that subset: bold/italic, inline+fenced code, links, headings
# → bold, bullets → "•", blockquotes; and escapes <, >, & everywhere else.


def _md_to_html(md: str) -> str:
    """Render a Markdown string as the Telegram HTML subset (see module note). Best-effort — the
    sender falls back to plain text if Telegram ever rejects the result."""
    fences: list[str] = []
    spans: list[str] = []

    def _stash_fence(m: "re.Match[str]") -> str:
        fences.append(m.group(1))
        return f"\x00F{len(fences) - 1}\x00"

    def _stash_span(m: "re.Match[str]") -> str:
        spans.append(m.group(1))
        return f"\x00C{len(spans) - 1}\x00"

    md = re.sub(r"```[^\n]*\n(.*?)```", _stash_fence, md, flags=re.DOTALL)
    md = _convert_tables(md)  # a table becomes a fence (stashed next) or a bullet list
    md = re.sub(r"```[^\n]*\n(.*?)```", _stash_fence, md, flags=re.DOTALL)
    md = re.sub(r"`([^`]+)`", _stash_span, md)

    md = _html.escape(md, quote=False)  # placeholders (control chars) survive unescaped

    md = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        lambda m: f'<a href="{_html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        md,
    )
    md = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", md)
    md = re.sub(r"__([^_]+)__", r"<b>\1</b>", md)
    md = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", md)

    out: list[str] = []
    quote: list[str] = []

    def flush_quote() -> None:
        # Consecutive quoted lines are one quotation; a long one collapses so the question
        # around it stays readable.
        if quote:
            tag = "<blockquote expandable>" if len(quote) > 3 else "<blockquote>"
            out.append(f"{tag}{chr(10).join(quote)}</blockquote>")
            quote.clear()

    for line in md.split("\n"):
        h = re.match(r"\s{0,3}#{1,6}\s+(.*)$", line)
        if h:
            out.append(f"<b>{h.group(1).strip()}</b>")
            continue
        b = re.match(r"(\s*)[-*+]\s+(.*)$", line)
        if b:
            out.append(f"{b.group(1)}• {b.group(2)}")
            continue
        # the leading '>' was HTML-escaped to '&gt;' by the escape pass above, so match that
        q = re.match(r"\s{0,3}&gt;\s?(.*)$", line)
        if q:
            quote.append(q.group(1))
            continue
        flush_quote()
        out.append(line)
    flush_quote()
    text = "\n".join(out)

    text = re.sub(
        r"\x00C(\d+)\x00",
        lambda m: f"<code>{_html.escape(spans[int(m.group(1))], quote=False)}</code>",
        text,
    )
    text = re.sub(
        r"\x00F(\d+)\x00",
        lambda m: f"<pre>{_html.escape(fences[int(m.group(1))], quote=False)}</pre>",
        text,
    )
    return text


_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s")
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _md_blocks(text: str) -> list[str]:
    """Split Markdown into blocks: a fenced code block, or a run of non-blank lines (a paragraph,
    list or table). A heading is glued to the block after it, so no split ever orphans one."""
    lines = text.strip().split("\n")
    blocks: list[str] = []
    cur: list[str] = []

    def flush() -> None:
        if cur:
            blocks.append("\n".join(cur))
            cur.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        fence = _FENCE_RE.match(line)
        if fence:
            flush()
            mark = fence.group(1)
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith(mark):
                j += 1
            blocks.append("\n".join(lines[i : j + 1]))
            i = j + 1
            continue
        if not line.strip():
            flush()
        elif _HEADING_RE.match(line):
            flush()
            blocks.append(line)
        else:
            cur.append(line)
        i += 1
    flush()

    glued: list[str] = []
    heading: str | None = None
    for block in blocks:
        if _HEADING_RE.match(block) and "\n" not in block:
            heading = block if heading is None else f"{heading}\n\n{block}"
            continue
        glued.append(block if heading is None else f"{heading}\n\n{block}")
        heading = None
    if heading is not None:
        glued.append(heading)
    return glued


def _split_block(block: str, size: int, max_lines: int | None) -> list[str]:
    """Split one oversized block by lines; a fenced block is re-opened in every piece."""
    lines = block.split("\n")
    fence = _FENCE_RE.match(lines[0])
    if fence:
        max_lines = None  # a fenced block is ONE rich block however many lines it holds
    if len(block) <= size and (max_lines is None or len(lines) <= max_lines):
        return [block]
    opener, closer = (lines[0], fence.group(1)) if fence else ("", "")
    body = lines[1:-1] if fence and len(lines) > 1 and lines[-1].strip().startswith(closer) else (
        lines[1:] if fence else lines
    )
    if not fence and len(lines) > 2 and _TABLE_ROW_RE.match(lines[0]) and _TABLE_SEP_RE.match(lines[1]):
        # A split table repeats its header and separator in every piece, so each part renders
        # as a table rather than as bare pipe rows.
        head = lines[:2]
        pieces = _split_block("\n".join(lines[2:]), size - len("\n".join(head)) - 1,
                              None if max_lines is None else max_lines - 2)
        return ["\n".join(head + [p]) for p in pieces]
    budget = size - (len(opener) + len(closer) + 2 if fence else 0)
    line_cap = (max_lines - 2) if (max_lines and fence) else max_lines
    pieces: list[list[str]] = [[]]
    used = 0
    for line in body:
        while len(line) > budget:  # a single line longer than the whole budget is hard-sliced
            if pieces[-1]:
                pieces.append([])
            pieces[-1].append(line[:budget])
            pieces.append([])
            line = line[budget:]
            used = 0
        if pieces[-1] and (used + len(line) + 1 > budget or (line_cap and len(pieces[-1]) >= line_cap)):
            pieces.append([])
            used = 0
        pieces[-1].append(line)
        used += len(line) + 1
    out = ["\n".join(p) for p in pieces if p]
    return [f"{opener}\n{p}\n{closer}" for p in out] if fence else out


def _block_lines(md: str) -> int:
    """Lines that can each become a rich block: non-blank lines outside fences, a fence counting 1."""
    count, in_fence = 0, False
    for line in md.split("\n"):
        if _FENCE_RE.match(line):
            if not in_fence:
                count += 1
            in_fence = not in_fence
        elif not in_fence and line.strip():
            count += 1
    return count


def _chunk_md(text: str, size: int = _CHUNK, *, max_lines: int | None = None) -> list[str]:
    """Pack Markdown blocks into chunks of at most ``size`` chars (and ``max_lines`` lines).

    Cuts fall only between blocks, so a heading stays with its section and a fence or table is
    never cut; a single block larger than a chunk is split by lines (a fence re-opened)."""
    chunks: list[str] = []
    cur = ""
    for block in _md_blocks(text):
        for piece in _split_block(block, size, max_lines):
            cand = f"{cur}\n\n{piece}" if cur else piece
            too_many = max_lines is not None and _block_lines(cand) > max_lines
            if cur and (len(cand) > size or too_many):
                chunks.append(cur)
                cur = piece
            else:
                cur = cand
    if cur:
        chunks.append(cur)
    return chunks


def _html_chunks(md: str, size: int = _CHUNK) -> list[str]:
    """Render Markdown to HTML messages that each fit Telegram's cap, measured AFTER rendering
    (escaping can grow a chunk past the limit); an overflowing chunk is re-split smaller."""
    out: list[str] = []
    for chunk in _chunk_md(md, size) or ["(no message)"]:
        html_text = _md_to_html(chunk)
        if len(html_text) > _TG_MSG_LIMIT and size > 200:
            out.extend(_html_chunks(chunk, size // 2))
        else:
            out.append(html_text)
    return out


def _query_markdown(query: HumanQuery, notes: list[str] | tuple = ()) -> str:
    """A :class:`HumanQuery` as one Markdown document: header, body, notes, reply hint.

    Identifiers go in inline code so an underscore in a role name reads literally on both paths.
    ``notes`` say which attachments could not be sent."""
    note_md = "".join(f"_{n}_\n\n" for n in notes)
    hint = "*Reply to this message to answer"
    hint += " (a photo, file or album with a caption works too).*" if query.reply_dir else ".*"
    return (
        f"**Human input needed** · `{query.kind}`\nfrom `{query.sender_label}`\n\n"
        f"{query.message.strip() or '(no message)'}\n\n{note_md}{hint}"
    )


def _sendable(attachments: list[HumanAttachment]) -> tuple[list[HumanAttachment], list[str]]:
    """The attachments Telegram will take, and a note for each one it will not."""
    ok: list[HumanAttachment] = []
    notes: list[str] = []
    for att in attachments:
        label = att.handle or att.filename
        try:
            size = Path(att.path).stat().st_size
        except OSError:
            notes.append(f"Attachment {label} was not sent: its file is not on disk.")
            continue
        if size > _DOCUMENT_MAX_BYTES:
            notes.append(f"Attachment {label} was not sent: {size / 1e6:.1f} MB exceeds Telegram's 50 MB limit.")
            continue
        ok.append(att)
    return ok, notes


def _is_photo(att: HumanAttachment) -> bool:
    """Whether ``att`` fits ``sendPhoto``: PNG/JPEG within the size, side-sum and ratio limits.

    Anything else goes as a document (which also keeps the original bytes)."""
    if att.mime_type not in _PHOTO_MIME_TYPES:
        return False
    try:
        if Path(att.path).stat().st_size > _PHOTO_MAX_BYTES:
            return False
        from PIL import Image

        with Image.open(att.path) as img:
            w, h = img.size
    except Exception:  # noqa: BLE001 — unreadable dimensions: send the file as it is
        return False
    return w + h <= _PHOTO_MAX_SIDES and max(w, h) <= _PHOTO_MAX_RATIO * max(1, min(w, h))


def _caption(att: HumanAttachment) -> str:
    """The label a human sees under an attachment: its handle, then its caption."""
    parts = [p for p in (att.handle, att.caption.strip()) if p]
    return " — ".join(parts) or att.filename


def _rich_title(text: str) -> str:
    """A caption safe inside a rich-Markdown link title (one line, no double quotes)."""
    return " ".join(text.split()).replace('"', "'")[:_CAPTION_LIMIT]


def _safe_filename(name: str) -> str:
    """A file name from the human, reduced to one safe path component."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).name).strip("._")
    return base[:120] or "file"


def _render_chunks(query: HumanQuery) -> list[str]:
    """The HTML fallback rendering of a query (header on the first message, hint on the last)."""
    return _html_chunks(_query_markdown(query))


# ── Tables: the fallback ladder (aligned <pre>, else a bullet list) ─────────────────────


def _table_cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _plain_cell(cell: str) -> str:
    return re.sub(r"(\*\*|__|`)", "", cell)


def _table_to_md(lines: list[str]) -> str:
    """Rewrite a GFM table for a surface without tables: an aligned monospace block when it fits
    on a phone, otherwise one bullet per row with the header as each value's label."""
    header = _table_cells(lines[0])
    rows = [_table_cells(l) for l in lines[2:]]
    widths = [
        max([len(_plain_cell(h))] + [len(_plain_cell(r[k])) for r in rows if k < len(r)])
        for k, h in enumerate(header)
    ]
    if sum(widths) + 2 * (len(widths) - 1) <= _TABLE_PRE_WIDTH:
        def fmt(cells: list[str]) -> str:
            padded = [_plain_cell(c).ljust(w) for c, w in zip(cells, widths)]
            return "  ".join(padded).rstrip()

        body = [fmt(header), "  ".join("-" * w for w in widths)] + [fmt(r) for r in rows]
        return "```\n" + "\n".join(body) + "\n```"
    bullets = []
    for r in rows:
        pairs = [f"**{h}**: {v}" for h, v in zip(header, r) if v]
        bullets.append("- " + " · ".join(pairs))
    return "\n".join(bullets)


def _convert_tables(md: str) -> str:
    lines = md.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        if (
            _TABLE_ROW_RE.match(lines[i])
            and i + 1 < len(lines)
            and _TABLE_SEP_RE.match(lines[i + 1])
        ):
            j = i + 2
            while j < len(lines) and _TABLE_ROW_RE.match(lines[j]):
                j += 1
            out.append(_table_to_md(lines[i:j]))
            i = j
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)
