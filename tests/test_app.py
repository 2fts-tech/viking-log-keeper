"""test_app.py - Tests for the site's own routes and who gets in."""

import asyncio

import pytest
import requests
from starlette.requests import Request

from dashboard import app, roster_api


def visit(kind, path="/", secret=None):
    """Send one request through the check and return the first reply."""
    replies = []

    async def dashboard(scope, receive, send):
        await send({"type": "let in"})

    async def receive():
        return {"type": f"{kind}.connect"}

    async def send(message):
        replies.append(message)

    headers = [(b"x-proxy-secret", secret)] if secret else []
    scope = {"type": kind, "path": path, "headers": headers}
    asyncio.run(app.CloudflareOnly(dashboard)(scope, receive, send))
    return replies[0]


@pytest.fixture(autouse=True)
def proxy_secret(monkeypatch):
    """Pretend the secret is set, as it is on Google Cloud."""
    monkeypatch.setattr(app.st, "secrets", {"PROXY_SECRET": "open sesame"})


@pytest.mark.parametrize("secret", [None, b"wrong", b"\xff"])
def test_direct_visitors_are_refused(secret):
    """Pages and live connections are both refused without the secret."""
    assert visit("http", secret=secret)["status"] == 403
    assert visit("websocket", secret=secret)["type"] == "websocket.close"


def test_cloudflare_and_health_checks_get_in():
    """The right secret gets in and the health check never needs one."""
    assert visit("http", secret=b"open sesame")["type"] == "let in"
    assert visit("websocket", secret=b"open sesame")["type"] == "let in"
    assert visit("http", path="/health")["type"] == "let in"


def test_no_secret_set_lets_everyone_in(monkeypatch):
    """Local copies have no secret so they stay open."""
    monkeypatch.setattr(app.st, "secrets", {})
    assert visit("http")["type"] == "let in"


def test_live_site_without_a_secret_lets_nobody_in(monkeypatch):
    """Losing the secret on Google Cloud shuts the door."""
    monkeypatch.setenv("K_SERVICE", "viking-dashboard")
    monkeypatch.setattr(app.st, "secrets", {})
    with pytest.raises(RuntimeError):
        visit("http")


@pytest.fixture
def api(monkeypatch):
    """Pretend to be Google and the roster API and note every call."""
    calls = []

    def answer(method, url, headers=None, **_kwargs):
        calls.append((method, url, headers))
        reply = requests.Response()
        reply.status_code = 200
        reply._content = b"a-pass" if "metadata" in url else b"<p>Unsubscribed</p>"
        return reply

    monkeypatch.setenv("K_SERVICE", "viking-dashboard")
    monkeypatch.setattr(roster_api.SESSION, "request", answer)
    monkeypatch.setattr(
        roster_api.SESSION, "get", lambda url, **kwargs: answer("GET", url, **kwargs)
    )
    secrets = {"roster": {"661vgs": {"url": "https://api.test/", "key": "k"}}}
    monkeypatch.setattr(app.st, "secrets", secrets)
    return calls


LINK = "ODLIoauT8DKTuXkU13QO"


def click(link=LINK, method="POST"):
    """Follow an unsubscribe link."""
    scope = {"type": "http", "method": method, "path_params": {"link": link}}
    return app.unsubscribe(Request(scope))


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_unsubscribe_goes_to_the_api_with_a_pass(api, method):
    """Clicks and one-click unsubscribes both reach the private API."""
    assert b"Unsubscribed" in click(method=method).body
    sent = {"X-Serverless-Authorization": "Bearer a-pass"}
    assert api[-1] == (method, f"https://api.test/unsubscribe/{LINK}", sent)


@pytest.mark.parametrize("link", ["short", "../roster/people", "a" * 19 + "?"])
def test_made_up_links_never_reach_the_api(api, link):
    """Only something shaped like a real link is passed on."""
    assert click(link).status_code == 404
    assert not api


@pytest.mark.usefixtures("api")
def test_unsubscribe_says_sorry_when_the_api_is_down(monkeypatch):
    """An outage gets an apology and not a crash."""

    def down(*_args, **_kwargs):
        raise requests.ConnectionError

    monkeypatch.setattr(roster_api.SESSION, "request", down)
    assert click().status_code == 503


@pytest.mark.usefixtures("api")
@pytest.mark.parametrize(
    ("status", "words"), [(404, b"link did not work"), (502, b"try again")]
)
def test_only_a_dead_link_gets_the_blame(monkeypatch, status, words):
    """A hiccup asks for another go so nobody gives up on a good link."""
    reply = requests.Response()
    reply.status_code = status
    monkeypatch.setattr(roster_api.SESSION, "request", lambda *_args, **_kwargs: reply)
    assert words in click().body


def test_roster_calls_carry_the_pass(api):
    """The roster page gets in the same way and keeps the person's own token."""
    roster_api.call("661vgs", "GET", "/roster/months", token="person")
    _, _, headers = api[-1]
    assert headers["X-Serverless-Authorization"] == "Bearer a-pass"
    assert headers["Authorization"] == "Bearer person"
