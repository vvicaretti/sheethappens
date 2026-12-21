"""API security middleware.

Two pure-ASGI middlewares, both default-off / default-safe:

- `TokenAuthMiddleware` — optional shared-secret bearer token. When
  `SHEETRIGHT_API_TOKEN` is set, every *mutating* API route (POST/PUT/PATCH/
  DELETE under `/api/`) requires `Authorization: Bearer <token>`; GETs (the
  SPA, capabilities, healthz) stay readable. When unset the middleware is not
  installed at all — local behaviour is unchanged.
- `SecurityHeadersMiddleware` — restrictive CSP + hardening headers on every
  response this app emits (API JSON, static SPA shell, problem 401s). Vite dev
  is unaffected: the dev page is served by vite itself on :53012 and the proxy
  merely forwards `/api` requests, which these headers never reject.
"""

from __future__ import annotations

import hmac
import ipaddress

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# CSP tuned to what the built web app actually does (apps/web/src): system
# fonts only, audio/PDF/Image previews from same-origin blobs and data URLs,
# fetches to the same origin. No external origins are in use, so nothing is
# allowed beyond this set — adding a CDN later means updating this.
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    (
        "Content-Security-Policy",
        (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
            "font-src 'self'"
        ),
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
)

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class TokenAuthMiddleware:
    """Bearer-token gate for mutating API routes (`SHEETRIGHT_API_TOKEN`).

    Failure responses use the structured problem shape: stable code, no
    echo of the presented token or any host detail.
    """

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in _MUTATING_METHODS:
            await self.app(scope, receive, send)
            return
        if not scope.get("path", "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        presented = _bearer_token(scope)
        if presented is None or not hmac.compare_digest(presented, self._token):
            response = JSONResponse(
                status_code=401,
                content={"code": "AUTH_REQUIRED", "message": "missing or invalid bearer token"},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _bearer_token(scope: Scope) -> str | None:
    headers = {k.lower(): v for k, v in scope.get("headers", [])}
    scheme, _, token = headers.get(b"authorization", b"").partition(b" ")
    if scheme.lower() != b"bearer":
        return None
    value = token.strip().decode("latin-1")
    return value or None


class SecurityHeadersMiddleware:
    """Appends the hardening headers to every outgoing HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    headers.append(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


def is_loopback_bind(host: str) -> bool:
    """True for the safe binds; unknown hostnames are treated as
    non-loopback so an exposed bind never silently skips the warning."""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"
