"""FastAPI application factory."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from haversack import __version__
from haversack.api.routes import router
from haversack.config import Config, load_config
from haversack.db.engine import init_db, session_factory
from haversack.scan.scanner import sync_roots


def _frontend_dist() -> Path | None:
    env = os.environ.get("HAVERSACK_FRONTEND_DIST")
    dist = Path(env) if env else Path(__file__).parents[3] / "frontend" / "dist"
    return dist if (dist / "index.html").is_file() else None


def create_app(config: Config) -> FastAPI:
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

    app = FastAPI(title="Haversack", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.mode = "lan"  # Task 3 adds the mode argument; lan keeps localhost-only owner behaviour
    app.include_router(router)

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
    """Import-string factory for `uvicorn --reload`; the config path comes from HAVERSACK_CONFIG."""
    return create_app(load_config(None))
