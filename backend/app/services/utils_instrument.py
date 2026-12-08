"""Utilidades de instrumento: tipo, precio base y tick size.

- Tipo: consulta un solo instrumento con `get_instrument_detail(symbol, market_id)`, lo
  clasifica con la tabla CFI pura de `app.domain.utils_instrument` y lo cachea 10 minutos.
  Las excepciones de `matriz-client` y de red se propagan sin tocar.
- Precio base: `get_latest(symbol=...)` de `market-data-client`; último operado, si no
  apertura, si no cierre anterior.
- Tick size: tabla del TOML de `Settings.tick_sizes_file`, elegida y buscada con las
  funciones puras de `app.domain.tick_size`.
"""

import functools
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Final, Protocol

import httpx
import structlog
from market_data_client import MarketDataError, MarketDataSnapshot
from matriz_client import InstrumentDetail, MarketId

from app.core.clock import Clock, SystemClock
from app.core.config import get_settings
from app.domain.errors import (
    BasePriceUnavailableError,
    InstrumentNotFoundError,
    MarketDataSymbolNotFoundError,
    MarketDataUnavailableError,
    TickSizeNotDefinedError,
    UnclassifiedInstrumentError,
)
from app.domain.market_data import to_decimal
from app.domain.tick_size import (
    Side,
    TickSizeConfig,
    TickSizeConfigError,
    lookup_tick,
    parse_tick_size_config,
    resolve_table,
)
from app.domain.utils_instrument import InstrumentType, classify_cficode
from app.services.market_data import UNAVAILABLE_DETAIL

logger = structlog.get_logger(__name__)

CACHE_TTL: Final = timedelta(minutes=10)
DEFAULT_MARKET_ID: Final[MarketId] = "ROFX"
"""Mismo default que `matriz-client` (AC-3)."""


class InstrumentDetailSource(Protocol):
    """Lo que el servicio usa de `matriz_client.AsyncClient`; se reemplaza en tests."""

    async def get_instrument_detail(
        self, symbol: str, market_id: MarketId = "ROFX"
    ) -> InstrumentDetail:
        """Detalle de un instrumento por símbolo y mercado."""
        ...


@dataclass(frozen=True, slots=True)
class _CacheEntry:
    instrument_type: InstrumentType
    expires_at: datetime  # UTC, con tzinfo


class InstrumentTypeCache:
    """Caché en memoria por `(market_id, symbol)`; solo guarda resoluciones exitosas."""

    def __init__(self, clock: Clock, ttl: timedelta = CACHE_TTL) -> None:
        self._clock = clock
        self._ttl = ttl
        self._entries: dict[tuple[str, str], _CacheEntry] = {}

    def get(self, symbol: str, market_id: str) -> InstrumentType | None:
        """El tipo cacheado si sigue vigente; `None` si no hay entrada o venció."""
        key = (market_id, symbol)
        entry = self._entries.get(key)
        if entry is None:
            return None
        if self._clock.now() >= entry.expires_at:
            del self._entries[key]
            return None
        return entry.instrument_type

    def put(self, symbol: str, market_id: str, instrument_type: InstrumentType) -> None:
        """Guarda el tipo con vencimiento `now + ttl`."""
        self._entries[(market_id, symbol)] = _CacheEntry(
            instrument_type=instrument_type, expires_at=self._clock.now() + self._ttl
        )

    def clear(self) -> None:
        """Vacía el caché."""
        self._entries.clear()


_default_cache: Final = InstrumentTypeCache(SystemClock())


async def get_instrument_type(
    source: InstrumentDetailSource,
    symbol: str,
    market_id: MarketId = DEFAULT_MARKET_ID,
    *,
    cache: InstrumentTypeCache = _default_cache,
) -> InstrumentType:
    """Tipo del instrumento `symbol` en `market_id` (AC-1 a AC-7).

    - Hit vigente del caché → se devuelve sin consultar a Matriz.
    - Detalle cuyo `instrumentId` no coincide exactamente → `InstrumentNotFoundError` (AC-2, AC-6).
    - CFI `None` o fuera de la tabla → log `warning` y `UnclassifiedInstrumentError` (AC-5).
    - Excepciones de `matriz-client` o de red → se propagan intactas (AC-7).
    """
    cached = cache.get(symbol, market_id)
    if cached is not None:
        return cached

    detail = await source.get_instrument_detail(symbol, market_id)
    if detail.instrumentId.symbol != symbol or detail.instrumentId.marketId != market_id:
        raise InstrumentNotFoundError(
            f"No existe el instrumento {symbol!r} en el mercado {market_id!r}."
        )

    instrument_type = classify_cficode(detail.cficode)
    if instrument_type is None:
        logger.warning(
            "instrument_type_unclassified",
            symbol=symbol,
            market_id=market_id,
            cficode=detail.cficode,
        )
        raise UnclassifiedInstrumentError(
            f"El instrumento {symbol!r} del mercado {market_id!r} tiene un CFI sin clasificar: "
            f"{detail.cficode!r}."
        )

    cache.put(symbol, market_id, instrument_type)
    return instrument_type


class LatestMarketDataSource(Protocol):
    """Lo que el servicio usa de `market_data_client.AsyncClient`; se reemplaza en tests."""

    async def get_latest(
        self, *, symbol: str, market_id: str | None = None, entries: str | None = None
    ) -> list[MarketDataSnapshot]:
        """Últimos snapshots de market data para `symbol`."""
        ...


def _find_snapshot(
    snapshots: list[MarketDataSnapshot], symbol: str, market_id: str | None
) -> MarketDataSnapshot | None:
    for snapshot in snapshots:
        if snapshot.symbol == symbol and (market_id is None or snapshot.market_id == market_id):
            return snapshot
    return None


async def get_base_price(
    source: LatestMarketDataSource, symbol: str, *, market_id: str | None = None
) -> Decimal:
    """Precio base: `LA.price`, si no `OP`, si no `CL.price` (AC-1 a AC-8).

    - Un candidato `None`, NaN, ±inf, cero o negativo cuenta como ausente (AC-4).
    - Se convierte con `Decimal(str(x))` y no se divide por 100 (AC-8).
    - Sin fila para `symbol` → `MarketDataSymbolNotFoundError` (AC-6).
    - Ningún candidato válido (incluida la fila «sin datos») → `BasePriceUnavailableError` (AC-5).
    - `MarketDataError` o `httpx.HTTPError` → log sin el mensaje y
      `MarketDataUnavailableError` (AC-7).
    """
    try:
        snapshots = await source.get_latest(symbol=symbol, market_id=market_id)
    except (MarketDataError, httpx.HTTPError) as exc:
        logger.warning(
            "base_price_fetch_failed",
            symbol=symbol,
            error_type=type(exc).__name__,
            status_code=getattr(exc, "status_code", None),
        )
        raise MarketDataUnavailableError(UNAVAILABLE_DETAIL) from exc

    snapshot = _find_snapshot(snapshots, symbol, market_id)
    if snapshot is None:
        raise MarketDataSymbolNotFoundError(f"No hay market data para {symbol!r}.")

    data = snapshot.market_data
    for candidate in (to_decimal(data.LA.price), to_decimal(data.OP), to_decimal(data.CL.price)):
        if candidate is not None and candidate > 0:
            return candidate
    raise BasePriceUnavailableError(
        f"{symbol!r} no tiene último operado, apertura ni cierre anterior."
    )


class TickSizeConfigLoadError(RuntimeError):
    """El archivo de ticks no se pudo cargar; el mensaje nombra archivo, tabla o rango (AC-16)."""


def load_tick_size_config(path: Path) -> TickSizeConfig:
    """Lee `path` con `tomllib.load(f, parse_float=Decimal)` y valida con `parse_tick_size_config`.

    Archivo faltante o ilegible, TOML inválido o `TickSizeConfigError` →
    `TickSizeConfigLoadError` con el mensaje `"{path}: {location}: {reason}"` (AC-16).
    """
    try:
        with path.open("rb") as file:
            raw = tomllib.load(file, parse_float=Decimal)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise TickSizeConfigLoadError(f"{path}: no se pudo leer el archivo: {reason}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise TickSizeConfigLoadError(f"{path}: TOML inválido: {exc}") from exc
    try:
        return parse_tick_size_config(raw)
    except TickSizeConfigError as exc:
        raise TickSizeConfigLoadError(f"{path}: {exc.location}: {exc.reason}") from exc


@functools.cache
def get_tick_size_config() -> TickSizeConfig:
    """Config del proceso: `load_tick_size_config(get_settings().tick_sizes_file)` (AC-14).

    Se cachea por proceso; un cambio en el TOML se toma al reiniciar.
    """
    return load_tick_size_config(get_settings().tick_sizes_file)


async def get_tick_size(  # noqa: PLR0913 — firma fijada por el plan: fuentes, símbolo, lado y overrides
    instrument_source: InstrumentDetailSource,
    market_data_source: LatestMarketDataSource,
    symbol: str,
    side: Side,
    *,
    market_id: MarketId = DEFAULT_MARKET_ID,
    market_data_market_id: str | None = None,
    tick_sizes: TickSizeConfig | None = None,
    cache: InstrumentTypeCache = _default_cache,
) -> Decimal:
    """Tick para desplazar el precio base en la dirección `side` (AC-9 a AC-19).

    `side` es la dirección del desplazamiento respecto del precio base (`BUY` sube,
    `SELL` baja), no la punta del libro. `tick_sizes=None` → `get_tick_size_config()`.
    Tipo sin tabla → `TickSizeNotDefinedError` sin consultar market data (AC-18). Los
    errores de `get_instrument_type` y `get_base_price` se propagan intactos (AC-19).
    """
    config = tick_sizes if tick_sizes is not None else get_tick_size_config()
    instrument_type = await get_instrument_type(instrument_source, symbol, market_id, cache=cache)
    table = resolve_table(config, instrument_type, symbol)
    if table is None:
        raise TickSizeNotDefinedError(
            f"No hay tabla de ticks para {symbol!r} (tipo {instrument_type})."
        )
    price = await get_base_price(market_data_source, symbol, market_id=market_data_market_id)
    return lookup_tick(table, price, side)
