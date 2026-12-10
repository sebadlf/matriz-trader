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
    BookLevel,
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

from app.core.config import DEFAULT_PRICE_BANDS_FILE, get_settings
from app.domain.errors import (
    BasePriceUnavailableError,
    DomainError,
    InstrumentNotFoundError,
    MarketDataSymbolNotFoundError,
    MarketDataUnavailableError,
    TickSizeNotDefinedError,
    UnclassifiedInstrumentError,
)
from app.domain.price_bands import PriceBandsConfig
from app.domain.tick_size import Side, TickSizeConfig
from app.domain.utils_instrument import CFI_TO_INSTRUMENT_TYPE, InstrumentType
from app.services.market_data import UNAVAILABLE_DETAIL
from app.services.utils_instrument import (
    CACHE_TTL,
    DEFAULT_MARKET_ID,
    InstrumentTypeCache,
    TickSizeConfigLoadError,
    get_base_price,
    get_best_possible_price,
    get_instrument_type,
    get_price_bands_config,
    get_tick_size,
    get_tick_size_config,
    is_within_price_bands,
    load_price_bands_config,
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


def make_snapshot(  # noqa: PLR0913 — un parámetro por entrada del snapshot
    *,
    la: float | None = None,
    op: float | None = None,
    cl: float | None = None,
    bi: tuple[float | None, ...] = (),
    of: tuple[float | None, ...] = (),
    symbol: str = MD_SYMBOL,
    market_id: str | None = "BYMA",
) -> MarketDataSnapshot:
    """Snapshot con último operado (`LA`), apertura (`OP`), cierre anterior (`CL`) y libro."""
    return MarketDataSnapshot(
        symbol=symbol,
        market_id=market_id,
        active=True,
        entries=[],
        market_data=MarketDataEntries(
            LA=EntryValue(price=la),
            OP=op,
            CL=EntryValue(price=cl),
            BI=[BookLevel(price=p, size=1) for p in bi],
            OF=[BookLevel(price=p, size=1) for p in of],
        ),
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

HAVA: Final = "MERV - XMEV - HAVA - 48hs"
GGAL: Final = "MERV - XMEV - GGAL - 48hs"


@pytest.mark.parametrize(
    ("symbol", "price", "side", "expected"),
    [
        (HAVA, Decimal(50), "BUY", Decimal("0.7")),
        (HAVA, Decimal(100), "SELL", Decimal("0.7")),
        (HAVA, Decimal(100), "BUY", Decimal(3)),
        (GGAL, Decimal(50), "SELL", Decimal("0.3")),
        (GGAL, Decimal(150), "BUY", Decimal(9)),
    ],
)
def test_get_tick_size_uses_type_price_and_config(
    tick_config: TickSizeConfig, symbol: str, price: Decimal, side: Side, expected: Decimal
) -> None:
    """AC-9: el tick sale de la config inyectada según tipo, Panel líder, precio y lado."""
    tick = get_tick_size(symbol, InstrumentType.ACCION, side, price, tick_sizes=tick_config)
    assert tick == expected


def test_get_tick_size_does_not_divide_fixed_income(tick_config: TickSizeConfig) -> None:
    """Renta fija: un `BONO` a 75 usa la tabla sin dividir el precio por 100."""
    tick = get_tick_size(MD_SYMBOL, InstrumentType.BONO, "BUY", Decimal(75), tick_sizes=tick_config)
    assert tick == Decimal("0.7")


@pytest.mark.usefixtures("clear_tick_caches")
def test_get_tick_size_defaults_to_process_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin `tick_sizes` usa `get_tick_size_config()`."""
    monkeypatch.setenv("TICK_SIZES_FILE", str(write_toml(tmp_path)))
    tick = get_tick_size(MD_SYMBOL, InstrumentType.CEDEAR, "SELL", Decimal(150))
    assert tick == Decimal(3)


@pytest.mark.parametrize(
    "instrument_type",
    [
        InstrumentType.FUTURO,
        InstrumentType.OPCION_SOBRE_ACCION,
        InstrumentType.OPCION_SOBRE_FUTURO,
    ],
)
def test_type_without_table_raises(
    tick_config: TickSizeConfig, instrument_type: InstrumentType
) -> None:
    """AC-18: tipo sin tabla → `TickSizeNotDefinedError` con símbolo y tipo."""
    with pytest.raises(TickSizeNotDefinedError) as exc_info:
        get_tick_size(MD_SYMBOL, instrument_type, "BUY", Decimal(10), tick_sizes=tick_config)
    assert isinstance(exc_info.value, DomainError)
    assert repr(MD_SYMBOL) in exc_info.value.detail
    assert str(instrument_type) in exc_info.value.detail


# --- is_within_price_bands -----------------------------------------------------------------

NO_BAND_TYPES: Final = (
    InstrumentType.FUTURO,
    InstrumentType.OPCION_SOBRE_ACCION,
    InstrumentType.OPCION_SOBRE_FUTURO,
)


def cfi_of(instrument_type: InstrumentType) -> str:
    """Un CFI de la tabla que clasifica como `instrument_type`."""
    return min(cfi for cfi, t in CFI_TO_INSTRUMENT_TYPE.items() if t is instrument_type)


def instrument_source_for(instrument_type: InstrumentType) -> FakeSource:
    """Fuente de Matriz que devuelve el detalle de `MD_SYMBOL` con el tipo pedido."""
    return FakeSource(make_detail(cfi_of(instrument_type), symbol=MD_SYMBOL))


@pytest.fixture(scope="module")
def anexo_bands() -> PriceBandsConfig:
    """Bandas del TOML versionado (Anexo BYMA N° 3569)."""
    return load_price_bands_config(DEFAULT_PRICE_BANDS_FILE)


@pytest.mark.parametrize(
    ("instrument_type", "base", "price", "expected"),
    [
        (InstrumentType.ACCION, 1000.0, "1050", True),
        (InstrumentType.ACCION, 1000.0, "1050.01", False),
        (InstrumentType.ACCION, 1000.0, "950", True),
        (InstrumentType.ACCION, 1000.0, "949.99", False),
        (InstrumentType.CEDEAR, 1000.0, "1000", True),
        (InstrumentType.CEDEAR, 1000.0, "1050.01", False),
        (InstrumentType.BONO, 100.0, "97", True),
        (InstrumentType.BONO, 100.0, "96.99", False),
        (InstrumentType.BONO, 100.0, "103", True),
        (InstrumentType.BONO, 100.0, "103.01", False),
        (InstrumentType.OBLIGACION_NEGOCIABLE, 100.0, "103.01", False),
        (InstrumentType.LETRA, 100.0, "96.99", False),
    ],
)
async def test_price_bands_by_type(
    anexo_bands: PriceBandsConfig,
    instrument_type: InstrumentType,
    base: float,
    price: str,
    expected: bool,  # noqa: FBT001 — valor esperado del parametrize
) -> None:
    """AC-1 a AC-4: 5 % en renta variable y 3 % en renta fija, límites incluidos."""
    instruments = instrument_source_for(instrument_type)
    market_data = FakeMarketData([make_snapshot(la=base)])
    result = await is_within_price_bands(
        instruments,
        market_data,
        MD_SYMBOL,
        Decimal(price),
        price_bands=anexo_bands,
        cache=make_cache(),
    )
    assert result is expected
    assert instruments.calls == [(MD_SYMBOL, "ROFX")]
    assert market_data.calls == [(MD_SYMBOL, None)]


async def test_price_bands_use_base_without_dividing(anexo_bands: PriceBandsConfig) -> None:
    """AC-5: el precio base de un `BONO` se usa tal cual, sin dividir por 100."""
    result = await is_within_price_bands(
        instrument_source_for(InstrumentType.BONO),
        FakeMarketData([make_snapshot(la=7500.0)]),
        MD_SYMBOL,
        Decimal(7725),
        price_bands=anexo_bands,
        cache=make_cache(),
    )
    assert result is True


async def test_price_bands_pass_market_ids(anexo_bands: PriceBandsConfig) -> None:
    """Los `market_id` de Matriz y de market data se pasan a cada fuente."""
    instruments = instrument_source_for(InstrumentType.ACCION)
    market_data = FakeMarketData([make_snapshot(la=1000.0, market_id="BYMA")])
    result = await is_within_price_bands(
        instruments,
        market_data,
        MD_SYMBOL,
        Decimal(1000),
        market_id="ROFX",
        market_data_market_id="BYMA",
        price_bands=anexo_bands,
        cache=make_cache(),
    )
    assert result is True
    assert instruments.calls == [(MD_SYMBOL, "ROFX")]
    assert market_data.calls == [(MD_SYMBOL, "BYMA")]


@pytest.mark.parametrize("price", ["0", "-1", "-0", "NaN", "sNaN", "Infinity", "-Infinity"])
async def test_invalid_price_is_false_without_queries(
    anexo_bands: PriceBandsConfig, price: str
) -> None:
    """AC-6: precio cero, negativo, NaN o infinito → `False` sin consultar fuentes."""
    instruments = instrument_source_for(InstrumentType.ACCION)
    market_data = FakeMarketData([make_snapshot(la=1000.0)])
    result = await is_within_price_bands(
        instruments,
        market_data,
        MD_SYMBOL,
        Decimal(price),
        price_bands=anexo_bands,
        cache=make_cache(),
    )
    assert result is False
    assert instruments.calls == []
    assert market_data.calls == []


@pytest.mark.parametrize("instrument_type", NO_BAND_TYPES)
async def test_no_band_type_is_true_without_market_data(
    anexo_bands: PriceBandsConfig, instrument_type: InstrumentType
) -> None:
    """AC-8 (Resolved Decision): tipo `sin_banda` → `True` sin consultar market data."""
    market_data = FakeMarketData(MarketDataAPIError(500, "boom"))
    result = await is_within_price_bands(
        instrument_source_for(instrument_type),
        market_data,
        MD_SYMBOL,
        Decimal(999999),
        price_bands=anexo_bands,
        cache=make_cache(),
    )
    assert result is True
    assert market_data.calls == []


@pytest.mark.parametrize(
    "error",
    [PrimaryAPIError("ERROR", "not found"), httpx.ConnectError("boom")],
    ids=["primary-api-error", "network-error"],
)
async def test_price_bands_propagate_instrument_errors(
    anexo_bands: PriceBandsConfig, error: Exception
) -> None:
    """AC-7: los errores de `get_instrument_type` se propagan sin consultar market data."""
    market_data = FakeMarketData([make_snapshot(la=1000.0)])
    with pytest.raises(type(error)) as exc_info:
        await is_within_price_bands(
            FakeSource(error),
            market_data,
            MD_SYMBOL,
            Decimal(1000),
            price_bands=anexo_bands,
            cache=make_cache(),
        )
    assert exc_info.value is error
    assert market_data.calls == []


async def test_price_bands_propagate_unclassified(anexo_bands: PriceBandsConfig) -> None:
    """AC-7: un CFI sin clasificar se propaga como `UnclassifiedInstrumentError`."""
    with pytest.raises(UnclassifiedInstrumentError):
        await is_within_price_bands(
            FakeSource(make_detail("LRXXXX", symbol=MD_SYMBOL)),
            FakeMarketData([make_snapshot(la=1000.0)]),
            MD_SYMBOL,
            Decimal(1000),
            price_bands=anexo_bands,
            cache=make_cache(),
        )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (MarketDataAPIError(500, "boom"), MarketDataUnavailableError),
        ([], MarketDataSymbolNotFoundError),
        ([make_snapshot()], BasePriceUnavailableError),
    ],
    ids=["unavailable", "symbol-not-found", "no-base-price"],
)
async def test_price_bands_propagate_base_price_errors(
    anexo_bands: PriceBandsConfig,
    result: list[MarketDataSnapshot] | Exception,
    expected: type[DomainError],
) -> None:
    """AC-7: los errores de `get_base_price` se propagan sin devolver `True` ni `False`."""
    with pytest.raises(expected):
        await is_within_price_bands(
            instrument_source_for(InstrumentType.ACCION),
            FakeMarketData(result),
            MD_SYMBOL,
            Decimal(1000),
            price_bands=anexo_bands,
            cache=make_cache(),
        )


@pytest.fixture
def clear_price_bands_caches() -> Iterator[None]:
    """Limpia los cachés de `Settings` y de la config de bandas antes y después."""
    get_settings.cache_clear()
    get_price_bands_config.cache_clear()
    yield
    get_settings.cache_clear()
    get_price_bands_config.cache_clear()


@pytest.mark.usefixtures("clear_price_bands_caches")
async def test_price_bands_default_to_process_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-1: sin `price_bands` usa `get_price_bands_config()` (archivo de `Settings`)."""
    content = DEFAULT_PRICE_BANDS_FILE.read_text(encoding="utf-8")
    path = tmp_path / "bands.toml"
    path.write_text(content.replace('renta_variable = "5.00"', 'renta_variable = "1.00"'))
    monkeypatch.setenv("PRICE_BANDS_FILE", str(path))
    result = await is_within_price_bands(
        instrument_source_for(InstrumentType.ACCION),
        FakeMarketData([make_snapshot(la=1000.0)]),
        MD_SYMBOL,
        Decimal(1020),
        cache=make_cache(),
    )
    assert result is False


# --- get_best_possible_price ---------------------------------------------------------------
# `MD_SYMBOL` es GGAL (Panel líder en `TEST_TOML`): tick 0.3 hasta 100 y 9 desde 100.


async def best_price(
    snapshots: list[MarketDataSnapshot] | Exception,
    side: Side,
    tick_config: TickSizeConfig,
    instrument_type: InstrumentType = InstrumentType.ACCION,
) -> Decimal | None:
    """`get_best_possible_price` de `MD_SYMBOL` con dobles y la config de ticks de prueba."""
    return await get_best_possible_price(
        instrument_source_for(instrument_type),
        FakeMarketData(snapshots),
        MD_SYMBOL,
        side,
        tick_sizes=tick_config,
        cache=make_cache(),
    )


@pytest.mark.parametrize(
    ("side", "expected"),
    [("BUY", Decimal("60.3")), ("SELL", Decimal("64.7"))],
)
async def test_best_price_uses_book_top_and_tick(
    tick_config: TickSizeConfig, side: Side, expected: Decimal
) -> None:
    """AC-12, AC-13: `BUY` → mejor bid + tick; `SELL` → mejor ask - tick. Libro desordenado."""
    snapshot = make_snapshot(la=10.0, bi=(50.0, 60.0, 55.0), of=(70.0, 65.0, 80.0))
    price = await best_price([snapshot], side, tick_config)
    assert price == expected
    assert type(price) is Decimal


@pytest.mark.parametrize("invalid", INVALID_PRICES)
async def test_best_price_ignores_invalid_levels(
    tick_config: TickSizeConfig, invalid: float | None
) -> None:
    """AC-14: un nivel `None`, NaN, ±inf, cero o negativo cuenta como ausente."""
    snapshot = make_snapshot(bi=(invalid, 40.0), of=(invalid, 45.0))
    assert await best_price([snapshot], "BUY", tick_config) == Decimal("40.3")
    assert await best_price([snapshot], "SELL", tick_config) == Decimal("44.7")


@pytest.mark.parametrize(
    ("side", "expected"),
    [("BUY", Decimal("50.3")), ("SELL", Decimal("49.7"))],
)
@pytest.mark.parametrize("invalid", INVALID_PRICES)
async def test_best_price_falls_back_to_base_price(
    tick_config: TickSizeConfig, invalid: float | None, side: Side, expected: Decimal
) -> None:
    """AC-15: sin niveles válidos del lado pedido usa el precio base con el mismo tick."""
    snapshot = make_snapshot(la=invalid, op=50.0, bi=(invalid,), of=(invalid,))
    assert await best_price([snapshot], side, tick_config) == expected


async def test_best_price_buy_ignores_asks_and_sell_ignores_bids(
    tick_config: TickSizeConfig,
) -> None:
    """AC-12, AC-13: cada lado mira solo su punta; la otra no evita el fallback."""
    only_asks = make_snapshot(la=50.0, of=(70.0,))
    only_bids = make_snapshot(la=50.0, bi=(30.0,))
    assert await best_price([only_asks], "BUY", tick_config) == Decimal("50.3")
    assert await best_price([only_bids], "SELL", tick_config) == Decimal("49.7")


@pytest.mark.parametrize(
    "snapshots",
    [[], [make_snapshot(la=1.0, symbol="MERV - XMEV - YPFD - 48hs")], [make_snapshot()]],
    ids=["symbol-not-found", "other-symbol", "no-base-price"],
)
@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_best_price_none_without_reference(
    tick_config: TickSizeConfig, snapshots: list[MarketDataSnapshot], side: Side
) -> None:
    """AC-16: sin punta y sin precio base (o sin el símbolo en market data) → `None`."""
    assert await best_price(snapshots, side, tick_config) is None


async def test_best_price_none_for_no_data_row(tick_config: TickSizeConfig) -> None:
    """AC-16: la fila «sin datos» de `get_latest` no tiene libro ni precio base → `None`."""
    assert await best_price([make_no_data_row()], "BUY", tick_config) is None


@pytest.mark.parametrize("ask", [0.3, 0.2])
async def test_best_price_sell_not_positive_is_none(
    tick_config: TickSizeConfig, ask: float
) -> None:
    """AC-19: si `SELL` queda en cero o negativo → `None`."""
    assert await best_price([make_snapshot(of=(ask,))], "SELL", tick_config) is None


@pytest.mark.parametrize(
    ("side", "expected"),
    [("BUY", Decimal(109)), ("SELL", Decimal("99.7"))],
)
async def test_best_price_tick_at_range_limit(
    tick_config: TickSizeConfig, side: Side, expected: Decimal
) -> None:
    """Resolved Decision: en un límite, `BUY` usa el tick siguiente y `SELL` el que termina ahí."""
    snapshot = make_snapshot(bi=(100.0,), of=(100.0,))
    assert await best_price([snapshot], side, tick_config) == expected


async def test_best_price_is_exact_decimal(tick_config: TickSizeConfig) -> None:
    """AC-20: `0.1` se convierte vía `str` y la suma es exacta: `0.4`, sin ruido de `float`."""
    price = await best_price([make_snapshot(bi=(0.1,))], "BUY", tick_config)
    assert price == Decimal("0.4")
    assert str(price) == "0.4"


async def test_best_price_single_market_data_call_with_market_ids(
    tick_config: TickSizeConfig,
) -> None:
    """Una sola llamada a `get_latest` con el `market_id` de market data; Matriz con el suyo."""
    instruments = instrument_source_for(InstrumentType.ACCION)
    market_data = FakeMarketData(
        [make_snapshot(bi=(1.0,), market_id="OTRO"), make_snapshot(bi=(50.0,), market_id="BYMA")]
    )
    price = await get_best_possible_price(
        instruments,
        market_data,
        MD_SYMBOL,
        "BUY",
        market_id="ROFX",
        market_data_market_id="BYMA",
        tick_sizes=tick_config,
        cache=make_cache(),
    )
    assert price == Decimal("50.3")
    assert instruments.calls == [(MD_SYMBOL, "ROFX")]
    assert market_data.calls == [(MD_SYMBOL, "BYMA")]


@pytest.mark.parametrize(
    "error",
    [
        MarketDataAPIError(503, "down"),
        MarketDataDecodeError(".BI", "list", "str", "MarketDataEntries"),
        httpx.ConnectError("boom"),
    ],
    ids=["api-error", "decode-error", "network-error"],
)
async def test_best_price_propagates_unavailable(
    tick_config: TickSizeConfig, error: Exception
) -> None:
    """AC-17: un error de red o de `market-data-client` se propaga como error tipado."""
    with pytest.raises(MarketDataUnavailableError) as exc_info:
        await best_price(error, "BUY", tick_config)
    assert exc_info.value.__cause__ is error


@pytest.mark.parametrize("instrument_type", NO_BAND_TYPES)
async def test_best_price_type_without_tick_table_raises(
    tick_config: TickSizeConfig, instrument_type: InstrumentType
) -> None:
    """AC-18: tipo sin tabla de ticks → `TickSizeNotDefinedError` sin consultar market data."""
    market_data = FakeMarketData([make_snapshot(bi=(50.0,))])
    with pytest.raises(TickSizeNotDefinedError):
        await get_best_possible_price(
            instrument_source_for(instrument_type),
            market_data,
            MD_SYMBOL,
            "BUY",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert market_data.calls == []


async def test_best_price_propagates_unclassified(tick_config: TickSizeConfig) -> None:
    """AC-18: un CFI sin clasificar se propaga sin consultar market data."""
    market_data = FakeMarketData([make_snapshot(bi=(50.0,))])
    with pytest.raises(UnclassifiedInstrumentError):
        await get_best_possible_price(
            FakeSource(make_detail("LRXXXX", symbol=MD_SYMBOL)),
            market_data,
            MD_SYMBOL,
            "SELL",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert market_data.calls == []


@pytest.mark.parametrize(
    "error",
    [PrimaryAPIError("ERROR", "not found"), httpx.ConnectError("boom")],
    ids=["primary-api-error", "network-error"],
)
async def test_best_price_propagates_instrument_errors(
    tick_config: TickSizeConfig, error: Exception
) -> None:
    """AC-18: los errores de `get_instrument_type` se propagan intactos."""
    with pytest.raises(type(error)) as exc_info:
        await get_best_possible_price(
            FakeSource(error),
            FakeMarketData([make_snapshot(bi=(50.0,))]),
            MD_SYMBOL,
            "SELL",
            tick_sizes=tick_config,
            cache=make_cache(),
        )
    assert exc_info.value is error


@pytest.mark.usefixtures("clear_tick_caches")
async def test_best_price_defaults_to_process_tick_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin `tick_sizes` usa `get_tick_size_config()` (archivo de `Settings`)."""
    monkeypatch.setenv("TICK_SIZES_FILE", str(write_toml(tmp_path)))
    price = await get_best_possible_price(
        instrument_source_for(InstrumentType.ACCION),
        FakeMarketData([make_snapshot(bi=(50.0,))]),
        MD_SYMBOL,
        "BUY",
        cache=make_cache(),
    )
    assert price == Decimal("50.3")
