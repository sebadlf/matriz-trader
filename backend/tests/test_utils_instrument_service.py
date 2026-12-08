"""Servicio `utils_instrument` con dobles de prueba: tipo, precio base y tick size."""

import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

import httpx
import pytest
from market_data_client import (
    EntryValue,
    MarketDataAPIError,
    MarketDataDecodeError,
    MarketDataEntries,
    MarketDataSnapshot,
)
from matriz_client import InstrumentDetail, InstrumentId, MarketId, PrimaryAPIError
from structlog.testing import capture_logs

if TYPE_CHECKING:
    from matriz_client.types import CFICode

from app.core.config import get_settings
from app.domain.errors import (
    BasePriceUnavailableError,
    DomainError,
    InstrumentNotFoundError,
    MarketDataSymbolNotFoundError,
    MarketDataUnavailableError,
    TickSizeNotDefinedError,
    UnclassifiedInstrumentError,
)
from app.domain.tick_size import Side, TickSizeConfig
from app.domain.utils_instrument import CFI_TO_INSTRUMENT_TYPE, InstrumentType
from app.services.market_data import UNAVAILABLE_DETAIL
from app.services.utils_instrument import (
    CACHE_TTL,
    DEFAULT_MARKET_ID,
    InstrumentTypeCache,
    TickSizeConfigLoadError,
    get_base_price,
    get_instrument_type,
    get_tick_size,
    get_tick_size_config,
    load_tick_size_config,
)

NOW: Final = datetime(2026, 11, 25, 14, 0, 0, tzinfo=UTC)
SYMBOL: Final = "AL30 - 48hs"


class MutableClock:
    """Reloj fijo que el test puede adelantar."""

    def __init__(self, now: datetime = NOW) -> None:
        self.current = now

    def now(self) -> datetime:
        """La hora fijada por el test."""
        return self.current


def make_detail(
    cficode: str | None, symbol: str | None = SYMBOL, market_id: MarketId | None = "ROFX"
) -> InstrumentDetail:
    """Detalle mínimo. `cast`: `DYXTXR` y los CFI fuera de tabla no están en `CFICode`."""
    return InstrumentDetail(
        instrumentId=InstrumentId(marketId=market_id, symbol=symbol),
        cficode=cast("CFICode | None", cficode),
    )


class FakeSource:
    """Fuente fake: registra las consultas y devuelve un detalle o lanza una excepción."""

    def __init__(self, result: InstrumentDetail | Exception) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    async def get_instrument_detail(
        self, symbol: str, market_id: MarketId = "ROFX"
    ) -> InstrumentDetail:
        """Registra `(symbol, market_id)` y devuelve `result`."""
        self.calls.append((symbol, market_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make_cache() -> InstrumentTypeCache:
    """Caché propio por test, nunca el default del módulo."""
    return InstrumentTypeCache(MutableClock())


@pytest.mark.parametrize(("cficode", "expected"), sorted(CFI_TO_INSTRUMENT_TYPE.items()))
async def test_resolves_each_cfi_in_table(cficode: str, expected: InstrumentType) -> None:
    """AC-1, AC-4: cada CFI de la tabla da su miembro del enum, nunca un `str` crudo."""
    result = await get_instrument_type(
        FakeSource(make_detail(cficode)), SYMBOL, "ROFX", cache=make_cache()
    )
    assert result is expected
    assert type(result) is InstrumentType


async def test_queries_source_with_symbol_and_market() -> None:
    """AC-2: consulta un solo instrumento con el símbolo y el mercado pedidos."""
    source = FakeSource(make_detail("DBXXFR"))
    result = await get_instrument_type(source, SYMBOL, "ROFX", cache=make_cache())
    assert result is InstrumentType.OBLIGACION_NEGOCIABLE
    assert source.calls == [(SYMBOL, "ROFX")]


async def test_uses_rofx_by_default() -> None:
    """AC-3: sin `market_id` se usa `ROFX`, el default de `matriz-client`."""
    source = FakeSource(make_detail("ESXXXX"))
    await get_instrument_type(source, SYMBOL, cache=make_cache())
    assert DEFAULT_MARKET_ID == "ROFX"
    assert source.calls == [(SYMBOL, "ROFX")]


@pytest.mark.parametrize(
    "detail",
    [
        InstrumentDetail(),
        make_detail("ESXXXX", symbol="GGAL - 48hs"),
        make_detail("ESXXXX", symbol=SYMBOL.lower()),
        make_detail("ESXXXX", market_id=None),
    ],
    ids=["empty", "other-symbol", "case-differs", "no-market"],
)
async def test_mismatched_detail_raises_not_found(detail: InstrumentDetail) -> None:
    """AC-2, AC-6: un detalle vacío o de otro instrumento lanza `InstrumentNotFoundError`."""
    cache = make_cache()
    with pytest.raises(InstrumentNotFoundError) as exc_info:
        await get_instrument_type(FakeSource(detail), SYMBOL, "ROFX", cache=cache)
    assert isinstance(exc_info.value, DomainError)
    assert repr(SYMBOL) in exc_info.value.detail
    assert "'ROFX'" in exc_info.value.detail
    assert cache.get(SYMBOL, "ROFX") is None


@pytest.mark.parametrize("cficode", [None, "LRXXXX"])
async def test_unclassified_cfi_raises_and_logs(cficode: str | None) -> None:
    """AC-5: CFI `None` o fuera de la tabla → `warning` estructurado y error tipado."""
    cache = make_cache()
    with capture_logs() as logs, pytest.raises(UnclassifiedInstrumentError) as exc_info:
        await get_instrument_type(FakeSource(make_detail(cficode)), SYMBOL, "ROFX", cache=cache)
    detail = exc_info.value.detail
    assert repr(SYMBOL) in detail
    assert "'ROFX'" in detail
    assert repr(cficode) in detail
    assert logs == [
        {
            "event": "instrument_type_unclassified",
            "log_level": "warning",
            "symbol": SYMBOL,
            "market_id": "ROFX",
            "cficode": cficode,
        }
    ]
    assert cache.get(SYMBOL, "ROFX") is None


@pytest.mark.parametrize(
    "error",
    [PrimaryAPIError("ERROR", "not found"), httpx.ConnectError("boom")],
    ids=["primary-api-error", "network-error"],
)
async def test_propagates_source_exceptions(error: Exception) -> None:
    """AC-7: las excepciones de `matriz-client` y de red se propagan intactas, sin cachear."""
    source = FakeSource(error)
    cache = make_cache()
    with pytest.raises(type(error)) as exc_info:
        await get_instrument_type(source, SYMBOL, "ROFX", cache=cache)
    assert exc_info.value is error
    assert cache.get(SYMBOL, "ROFX") is None


async def test_caches_for_ten_minutes() -> None:
    """Caché: dentro de 10 minutos no consulta de nuevo; al vencer, sí."""
    clock = MutableClock()
    cache = InstrumentTypeCache(clock)
    source = FakeSource(make_detail("DBXXXX"))

    assert await get_instrument_type(source, SYMBOL, cache=cache) is InstrumentType.BONO
    clock.current = NOW + CACHE_TTL - timedelta(microseconds=1)
    assert await get_instrument_type(source, SYMBOL, cache=cache) is InstrumentType.BONO
    assert len(source.calls) == 1

    clock.current = NOW + CACHE_TTL
    assert await get_instrument_type(source, SYMBOL, cache=cache) is InstrumentType.BONO
    assert len(source.calls) == 2
    assert timedelta(minutes=10) == CACHE_TTL


async def test_cache_key_includes_symbol() -> None:
    """Caché: cada símbolo tiene su propia entrada."""
    cache = make_cache()
    cache.put("GGAL - 48hs", "ROFX", InstrumentType.ACCION)
    source = FakeSource(make_detail("DBXXXX"))
    assert await get_instrument_type(source, SYMBOL, cache=cache) is InstrumentType.BONO
    assert source.calls == [(SYMBOL, "ROFX")]


def test_cache_clear() -> None:
    """`clear()` vacía el caché."""
    cache = make_cache()
    cache.put(SYMBOL, "ROFX", InstrumentType.LETRA)
    assert cache.get(SYMBOL, "ROFX") is InstrumentType.LETRA
    cache.clear()
    assert cache.get(SYMBOL, "ROFX") is None


# --- get_base_price ------------------------------------------------------------------------

MD_SYMBOL: Final = "MERV - XMEV - GGAL - 48hs"


def make_snapshot(
    *,
    la: float | None = None,
    op: float | None = None,
    cl: float | None = None,
    symbol: str = MD_SYMBOL,
    market_id: str | None = "BYMA",
) -> MarketDataSnapshot:
    """Snapshot con último operado (`LA`), apertura (`OP`) y cierre anterior (`CL`)."""
    return MarketDataSnapshot(
        symbol=symbol,
        market_id=market_id,
        active=True,
        entries=[],
        market_data=MarketDataEntries(LA=EntryValue(price=la), OP=op, CL=EntryValue(price=cl)),
        staleness_seconds=None,
        received_at=0.0,
    )


def make_no_data_row() -> MarketDataSnapshot:
    """Fila «sin datos» de `get_latest`: `note` y `market_data` vacío (Null Object)."""
    return MarketDataSnapshot.from_api({"symbol": MD_SYMBOL, "note": "no data yet"})


class FakeMarketData:
    """`get_latest` fake: registra las consultas y devuelve snapshots o lanza una excepción."""

    def __init__(self, result: list[MarketDataSnapshot] | Exception) -> None:
        self.result = result
        self.calls: list[tuple[str, str | None]] = []

    async def get_latest(
        self, *, symbol: str, market_id: str | None = None, entries: str | None = None
    ) -> list[MarketDataSnapshot]:
        """Registra `(symbol, market_id)` y devuelve `result`."""
        del entries
        self.calls.append((symbol, market_id))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_base_price_prefers_last_traded() -> None:
    """AC-1: con LA, OP y CL presentes devuelve `LA.price` como `Decimal`."""
    source = FakeMarketData([make_snapshot(la=1234.5, op=1200.0, cl=1100.0)])
    price = await get_base_price(source, MD_SYMBOL)
    assert price == Decimal("1234.5")
    assert type(price) is Decimal
    assert source.calls == [(MD_SYMBOL, None)]


async def test_base_price_falls_back_to_open() -> None:
    """AC-2: sin último operado devuelve la apertura."""
    source = FakeMarketData([make_snapshot(op=1200.0, cl=1100.0)])
    assert await get_base_price(source, MD_SYMBOL) == Decimal("1200.0")


async def test_base_price_falls_back_to_previous_close() -> None:
    """AC-3: sin último operado ni apertura devuelve el cierre anterior."""
    source = FakeMarketData([make_snapshot(cl=1100.0)])
    assert await get_base_price(source, MD_SYMBOL) == Decimal("1100.0")


INVALID_PRICES: Final = [None, math.nan, math.inf, -math.inf, 0.0, -1.0]


@pytest.mark.parametrize("invalid", INVALID_PRICES)
async def test_invalid_last_falls_back_to_open(invalid: float | None) -> None:
    """AC-4: `LA` None, NaN, ±inf, cero o negativo cuenta como ausente."""
    source = FakeMarketData([make_snapshot(la=invalid, op=1200.0, cl=1100.0)])
    assert await get_base_price(source, MD_SYMBOL) == Decimal("1200.0")


@pytest.mark.parametrize("invalid", INVALID_PRICES)
async def test_invalid_open_falls_back_to_close(invalid: float | None) -> None:
    """AC-4: `OP` inválido cae al cierre anterior."""
    source = FakeMarketData([make_snapshot(la=invalid, op=invalid, cl=1100.0)])
    assert await get_base_price(source, MD_SYMBOL) == Decimal("1100.0")


@pytest.mark.parametrize(
    "snapshot",
    [
        make_snapshot(),
        make_snapshot(la=0.0, op=math.nan, cl=-5.0),
        make_no_data_row(),
    ],
    ids=["all-none", "all-invalid", "no-data-row"],
)
async def test_no_valid_price_raises(snapshot: MarketDataSnapshot) -> None:
    """AC-5: sin ningún precio válido (incluida la fila «sin datos») → error tipado."""
    with pytest.raises(BasePriceUnavailableError) as exc_info:
        await get_base_price(FakeMarketData([snapshot]), MD_SYMBOL)
    assert isinstance(exc_info.value, DomainError)
    assert repr(MD_SYMBOL) in exc_info.value.detail


@pytest.mark.parametrize(
    "snapshots",
    [[], [make_snapshot(la=10.0, symbol="MERV - XMEV - YPFD - 48hs")]],
    ids=["empty", "other-symbol"],
)
async def test_missing_symbol_raises(snapshots: list[MarketDataSnapshot]) -> None:
    """AC-6: la market data no tiene el símbolo pedido."""
    with pytest.raises(MarketDataSymbolNotFoundError) as exc_info:
        await get_base_price(FakeMarketData(snapshots), MD_SYMBOL)
    assert isinstance(exc_info.value, DomainError)
    assert repr(MD_SYMBOL) in exc_info.value.detail


async def test_filters_by_market_id_when_given() -> None:
    """Con `market_id` se pasa a `get_latest` y se ignoran filas de otro mercado."""
    source = FakeMarketData(
        [make_snapshot(la=1.0, market_id="OTRO"), make_snapshot(la=2.0, market_id="BYMA")]
    )
    assert await get_base_price(source, MD_SYMBOL, market_id="BYMA") == Decimal("2.0")
    assert source.calls == [(MD_SYMBOL, "BYMA")]


@pytest.mark.parametrize(
    ("error", "status_code"),
    [
        (MarketDataAPIError(503, "upstream down https://secret"), 503),
        (MarketDataDecodeError(".LA", "float", "str", "MarketDataEntries"), None),
        (httpx.ConnectError("boom https://secret"), None),
    ],
    ids=["api-error", "decode-error", "network-error"],
)
async def test_library_errors_become_unavailable(error: Exception, status_code: int | None) -> None:
    """AC-7: errores de la librería o de red → `MarketDataUnavailableError`, log sin mensaje."""
    with capture_logs() as logs, pytest.raises(MarketDataUnavailableError) as exc_info:
        await get_base_price(FakeMarketData(error), MD_SYMBOL)
    assert exc_info.value.__cause__ is error
    assert exc_info.value.detail == UNAVAILABLE_DETAIL
    assert logs == [
        {
            "event": "base_price_fetch_failed",
            "log_level": "warning",
            "symbol": MD_SYMBOL,
            "error_type": type(error).__name__,
            "status_code": status_code,
        }
    ]
    assert "secret" not in str(logs)


async def test_converts_via_str_without_dividing() -> None:
    """AC-8: `0.1` → `Decimal("0.1")` (no `Decimal(0.1)`); 75 no se divide por 100."""
    assert await get_base_price(FakeMarketData([make_snapshot(la=0.1)]), MD_SYMBOL) == Decimal(
        "0.1"
    )
    assert await get_base_price(FakeMarketData([make_snapshot(la=75.0)]), MD_SYMBOL) == Decimal(
        "75.0"
    )


# --- load_tick_size_config / get_tick_size_config -------------------------------------------

TEST_TOML: Final = """
version = "test"

[tablas]
general = [{ hasta = "100", tick = "0.7" }, { tick = "3" }]
lider = [{ hasta = "100", tick = "0.3" }, { tick = "9" }]

[asignacion]
ACCION = "general"
CEDEAR = "general"
BONO = "general"
OBLIGACION_NEGOCIABLE = "general"
LETRA = "general"
FUTURO = "sin_tabla"
OPCION_SOBRE_ACCION = "sin_tabla"
OPCION_SOBRE_FUTURO = "sin_tabla"

[panel_lider]
tabla = "lider"
simbolos = ["GGAL"]
"""


def write_toml(tmp_path: Path, content: str = TEST_TOML) -> Path:
    """Escribe un TOML de ticks de prueba y devuelve su ruta."""
    path = tmp_path / "ticks.toml"
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def tick_config(tmp_path: Path) -> TickSizeConfig:
    """Config de prueba con ticks distintos de los del Anexo."""
    return load_tick_size_config(write_toml(tmp_path))


@pytest.fixture
def clear_tick_caches() -> Iterator[None]:
    """Limpia los cachés de `Settings` y de la config de ticks antes y después."""
    get_settings.cache_clear()
    get_tick_size_config.cache_clear()
    yield
    get_settings.cache_clear()
    get_tick_size_config.cache_clear()


def test_load_tick_size_config_reads_decimals(tick_config: TickSizeConfig) -> None:
    """El TOML se valida y los valores son `Decimal` exactos."""
    assert tick_config.version == "test"
    assert tick_config.tables["general"].ranges[0].tick == Decimal("0.7")
    assert tick_config.assignment[InstrumentType.FUTURO] is None


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        (None, "no se pudo leer"),
        ("version = ", "TOML inválido"),
        (TEST_TOML.replace('tick = "0.7"', 'tick = "0"'), "tablas.general[0]"),
    ],
    ids=["missing", "syntax", "invalid-tick"],
)
def test_load_tick_size_config_errors_name_file(
    tmp_path: Path, content: str | None, fragment: str
) -> None:
    """Archivo faltante, TOML inválido o config inválida → error con la ruta y la ubicación."""
    path = tmp_path / "ticks.toml" if content is None else write_toml(tmp_path, content)
    with pytest.raises(TickSizeConfigLoadError) as exc_info:
        load_tick_size_config(path)
    message = str(exc_info.value)
    assert str(path) in message
    assert fragment in message


@pytest.mark.usefixtures("clear_tick_caches")
def test_get_tick_size_config_uses_settings_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La config del proceso sale de `TICK_SIZES_FILE` y se cachea."""
    monkeypatch.setenv("TICK_SIZES_FILE", str(write_toml(tmp_path)))
    config = get_tick_size_config()
    assert config.version == "test"
    assert get_tick_size_config() is config


# --- get_tick_size -------------------------------------------------------------------------


def cfi_for(instrument_type: InstrumentType) -> str:
    """Un CFI de la tabla que clasifica como `instrument_type`."""
    return next(cfi for cfi, kind in CFI_TO_INSTRUMENT_TYPE.items() if kind is instrument_type)


def make_md_detail(instrument_type: InstrumentType, symbol: str = MD_SYMBOL) -> InstrumentDetail:
    """Detalle de Matriz para `symbol` en ROFX con el CFI de `instrument_type`."""
    return make_detail(cfi_for(instrument_type), symbol=symbol)


@pytest.mark.parametrize(
    ("symbol", "price", "side", "expected"),
    [
        ("MERV - XMEV - HAVA - 48hs", 50.0, "BUY", Decimal("0.7")),
        ("MERV - XMEV - HAVA - 48hs", 100.0, "SELL", Decimal("0.7")),
        ("MERV - XMEV - HAVA - 48hs", 100.0, "BUY", Decimal(3)),
        ("MERV - XMEV - GGAL - 48hs", 50.0, "SELL", Decimal("0.3")),
        ("MERV - XMEV - GGAL - 48hs", 150.0, "BUY", Decimal(9)),
    ],
)
async def test_get_tick_size_uses_type_price_and_config(
    tick_config: TickSizeConfig, symbol: str, price: float, side: Side, expected: Decimal
) -> None:
    """AC-9: consulta tipo y precio una vez cada uno; el tick sale de la config inyectada."""
    instruments = FakeSource(make_md_detail(InstrumentType.ACCION, symbol))
    market_data = FakeMarketData([make_snapshot(la=price, symbol=symbol)])
    tick = await get_tick_size(
        instruments,
        market_data,
        symbol,
        side,
        market_data_market_id="BYMA",
        tick_sizes=tick_config,
        cache=make_cache(),
    )
    assert tick == expected
    assert instruments.calls == [(symbol, "ROFX")]
    assert market_data.calls == [(symbol, "BYMA")]


async def test_get_tick_size_does_not_divide_fixed_income(tick_config: TickSizeConfig) -> None:
    """Renta fija: un `BONO` a 75 usa la tabla sin dividir el precio por 100."""
    tick = await get_tick_size(
        FakeSource(make_md_detail(InstrumentType.BONO)),
        FakeMarketData([make_snapshot(la=75.0)]),
        MD_SYMBOL,
        "BUY",
        tick_sizes=tick_config,
        cache=make_cache(),
    )
    assert tick == Decimal("0.7")


@pytest.mark.usefixtures("clear_tick_caches")
async def test_get_tick_size_defaults_to_process_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin `tick_sizes` usa `get_tick_size_config()`."""
    monkeypatch.setenv("TICK_SIZES_FILE", str(write_toml(tmp_path)))
    tick = await get_tick_size(
        FakeSource(make_md_detail(InstrumentType.CEDEAR)),
        FakeMarketData([make_snapshot(la=150.0)]),
        MD_SYMBOL,
        "SELL",
        cache=make_cache(),
    )
    assert tick == Decimal(3)


@pytest.mark.parametrize(
    "instrument_type",
    [
        InstrumentType.FUTURO,
        InstrumentType.OPCION_SOBRE_ACCION,
        InstrumentType.OPCION_SOBRE_FUTURO,
    ],
)
async def test_type_without_table_raises_without_market_data(
    tick_config: TickSizeConfig, instrument_type: InstrumentType
) -> None:
    """AC-18: tipo sin tabla → `TickSizeNotDefinedError` con símbolo y tipo; no pide precio."""
    market_data = FakeMarketData([make_snapshot(la=10.0)])
    with pytest.raises(TickSizeNotDefinedError) as exc_info:
        await get_tick_size(
            FakeSource(make_md_detail(instrument_type)),
            market_data,
            MD_SYMBOL,
            "BUY",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert isinstance(exc_info.value, DomainError)
    assert repr(MD_SYMBOL) in exc_info.value.detail
    assert str(instrument_type) in exc_info.value.detail
    assert market_data.calls == []


@pytest.mark.parametrize(
    "error",
    [
        InstrumentNotFoundError("no existe"),
        UnclassifiedInstrumentError("sin clasificar"),
        PrimaryAPIError("ERROR", "boom"),
    ],
    ids=["not-found", "unclassified", "primary-api-error"],
)
async def test_propagates_instrument_type_errors(
    tick_config: TickSizeConfig, error: Exception
) -> None:
    """AC-19: un error de `get_instrument_type` se propaga intacto, sin pedir precio."""
    market_data = FakeMarketData([make_snapshot(la=10.0)])
    with pytest.raises(type(error)) as exc_info:
        await get_tick_size(
            FakeSource(error),
            market_data,
            MD_SYMBOL,
            "BUY",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert exc_info.value is error
    assert market_data.calls == []


@pytest.mark.parametrize(
    "error",
    [
        BasePriceUnavailableError("sin precio"),
        MarketDataUnavailableError("caído"),
        MarketDataSymbolNotFoundError("sin símbolo"),
    ],
    ids=["no-price", "unavailable", "symbol-not-found"],
)
async def test_propagates_base_price_errors(
    tick_config: TickSizeConfig, monkeypatch: pytest.MonkeyPatch, error: DomainError
) -> None:
    """AC-19: un error de `get_base_price` se propaga intacto desde `get_tick_size`."""

    async def failing_base_price(*_args: object, **_kwargs: object) -> Decimal:
        raise error

    monkeypatch.setattr("app.services.utils_instrument.get_base_price", failing_base_price)
    with pytest.raises(type(error)) as exc_info:
        await get_tick_size(
            FakeSource(make_md_detail(InstrumentType.ACCION)),
            FakeMarketData([]),
            MD_SYMBOL,
            "BUY",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert exc_info.value is error
