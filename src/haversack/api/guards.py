"""Request guards: a Host allowlist for the LAN owner port and cross-site write protection."""

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _split_host(value: str) -> tuple[str, int | None] | None:
    """Parse a Host-style value into (lowercase host without brackets, port or None); None if malformed."""
    value = value.strip().lower()
    if value.startswith("["):
        host, sep, rest = value[1:].partition("]")
        if not sep:
            return None
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
        port = ""
        if rest:
            if not rest.startswith(":"):
                return None
            port = rest[1:]
            if not port:
                return None
    else:
        host, _, port = value.partition(":")
        if ":" in port or not host:
            return None
        if any(c in host for c in "[]@/?# "):
            return None
        if value.endswith(":"):
            return None
    if port and not (port.isascii() and port.isdigit()):
        return None
    return host, int(port) if port else None


def host_allowed(host_header: str, extra: tuple[str, ...]) -> bool:
    """True for IP literals, localhost, *.local names and `extra` entries (ports are ignored)."""
    parsed = _split_host(host_header)
    if parsed is None or not parsed[0]:
        return False
    host = parsed[0]
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return host == "localhost" or host.endswith(".local") or host in extra


def is_cross_site_write(method: str, headers) -> bool:
    """A non-safe request is cross-site if Sec-Fetch-Site says so or its Origin host:port differs from Host.

    A malformed or non-origin Origin (`null`, path, query, fragment, userinfo) counts as cross-site.
    """
    if method.upper() in SAFE_METHODS:
        return False
    if headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        return True
    origin = headers.get("origin")
    if origin is None:
        return False
    if any(c in origin for c in "?#"):
        return True
    try:
        parts = urlsplit(origin)
        origin_port = parts.port
    except ValueError:
        return True
    if parts.scheme not in DEFAULT_PORTS or not parts.hostname or parts.path or parts.username or parts.password:
        return True
    default = DEFAULT_PORTS[parts.scheme]
    host = _split_host(headers.get("host", ""))
    if host is None:
        return True
    return (parts.hostname.lower(), origin_port or default) != (host[0], host[1] or default)


class GuardMiddleware:
    """Pure ASGI: Host allowlist (lan mode only) and cross-site write check, before routing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        app = scope["app"]
        headers = Headers(scope=scope)
        detail = None
        if len(headers.getlist("host")) > 1:
            detail = "Host not allowed"
        elif app.state.mode == "lan" and not host_allowed(headers.get("host", ""), app.state.config.lan_allowed_hosts):
            detail = "Host not allowed"
        elif is_cross_site_write(scope.get("method", "POST"), headers):  # a websocket handshake always counts
            detail = "Cross-site request blocked"
        if detail is not None:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008, "reason": detail})
            else:
                await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)
