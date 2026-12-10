"""Fábrica de la aplicación FastAPI.

`create_app()` no lee Settings: importar este módulo (tests, export del OpenAPI) no requiere
`.env` ni base de datos. La configuración se carga en el `lifespan`.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from asgi_correlation_id import CorrelationIdMiddleware
from fastapi import FastAPI

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.middleware import AccessLogMiddleware
from app.api.router import api_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import build_engine, build_session_factory
from app.services.utils_instrument import get_price_bands_config, get_tick_size_config

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Crea el engine y la fábrica de sesiones al arrancar y libera el pool al cerrar."""
    settings = get_settings()
    configure_logging(settings.app_env, settings.log_level)
    # Contra qué entornos opera el backend (reMarkets/producción). Solo hosts: nunca usuario,
    # secretos ni la URL completa.
    logger.info(
        "external_endpoints",
        primary_host=settings.primary_base_url.host,
        market_data_host=settings.market_data_base_url.host,
        market_data_auth_host=settings.market_data_auth0_token_url.host,
    )
    # Un TOML de ticks faltante o inválido corta el arranque con un error que nombra el
    # archivo y la tabla: nunca se arranca con una tabla parcial.
    tick_sizes = get_tick_size_config()
    logger.info("tick_sizes_loaded", version=tick_sizes.version, file=str(settings.tick_sizes_file))
    # Lo mismo con el TOML de bandas: inválido o faltante → no arranca (AC-10).
    price_bands = get_price_bands_config()
    logger.info(
        "price_bands_loaded", version=price_bands.version, file=str(settings.price_bands_file)
    )
    engine = build_engine(str(settings.database_url))
    app.state.session_factory = build_session_factory(engine)
    try:
        yield
    finally:
        await engine.dispose()


def create_app() -> FastAPI:
    """Construye la aplicación con el OpenAPI en `/api/openapi.json`."""
    app = FastAPI(
        title="matriz-trader API",
        version=__version__,
        lifespan=lifespan,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.include_router(api_router)
    # El último add_middleware es el más externo: CorrelationId envuelve a AccessLog, así el log
    # de acceso ya tiene el id. Un `X-Request-ID` entrante se reutiliza si es un UUID4 válido.
    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(CorrelationIdMiddleware, header_name="X-Request-ID")
    register_exception_handlers(app)
    return app


app = create_app()
