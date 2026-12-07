"""The UI server's walls (step 6b, rows S0, S0b; ``ui/server/DOCS.md``): the policy headers, the Host
allow-list, our Origin on writes, the signed session cookie and the sign-in check, as one middleware list,
outermost first. The Host check and the cookie are Starlette's (``TrustedHostMiddleware``,
``SessionMiddleware``); the Origin check and the policy headers are ours (main's rulings 5 and 6, round
2's 1 and 2b, round 3's 1)."""

from __future__ import annotations

import re
import secrets

from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: The hosts a request may name: a page under another name (DNS rebinding) is refused.
HOSTS = ("127.0.0.1", "localhost")
#: The app's policy (main's ruling 6).
APP_CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
#: A report file's policy (main's round-2 ruling 2b, round 3's 1): its own inline script and style only, no
#: fetch, no form; no sandbox, so the session cookie reaches the report's own figure links; never framed, so
#: its script reaches no parent page (the web opens a report in a tab of its own, noopener).
REPORT_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
              "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
#: Headers every response carries beside its policy (main's round-2 ruling 1): no MIME sniffing (a
#: browser runs no bytes as script unless they are served as one), no referrer sent on.
FIXED_HEADERS = {"x-content-type-options": "nosniff", "referrer-policy": "no-referrer"}
#: The methods that read: every other one is a write and needs our Origin.
READS = ("GET", "HEAD", "OPTIONS")
#: The path the start token is exchanged at, the one path open without the cookie.
SIGN_IN = "/auth"
#: The session key a signed-in browser holds.
SIGNED_IN = "auth"

_REPORT = re.compile(r"^/api/runs/[^/]+/reports/")


def csp_for(path: str) -> str:
    """The policy for a response to ``path``: a report file's own, else the app's."""
    return REPORT_CSP if _REPORT.match(path) else APP_CSP


def origins(port: int) -> frozenset[str]:
    """The origins a write may come from: this server under each allowed host."""
    return frozenset(f"http://{host}:{port}" for host in HOSTS)


def token_matches(given: str, token: str) -> bool:
    """Whether ``given`` is the start token (constant time); an empty token signs nobody in."""
    return bool(token) and secrets.compare_digest(given.encode(), token.encode())


def cookie_name(port: int) -> str:
    """The session cookie's name: cookies are not scoped by port, so a UI on another port keeps its own."""
    return f"ar_ui_{port}"


class PolicyHeaders:
    """Sets the policy and :data:`FIXED_HEADERS` on every response, a refusal by an inner wall or an
    unhandled fault's 500 too."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        policy, started = csp_for(scope["path"]), False

        async def send_with_policy(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["content-security-policy"] = policy
                for name, value in FIXED_HEADERS.items():
                    headers[name] = value
            await send(message)

        try:
            await self.app(scope, receive, send_with_policy)
        except Exception:
            if not started:  # Starlette's outermost error middleware would answer without the headers
                await PlainTextResponse("Internal Server Error", 500)(scope, receive, send_with_policy)
            raise


class OriginCheck:
    """Refuses a write (any method but GET, HEAD, OPTIONS) whose ``Origin`` is not this server (403)."""

    def __init__(self, app: ASGIApp, *, port: int) -> None:
        self.app, self.allowed = app, origins(port)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (scope["type"] == "http" and scope["method"] not in READS
                and Headers(scope=scope).get("origin") not in self.allowed):
            await JSONResponse({"reason": "a write is taken only from this page"}, 403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class SignedIn:
    """Refuses every path but :data:`SIGN_IN` to a browser without the signed session (401); no
    websocket is served."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] == "http" and scope["path"] != SIGN_IN and not scope["session"].get(SIGNED_IN):
            await JSONResponse({"reason": "not signed in: open the sign-in URL `python -m ui.server` printed"},
                               401)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def walls(*, port: int) -> list[Middleware]:
    """The middleware list, outermost first; the cookie's key is fresh for each app, so a cookie from
    another start does not read, and it carries no age (a browser-session cookie): a signature's age is
    read from the clock, which can step back."""
    return [
        Middleware(PolicyHeaders),
        Middleware(TrustedHostMiddleware, allowed_hosts=list(HOSTS)),
        Middleware(OriginCheck, port=port),
        Middleware(SessionMiddleware, secret_key=secrets.token_urlsafe(32), session_cookie=cookie_name(port),
                   same_site="strict", https_only=False, max_age=None),
        Middleware(SignedIn),
    ]
