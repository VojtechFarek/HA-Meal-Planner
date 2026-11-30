"""App factory, lifespan and middleware wiring."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Config, load_config
from .middleware import IngressMiddleware
from .routes import cookbook, planner, settings, shopping
from .web import STATIC_DIR

logger = logging.getLogger("meal_planner")


def _setup_logging(config: Config) -> None:
    logging.basicConfig(
        level=config.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger().setLevel(config.log_level.upper())


def create_app(config: Config | None = None) -> FastAPI:
    config = config or load_config()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config.data_dir.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Jídelníček %s starting (dev=%s, ai=%s)",
            __version__,
            config.dev_mode,
            f"{config.llm_provider}/{config.effective_model}" if config.ai_enabled else "off",
        )
        yield

    app = FastAPI(
        title="Jídelníček",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.config = config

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
