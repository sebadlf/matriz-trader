"""El TOML de ticks versionado (`backend/config/tick_sizes.toml`) contra el Anexo BYMA N° 3569.

Si alguien edita el archivo y un tick deja de coincidir con el Anexo, un `InstrumentType`
queda sin decidir o el archivo deja de cargar, el gate del backend falla (AC-13, AC-20).
También cubre la carga desde disco: archivo faltante o inválido (AC-16), decimales exactos
(AC-17) y valor nuevo tras «reiniciar», es decir, limpiar las cachés (AC-14).
"""

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from app.core.config import DEFAULT_TICK_SIZES_FILE, get_settings
from app.domain.tick_size import Side, TickSizeConfig, lookup_tick, resolve_table
from app.domain.utils_instrument import InstrumentType, should_divide_price_by_100
from app.services.utils_instrument import (
    TickSizeConfigLoadError,
    get_tick_size_config,
    load_tick_size_config,
)

# Transcripción independiente del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025):
# (límite superior incluido, tick); `None` = «mayor al límite anterior».
EXPECTED_TABLES: Final[dict[str, list[tuple[str | None, str]]]] = {
    # Renta Fija (excepto NOBAC, LEBAC y Letras del Tesoro), precio cada 100 nominales.
    "renta_fija": [
        ("50", "0.001"),
        ("100", "0.01"),
        ("500", "0.05"),
        ("1000", "0.10"),
        ("5000", "0.50"),
        ("10000", "1.00"),
        ("50000", "5.00"),
        (None, "10.00"),
    ],
    # NOBAC, LEBAC y Letras del Tesoro.
    "letras": [(None, "0.001")],
    # Renta Variable - Panel líder y CEDEARs.
    "panel_lider": [
        ("1", "0.001"),
        ("5", "0.005"),
        ("50", "0.01"),
        ("100", "0.10"),
        ("500", "0.25"),
        ("1000", "0.50"),
        ("2500", "1.00"),
        ("5000", "2.50"),
        ("10000", "5.00"),
        ("25000", "10.00"),
        ("50000", "20.00"),
        (None, "25.00"),
    ],
    # Renta Variable - Panel general.
    "panel_general": [
        ("1", "0.001"),
        ("5", "0.005"),
        ("10", "0.01"),
        ("25", "0.05"),
        ("50", "0.10"),
        ("100", "0.20"),
        ("400", "0.50"),
        ("800", "1.00"),
        ("1000", "2.50"),
        ("5000", "5.00"),
        ("10000", "10.00"),
        ("25000", "25.00"),
        (None, "50.00"),
    ],
}

EXPECTED_ASSIGNMENT: Final[dict[InstrumentType, str | None]] = {
    InstrumentType.BONO: "renta_fija",
    InstrumentType.OBLIGACION_NEGOCIABLE: "renta_fija",
    InstrumentType.LETRA: "letras",
    InstrumentType.CEDEAR: "panel_lider",
    InstrumentType.ACCION: "panel_general",
    InstrumentType.FUTURO: None,
    InstrumentType.OPCION_SOBRE_ACCION: None,
    InstrumentType.OPCION_SOBRE_FUTURO: None,
}

MINIMAL_TOML: Final = """\
version = "test"

[asignacion]
BONO = "unica"
OBLIGACION_NEGOCIABLE = "unica"
LETRA = "unica"
CEDEAR = "unica"
ACCION = "unica"
FUTURO = "sin_tabla"
OPCION_SOBRE_ACCION = "sin_tabla"
OPCION_SOBRE_FUTURO = "sin_tabla"

[panel_lider]
tabla = "unica"
simbolos = ["GGAL"]

[[tablas.unica]]
hasta = "10"
tick = "0.01"
[[tablas.unica]]
tick = {last_tick}
"""


@pytest.fixture(autouse=True)
def clear_caches() -> Iterator[None]:
    """`get_settings` y `get_tick_size_config` se cachean por proceso: cada test arranca limpio."""
    get_settings.cache_clear()
    get_tick_size_config.cache_clear()
    yield
    get_settings.cache_clear()
    get_tick_size_config.cache_clear()


@pytest.fixture(scope="module")
def versioned() -> TickSizeConfig:
    return load_tick_size_config(DEFAULT_TICK_SIZES_FILE)


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


# --- Archivo versionado (AC-13, AC-17, AC-20) ---


def test_versioned_file_loads(versioned: TickSizeConfig) -> None:
    assert versioned.version == "BYMA-CIR3569-2025-09-08"


def test_settings_default_loads_versioned_file() -> None:
    assert get_settings().tick_sizes_file == DEFAULT_TICK_SIZES_FILE
    assert get_tick_size_config().version == "BYMA-CIR3569-2025-09-08"


def test_every_instrument_type_is_decided(versioned: TickSizeConfig) -> None:
    assert set(versioned.assignment) == set(InstrumentType)
    assert dict(versioned.assignment) == EXPECTED_ASSIGNMENT


def test_tables_are_exactly_the_annex_tables(versioned: TickSizeConfig) -> None:
    assert set(versioned.tables) == set(EXPECTED_TABLES)


@pytest.mark.parametrize("name", sorted(EXPECTED_TABLES))
def test_table_matches_annex(versioned: TickSizeConfig, name: str) -> None:
    actual = [(r.upper, r.tick) for r in versioned.tables[name].ranges]
    expected = [
        (None if upper is None else Decimal(upper), Decimal(tick))
        for upper, tick in EXPECTED_TABLES[name]
    ]
    assert actual == expected


def test_versioned_values_are_decimal(versioned: TickSizeConfig) -> None:
    for table in versioned.tables.values():
        for tick_range in table.ranges:
            assert type(tick_range.tick) is Decimal
            assert tick_range.upper is None or type(tick_range.upper) is Decimal


def test_panel_lider_uses_panel_lider_table(versioned: TickSizeConfig) -> None:
    assert versioned.panel_lider_table == "panel_lider"
    assert versioned.panel_lider_symbols


@pytest.mark.parametrize(
    "example",
    [
        (InstrumentType.BONO, "AL30 - 48hs", "75", "0.01"),
        (InstrumentType.LETRA, "S31E6 - 48hs", "99.5", "0.001"),
        (InstrumentType.CEDEAR, "AAPL - 48hs", "3", "0.005"),
        (InstrumentType.ACCION, "MERV - XMEV - GGAL - 48hs", "30000", "20.00"),
        (InstrumentType.ACCION, "MERV - XMEV - HAVA - 48hs", "30000", "50.00"),
    ],
)
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_annex_examples(
    versioned: TickSizeConfig,
    example: tuple[InstrumentType, str, str, str],
    side: Side,
) -> None:
    instrument_type, symbol, price, expected = example
    table = resolve_table(versioned, instrument_type, symbol)
    assert table is not None
    assert lookup_tick(table, Decimal(price), side) == Decimal(expected)


def test_fixed_income_price_is_not_divided_by_100(versioned: TickSizeConfig) -> None:
    """Regresión: BONO se divide por 100 para nominales, pero el tick usa el precio tal cual."""
    assert should_divide_price_by_100(InstrumentType.BONO) is True
    table = resolve_table(versioned, InstrumentType.BONO, "AL30 - 48hs")
    assert table is not None
    assert lookup_tick(table, Decimal(75), "BUY") == Decimal("0.01")


# --- Carga desde disco (AC-16, AC-17) ---


def test_missing_file_names_the_path(tmp_path: Path) -> None:
    path = tmp_path / "no_existe.toml"
    with pytest.raises(TickSizeConfigLoadError, match=re.escape("no_existe.toml")):
        load_tick_size_config(path)


def test_invalid_toml_syntax_names_the_path(tmp_path: Path) -> None:
    path = _write(tmp_path / "roto.toml", "version = \n[[tablas.x]")
    with pytest.raises(TickSizeConfigLoadError, match=re.escape("roto.toml")):
        load_tick_size_config(path)


@pytest.mark.parametrize(
    ("last_tick", "location"),
    [
        ('"0"', "tablas.unica[1]"),
        ('"-1"', "tablas.unica[1]"),
        ('"abc"', "tablas.unica[1]"),
        ("true", "tablas.unica[1]"),
    ],
)
def test_invalid_range_names_path_and_range(tmp_path: Path, last_tick: str, location: str) -> None:
    path = _write(tmp_path / "ticks.toml", MINIMAL_TOML.format(last_tick=last_tick))
    with pytest.raises(TickSizeConfigLoadError) as exc_info:
        load_tick_size_config(path)
    message = str(exc_info.value)
    assert str(path) in message
    assert location in message


def test_unquoted_float_is_read_as_exact_decimal(tmp_path: Path) -> None:
    path = _write(tmp_path / "ticks.toml", MINIMAL_TOML.format(last_tick="0.1"))
    config = load_tick_size_config(path)
    tick = config.tables["unica"].ranges[-1].tick
    assert type(tick) is Decimal
    assert tick == Decimal("0.1")
    assert str(tick) == "0.1"


def test_quoted_value_keeps_its_scale(tmp_path: Path) -> None:
    path = _write(tmp_path / "ticks.toml", MINIMAL_TOML.format(last_tick='"0.10"'))
    tick = load_tick_size_config(path).tables["unica"].ranges[-1].tick
    assert str(tick) == "0.10"


# --- Cambio de valor + «reinicio» (AC-14) ---


def test_changed_value_is_used_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "ticks.toml", MINIMAL_TOML.format(last_tick='"0.05"'))
    monkeypatch.setenv("TICK_SIZES_FILE", str(path))

    first = get_tick_size_config()
    assert first.tables["unica"].ranges[-1].tick == Decimal("0.05")

    _write(path, MINIMAL_TOML.format(last_tick='"0.25"'))
    assert get_tick_size_config() is first  # sin reinicio sigue la config cacheada

    get_settings.cache_clear()
    get_tick_size_config.cache_clear()
    assert get_tick_size_config().tables["unica"].ranges[-1].tick == Decimal("0.25")
