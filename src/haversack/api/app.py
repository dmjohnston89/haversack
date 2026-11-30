"""FastAPI application factory."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from haversack import __version__
from haversack.api.auth import AccessVerifier
from haversack.api.guards import GuardMiddleware
from haversack.api.inbox import router as inbox_router
from haversack.api.routes import router
from haversack.api.seed import router as seed_router
from haversack.config import Config, load_config
from haversack.db.engine import init_db, session_factory
from haversack.scan.scanner import sync_roots


def _frontend_dist() -> Path | None:
    env = os.environ.get("HAVERSACK_FRONTEND_DIST")
    dist = Path(env) if env else Path(__file__).parents[3] / "frontend" / "dist"
    return dist if (dist / "index.html").is_file() else None


Mode = Literal["tunnel", "lan"]


def plan_servers(config: Config, tunnel_port: int) -> list[tuple[Mode, int]]:
    """The (mode, port) pairs to serve. The tunnel port needs [access]; the LAN owner port is opt-in."""
    if config.lan_owner_port == tunnel_port:
        raise ValueError(f"the tunnel port and lan_owner_port must differ (both are {tunnel_port})")
    plan: list[tuple[Mode, int]] = []
    if config.access is not None:
        plan.append(("tunnel", tunnel_port))
    if config.lan_owner_port is not None:
        plan.append(("lan", config.lan_owner_port))
    if not plan:
        raise ValueError("nothing to serve: set [access] for the tunnel port or lan_owner_port")
    return plan


def create_app(config: Config, mode: Mode) -> FastAPI:
    if mode == "tunnel" and config.access is None:
        raise ValueError("tunnel port needs [access] config")
    if mode not in ("tunnel", "lan"):
        raise ValueError(f"unknown mode {mode!r}")
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = init_db(config)
        app.state.session_factory = session_factory(engine)
        with app.state.session_factory() as session:
            sync_roots(session, config)
        try:
            yield
        finally:
            engine.dispose()

    docs: dict[str, None] = (
        {"docs_url": None, "redoc_url": None, "openapi_url": None} if mode == "tunnel" else {}
    )
    app = FastAPI(title="Haversack", version=__version__, lifespan=lifespan, **docs)
    app.state.config = config
    app.state.mode = mode
    if mode == "tunnel":
        app.state.verifier = AccessVerifier(config.access)
    app.add_middleware(GuardMiddleware)
    app.include_router(router)
    app.include_router(inbox_router)  # owner only
    app.include_router(seed_router)  # owner only

    dist = _frontend_dist()
    if dist is not None:
        index = dist / "index.html"
        assets = dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path == "api" or path.startswith("api/"):
                raise HTTPException(404, "Not Found")
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(dist.resolve()):
                return FileResponse(candidate)
            return FileResponse(index)

    return app


def app_factory() -> FastAPI:
    """Import-string factory for `uvicorn --reload`; config path and mode come from the environment.

    `haversack serve` sets HAVERSACK_MODE; with it missing or unknown this raises rather than guessing.
    """
    config = load_config(None)
    mode = os.environ.get("HAVERSACK_MODE", "")
    if mode == "lan" and config.lan_owner_port is None:
        raise ValueError("lan mode needs lan_owner_port in the config")
    return create_app(config, mode)  # type: ignore[arg-type]
