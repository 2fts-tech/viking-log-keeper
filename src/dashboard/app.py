"""app.py - Serves the dashboard with its own routes and safety headers."""

import logging
import os
import re
import sys
from pathlib import Path
from secrets import compare_digest

import requests
import streamlit as st
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from starlette.routing import Route
from starlette.websockets import WebSocketClose

# Without this the file cannot find the rest of our code
sys.path.append(str(Path(__file__).parents[1]))

from dashboard.roster_api import SESSION, TIMEOUT, google_pass  # noqa: E402

# Write to the same log as the rest of the dashboard
logger = logging.getLogger("dashboard")
PAUSED_PAGE = Path(__file__).with_name("paused.html")

# Stamped on every response so browsers play it safe
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
    (b"cross-origin-opener-policy", b"same-origin"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
]


class SecurityHeaders:
    """Adds the safety headers to every web response.

    Args:
        app: The app to wrap.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        """Pass the request on and add the headers to the reply."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).extend(SECURITY_HEADERS)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class CloudflareOnly:
    """Turns away anyone who did not come in through Cloudflare.

    Args:
        app: The app to wrap.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        """Let the request in if it carries the secret or asks for health."""
        # Only copies on a laptop get away without a secret
        secret = st.secrets.get("PROXY_SECRET")
        if not secret and "K_SERVICE" in os.environ:
            raise RuntimeError("PROXY_SECRET is missing from dashboard-secrets")
        is_visit = scope["type"] in ("http", "websocket")
        if not secret or not is_visit or scope["path"] == "/health":
            await self.app(scope, receive, send)
            return

        given = Headers(scope=scope).get("x-proxy-secret", "")
        if compare_digest(given.encode(), secret.encode()):
            await self.app(scope, receive, send)
            return

        logger.warning("Turned away a visitor without the right Cloudflare secret.")
        refuse = WebSocketClose(1008)
        if scope["type"] == "http":
            refuse = PlainTextResponse("Please use https://dashboard.2fts.tech", 403)
        await refuse(scope, receive, send)


def unsubscribe(request: Request) -> Response:
    """Pass an unsubscribe link on to the roster API and show its page.

    Args:
        request: A click on the link or on the button behind it.

    Returns:
        The API's own page, or a short apology.
    """
    link = request.path_params["link"]
    if not re.fullmatch("[A-Za-z0-9]{20}", link):
        return PlainTextResponse("Unknown unsubscribe link", 404)
    # Only one squadron has a roster so every link belongs to it
    [config] = st.secrets["roster"].values()
    url = config["url"].rstrip("/")
    try:
        reply = SESSION.request(
            request.method,
            f"{url}/unsubscribe/{link}",
            headers=google_pass(url),
            timeout=TIMEOUT,
        )
        if reply.status_code != 404:
            reply.raise_for_status()
    except requests.RequestException:
        logger.warning("Could not unsubscribe someone.", exc_info=True)
        return PlainTextResponse("That did not work. Please try again shortly.", 503)
    if not reply.ok:
        logger.warning("Unsubscribe link refused with a %s.", reply.status_code)
        return PlainTextResponse("That link did not work.", reply.status_code)
    return HTMLResponse(reply.text)


app = st.App(
    "main.py",
    routes=[
        Route("/health", lambda _request: PlainTextResponse("ok")),
        Route("/paused", lambda _request: FileResponse(PAUSED_PAGE)),
        Route("/unsubscribe/{link}", unsubscribe, methods=["GET", "POST"]),
    ],
    middleware=[Middleware(SecurityHeaders), Middleware(CloudflareOnly)],
)
