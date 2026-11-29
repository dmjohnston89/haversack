"""Request guards: a Host allowlist for the LAN owner port and cross-site write protection."""

import ipaddress
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}


def _split_host(value: str) -> tuple[str, str]:
    """Split a Host-style value into (lowercase host without brackets, port or '')."""
    value = value.strip().lower()
    if value.startswith("["):
        host, _, rest = value[1:].partition("]")
        return host, rest.lstrip(":")
    host, _, port = value.partition(":")
    return host, port


def host_allowed(host_header: str, extra: tuple[str, ...]) -> bool:
    """True for IP literals, localhost, *.local names and `extra` entries (ports are ignored)."""
    host, _ = _split_host(host_header)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return host == "localhost" or host.endswith(".local") or host in extra


def _norm_authority(host: str, port: str | int | None, default_port: int | None) -> str:
    if port in (None, "", default_port) or str(port) == str(default_port):
        return host
    return f"{host}:{port}"


def is_cross_site_write(method: str, headers) -> bool:
    """A non-safe request is cross-site if Sec-Fetch-Site says so or its Origin host:port differs from Host."""
    if method.upper() in SAFE_METHODS:
        return False
    if headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
        return True
    origin = headers.get("origin")
    if origin is None:
        return False
    parts = urlsplit(origin)
    try:
        origin_port = parts.port
    except ValueError:
        return True
    if not parts.hostname or parts.scheme not in DEFAULT_PORTS:
        return True
    default = DEFAULT_PORTS[parts.scheme]
    origin_auth = _norm_authority(parts.hostname.lower(), origin_port, default)
    host, port = _split_host(headers.get("host", ""))
    # The Host header carries no scheme, so elide the default port of the Origin's scheme.
    return origin_auth != _norm_authority(host, port, default)


class GuardMiddleware:
    """Pure ASGI: Host allowlist (lan mode only) and cross-site write check, before routing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        app = scope["app"]
        headers = Headers(scope=scope)
        detail = None
        if app.state.mode == "lan" and not host_allowed(headers.get("host", ""), app.state.config.lan_allowed_hosts):
            detail = "Host not allowed"
        elif is_cross_site_write(scope["method"], headers):
            detail = "Cross-site request blocked"
        if detail is not None:
            await JSONResponse({"detail": detail}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)
