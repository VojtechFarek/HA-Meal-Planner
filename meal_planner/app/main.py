"""App factory, lifespan and middleware wiring."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Config, load_config
from .db import Database, init_db
from .repositories import recipes as recipes_repo
from .llm import create_llm_client
from .clock import Clock
from .ha import create_ha_client
from .ha.client import HAClient
from .ha.sync import HASync
from .services.autoplan import AutoPlanner
from .services.importer import default_resolver
from .middleware import IngressMiddleware, SecurityHeadersMiddleware, SyncTriggerMiddleware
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


def create_app(config: Config | None = None, ha_client: Optional[HAClient] = None) -> FastAPI:
    """`ha_client` overrides the Home Assistant client (tests)."""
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
                client = ha_client or create_ha_client(config, http)
                ha_task = None
                if client is not None:  # None: no token, sensors disabled (logged)
                    app.state.ha_sync = HASync(app.state.db, client, app.state.clock)
                    ha_task = asyncio.create_task(app.state.ha_sync.run_forever())
                app.state.ha_client = client
                app.state.auto_planner = AutoPlanner(
                    app.state.db,
                    llm_getter=lambda: app.state.llm,
                    ha_client=client,
                    clock=app.state.clock,
                    url_getter=lambda: (app.state.ha_sync.ingress_url or "") if app.state.ha_sync else "",
                )
                plan_task = asyncio.create_task(app.state.auto_planner.run_forever())
                try:
                    yield
                finally:
                    plan_task.cancel()
                    if ha_task is not None:
                        ha_task.cancel()
                        app.state.ha_sync.cancel()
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
    app.state.ha_sync = None
    app.state.ha_client = None
    app.state.url_resolver = default_resolver  # recipe import DNS check (tests override)
    app.state.auto_planner = None
    app.state.clock = Clock()
    app.state.photos = PhotoStore(config.data_dir / "photos")

    @app.get("/health", include_in_schema=False)
    async def health() -> dict:
        return {"status": "ok", "version": __version__}

    if config.dev_mode:
        @app.get("/dev/ha-states", include_in_schema=False)
        async def dev_ha_states() -> dict:
            """Dev only: what the fake Home Assistant has received."""
            sync = app.state.ha_sync
            client = getattr(sync, "client", None)
            return {
                "last_error": getattr(sync, "last_error", None),
                "states": getattr(client, "states", {}),
            }

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    for module in (planner, cookbook, shopping, settings):
        app.include_router(module.router)

    app.add_middleware(SyncTriggerMiddleware)
    app.add_middleware(IngressMiddleware, config=config)
    app.add_middleware(SecurityHeadersMiddleware)  # outermost: also on 403/400 responses
    return app


def _module_app() -> FastAPI:
    config = load_config()
    _setup_logging(config)
    return create_app(config)


app = _module_app()
