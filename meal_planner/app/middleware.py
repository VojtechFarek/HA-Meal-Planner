"""Pure ASGI middleware for HA ingress: source IP, CSRF and the URL prefix."""

from __future__ import annotations

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import INGRESS_PATH_RE, INGRESS_PROXY_IP, Config

MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


class IngressMiddleware:
    """Order of checks: source IP, CSRF, then ingress prefix -> ``root_path``.

    * Outside dev mode only the ingress proxy may connect (403 otherwise).
    * POST/PUT/PATCH/DELETE must carry ``HX-Request`` (HTMX adds it; a
      cross-site form post cannot), otherwise 403.
    * ``X-Ingress-Path`` becomes ``scope["root_path"]``; templates build every
      URL from it via the ``base`` variable. In dev mode a fake prefix can be
      configured (``MEALPLANNER_DEV_INGRESS``); pages then work both with and
      without the prefix in the browser URL.
    """

    def __init__(self, app: ASGIApp, config: Config) -> None:
        self.app = app
        self.config = config

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        if not self.config.dev_mode:
            client = scope.get("client")
            if not client or client[0] != INGRESS_PROXY_IP:
                await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
                return

        if scope["type"] == "http" and scope["method"] in MUTATING_METHODS:
            if (_header(scope, b"hx-request") or "").lower() != "true":
                await PlainTextResponse("Forbidden", status_code=403)(scope, receive, send)
                return

        prefix = _header(scope, b"x-ingress-path")
        if prefix is not None:
            prefix = prefix.rstrip("/")
            if prefix and not INGRESS_PATH_RE.match(prefix):
                await PlainTextResponse("Bad ingress path", status_code=400)(scope, receive, send)
                return
        elif self.config.dev_mode and self.config.dev_ingress:
            prefix = self.config.dev_ingress

        if prefix:
            # Per the ASGI spec (and Starlette's routing), ``path`` includes
            # ``root_path``. The real ingress proxy strips the prefix, so add it
            # back; dev requests may already carry it.
            scope = dict(scope)
            scope["root_path"] = prefix
            path = scope["path"]
            if not (path == prefix or path.startswith(prefix + "/")):
                raw_path = scope.get("raw_path") or path.encode("utf-8")
                scope["path"] = prefix + path
                scope["raw_path"] = prefix.encode("ascii") + raw_path

        await self.app(scope, receive, send)


class SyncTriggerMiddleware:
    """After a successful change (POST/PUT/PATCH/DELETE < 400) ask the Home
    Assistant sync to push fresh sensors (debounced there)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in MUTATING_METHODS:
            await self.app(scope, receive, send)
            return
        status = {"code": 500}

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        await self.app(scope, receive, send_wrapper)
        if status["code"] < 400:
            sync = getattr(scope.get("app").state, "ha_sync", None) if scope.get("app") else None
            if sync is not None:
                sync.request_sync()


# Inline style attributes and htmx's injected indicator styles need 'unsafe-inline'
# for styles only; scripts come solely from /static. frame-ancestors 'self' allows
# the HA frontend (same origin through ingress) and nothing else to frame the app.
CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'self'",
])
SECURITY_HEADERS = [
    (b"content-security-policy", CONTENT_SECURITY_POLICY.encode("ascii")),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
]


class SecurityHeadersMiddleware:
    """Adds CSP, nosniff and Referrer-Policy to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message) -> None:
            if message["type"] == "http.response.start":
                existing = {k.lower() for k, _ in message.get("headers", [])}
                headers = list(message.get("headers", []))
                headers += [(k, v) for k, v in SECURITY_HEADERS if k not in existing]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
