"""The UI server's walls (step 6b, row S0; CLAUDE.md §9.10 row 6b; ``tmp_plan_module_ui_server.md``): one
test per refusal. The server binds 127.0.0.1 only; a per-start token is exchanged for a signed cookie
(Starlette's ``SessionMiddleware``); a Host outside the allow-list is refused (``TrustedHostMiddleware``);
a write needs our own Origin; every response carries a CSP, a report file its own (main's
ruling 5). Driven through ``ui.server.create_app``, the app ``python -m ui.server`` serves."""

from __future__ import annotations

from pathlib import Path

import pytest

from ui.server.models import AnswerBody  # a test route's body, resolved from this module


PORT = 8765
TOKEN = "per-start-token"
BASE = f"http://127.0.0.1:{PORT}"
APP_CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


#: A bundle folder no test builds: the app says the bundle is not built (503).
NO_DIST = Path("/nonexistent/ui-web-dist")


def _client(*, token: str = TOKEN, dist: Path = NO_DIST):
    from fastapi.testclient import TestClient

    from ui.server import create_app

    return TestClient(create_app(token=token, port=PORT, dist=dist), base_url=BASE, follow_redirects=False)


def _signed_in(client):
    answer = client.get(f"/auth?token={TOKEN}")
    assert answer.status_code == 303, answer.text
    return client


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>agent map</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('map')", encoding="utf-8")
    return dist


def test_the_start_token_is_exchanged_for_a_signed_session_cookie():
    client = _client()
    answer = client.get(f"/auth?token={TOKEN}")
    assert answer.status_code == 303 and answer.headers["location"] == "/"
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert TOKEN not in answer.headers["set-cookie"], "the cookie is signed state, never the token"


def test_a_wrong_token_is_refused():
    answer = _client().get("/auth?token=guess")
    assert answer.status_code == 401 and "set-cookie" not in answer.headers


@pytest.mark.parametrize("path", ["/", "/api/runs", "/api/anything", "/assets/app.js"])
def test_every_path_without_the_cookie_is_refused(tmp_path, path):
    answer = _client(dist=_dist(tmp_path)).get(path)
    assert answer.status_code == 401


def test_a_cookie_from_another_start_is_refused():
    first = _signed_in(_client())
    cookies = dict(first.cookies)
    second = _client(token="another-start")
    second.cookies.update(cookies)
    assert second.get("/api/anything").status_code == 401


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "0.0.0.0"])
def test_a_host_outside_the_allow_list_is_refused(host):
    client = _signed_in(_client())
    answer = client.get("/api/anything", headers={"host": f"{host}:{PORT}"})
    assert answer.status_code == 400


@pytest.mark.parametrize("origin", [None, "http://evil.example", f"http://127.0.0.1:{PORT + 1}", "null"])
def test_a_write_without_our_origin_is_refused(origin):
    client = _signed_in(_client())
    headers = {} if origin is None else {"origin": origin}
    answer = client.post("/api/anything", json={}, headers=headers)
    assert answer.status_code == 403


@pytest.mark.parametrize("origin", [f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"])
def test_a_write_from_our_origin_passes_the_walls(origin):
    client = _signed_in(_client())
    answer = client.post("/api/anything", json={}, headers={"origin": origin})
    assert answer.status_code == 404, "past the walls, the route is simply not there"


def test_every_response_carries_the_csp_refusals_included():
    client = _client()
    for answer in (client.get("/api/anything"), client.get("/auth?token=guess"),
                   _signed_in(_client()).get("/api/anything"),
                   client.get("/api/anything", headers={"host": "evil.example"})):
        assert answer.headers.get("content-security-policy") == APP_CSP, answer.status_code


#: A report file's policy (main's rulings 2026-12-07: S0 finding 2 (b), no sandbox, so the session cookie
#: reaches the report's own figure links; S0b1c finding 1, never framed, so its inline script reaches no
#: parent page: the web opens a report in a tab of its own). Its script can neither connect nor submit.
REPORT_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
              "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")


@pytest.mark.xfail(strict=True, reason="row S0c: a report is never framed (main's ruling, S0b1c F1)")
def test_a_report_file_gets_its_own_csp():
    from ui.server import security
    from ui.server.security import csp_for

    assert csp_for("/api/runs/r1/reports/1/report.html") == security.REPORT_CSP == REPORT_CSP
    assert csp_for("/api/runs/r1/events") == APP_CSP == csp_for("/")


def test_every_response_says_nosniff_and_no_referrer(tmp_path):
    dist = _dist(tmp_path)
    client = _client(dist=dist)
    signed = _signed_in(_client(dist=dist))
    for answer in (client.get("/api/anything"), client.get("/auth?token=guess"), signed.get("/"),
                   signed.get("/assets/app.js"), signed.get("/api/anything"),
                   client.get("/api/anything", headers={"host": "evil.example"}),
                   signed.post("/api/anything", json={})):
        assert answer.headers.get("x-content-type-options") == "nosniff", answer.status_code
        assert answer.headers.get("referrer-policy") == "no-referrer", answer.status_code


def test_the_bundle_is_served_with_the_app_as_fallback(tmp_path):
    client = _signed_in(_client(dist=_dist(tmp_path)))
    assert "agent map" in client.get("/").text
    assert client.get("/assets/app.js").text == "console.log('map')"
    assert "agent map" in client.get("/runs/r1/units/reviewer").text, "a client route reaches the app"
    api = client.get("/api/nothing-here")
    assert api.status_code == 404 and "agent map" not in api.text, "an unknown API path is no page"


def test_a_missing_bundle_says_so(tmp_path):
    answer = _signed_in(_client()).get("/")
    assert answer.status_code == 503 and "not built" in answer.text


def test_no_documentation_route_is_served():
    client = _signed_in(_client())
    for path in ("/docs", "/redoc", "/openapi.json"):
        answer = client.get(path)
        assert answer.status_code in (404, 503) and "swagger" not in answer.text.lower(), path


def _app_with(tmp_path: Path):
    """The production app plus two test routes: a body to validate and a fault."""
    from fastapi.testclient import TestClient

    from ui.server import create_app

    app = create_app(token=TOKEN, port=PORT, dist=_dist(tmp_path))

    @app.post("/api/test-body")
    async def body(answer: AnswerBody) -> dict:
        return {}

    @app.get("/api/test-fault")
    async def fault() -> dict:
        raise RuntimeError("a fault")

    client = TestClient(app, base_url=BASE, follow_redirects=False, raise_server_exceptions=False)
    return _signed_in(client)


def test_a_malformed_body_is_refused_as_problems_with_pointers(tmp_path):
    client = _app_with(tmp_path)
    ours = {"origin": BASE, "content-type": "application/json"}
    broken = client.post("/api/test-body", content=b"{not json", headers=ours)
    assert broken.status_code == 422 and [p["path"] for p in broken.json()["problems"]] == [""]
    missing = client.post("/api/test-body", json={"text": "hi"}, headers={"origin": BASE})
    assert missing.status_code == 422 and [p["path"] for p in missing.json()["problems"]] == ["/query_id"]


def test_a_fault_answer_carries_the_csp(tmp_path):
    answer = _app_with(tmp_path).get("/api/test-fault")
    assert answer.status_code == 500 and answer.headers.get("content-security-policy") == APP_CSP


def test_a_path_outside_the_bundle_is_never_served(tmp_path):
    (tmp_path / "secret.txt").write_text("the secret", encoding="utf-8")
    client = _signed_in(_client(dist=_dist(tmp_path)))
    for path in ("/assets/..%2F..%2Fsecret.txt", "/..%2Fsecret.txt", "/%2E%2E/secret.txt"):
        answer = client.get(path)
        assert "the secret" not in answer.text and answer.status_code in (200, 404), path


@pytest.mark.xfail(strict=True, reason="row S0c: a report is never framed (main's ruling, S0b1c F1)")
@pytest.mark.xfail(strict=True, reason="row S0c: a report is never framed (main's ruling, S0b1c F1)")
def test_a_report_response_carries_the_report_csp():
    answer = _signed_in(_client()).get("/api/runs/r1/reports/1/report.html")
    assert answer.headers.get("content-security-policy") == REPORT_CSP


def test_an_empty_token_signs_nobody_in():
    answer = _client(token="").get("/auth")
    assert answer.status_code == 401 and "set-cookie" not in answer.headers


def test_the_session_cookie_carries_no_age():
    cookie = _client().get(f"/auth?token={TOKEN}").headers["set-cookie"].lower()
    assert "max-age" not in cookie and "expires" not in cookie, "the clock can step back: no signed age"


def test_a_missing_asset_is_no_page(tmp_path):
    client = _signed_in(_client(dist=_dist(tmp_path)))
    assert client.get("/assets/gone.js").status_code == 404
    assert client.get("/runs/r1").headers["cache-control"] == "no-cache"
