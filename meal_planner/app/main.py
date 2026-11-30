"""App factory, lifespan and middleware wiring."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Config, load_config
from .db import Database, init_db
from .repositories import recipes as recipes_repo
from .llm import create_llm_client
from .middleware import IngressMiddleware
from .photos import PhotoStore
from .routes import cookbook, planner, settings, shopping
from .web import STATIC_DIR

logger = logging.getLogger("meal_planner")


def _setup_logging(config: Config) -> None:
    logging.basicConfig(
        level=config.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger().setLevel(config.log_level.upper())


DRAFT_CLEANUP_INTERVAL_S = 24 * 3600


async def _draft_cleanup_loop(db: Database) -> None:
    """Delete stale AI drafts at startup and then once a day."""
    while True:
        try:
            with db.connection() as conn:
                deleted = recipes_repo.delete_stale_drafts(conn)
            if deleted:
                logger.info("Deleted %d stale AI drafts", deleted)
        except Exception:  # never let the loop die
            logger.exception("Draft cleanup failed")
        await asyncio.sleep(DRAFT_CLEANUP_INTERVAL_S)


def create_app(config: Config | None = None) -> FastAPI:
    config = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.db = init_db(config.db_path)
        cleanup = asyncio.create_task(_draft_cleanup_loop(app.state.db))
        try:
            async with httpx.AsyncClient() as http:
                app.state.http = http
                app.state.llm = create_llm_client(config, http)
                llm = app.state.llm
                logger.info(
                    "Jídelníček %s starting (dev=%s, ai=%s)",
                    __version__,
                    config.dev_mode,
                    f"{llm.provider}/{llm.model}" if llm else "off",
                )
                yield
        finally:
            cleanup.cancel()

    app = FastAPI(
        title="Jídelníček",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = config
    app.state.llm = None
    app.state.photos = PhotoStore(config.data_dir / "photos")

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok", "version": __version__}

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    for module in (planner, cookbook, shopping, settings):
        app.include_router(module.router)

    app.add_middleware(IngressMiddleware, config=config)
    return app


def _module_app() -> FastAPI:
    config = load_config()
    _setup_logging(config)
    return create_app(config)


app = _module_app()
