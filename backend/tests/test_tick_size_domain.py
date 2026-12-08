"""Validación de la config de ticks, elección de tabla y búsqueda por precio y `side`.

Cubre AC-10, AC-11, AC-12, AC-15, AC-16, AC-17, AC-18 y AC-20. En `lookup_tick`, `side`
es la DIRECCIÓN del desplazamiento respecto del precio base (`BUY` sube, `SELL` baja),
no la punta del libro: solo cambia el resultado cuando el precio es exactamente un límite.
"""

import copy
from collections.abc import Callable
from decimal import Decimal
from typing import get_args

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.tick_size import (
    NO_TABLE,
    Side,
    TickRange,
    TickSizeConfig,
    TickSizeConfigError,
    TickTable,
    extract_ticker,
    lookup_tick,
    parse_tick_size_config,
    resolve_table,
    to_config_decimal,
)
from app.domain.utils_instrument import InstrumentType

SIDES: tuple[Side, ...] = get_args(Side)

PANEL_LIDER: list[tuple[str | None, str]] = [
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
]

PANEL_GENERAL: list[tuple[str | None, str]] = [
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
]

RENTA_FIJA: list[tuple[str | None, str]] = [
    ("50", "0.001"),
    ("100", "0.01"),
    ("500", "0.05"),
    ("1000", "0.10"),
    ("5000", "0.50"),
    ("10000", "1.00"),
    ("50000", "5.00"),
    (None, "10.00"),
]

LETRAS: list[tuple[str | None, str]] = [(None, "0.001")]

TABLES: dict[str, list[tuple[str | None, str]]] = {
    "renta_fija": RENTA_FIJA,
    "letras": LETRAS,
    "panel_lider": PANEL_LIDER,
    "panel_general": PANEL_GENERAL,
}


def _ranges_raw(rows: list[tuple[str | None, str]]) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for upper, tick in rows:
        entry: dict[str, object] = {"tick": tick}
        if upper is not None:
            entry["hasta"] = upper
        result.append(entry)
    return result


def _raw_config() -> dict[str, object]:
    """Dict con la forma que devuelve `tomllib` para el TOML del plan."""
    return {
        "version": "BYMA-CIR3569-2025-09-08",
        "asignacion": {
            "BONO": "renta_fija",
            "OBLIGACION_NEGOCIABLE": "renta_fija",
            "LETRA": "letras",
            "CEDEAR": "panel_lider",
            "ACCION": "panel_general",
            "FUTURO": NO_TABLE,
            "OPCION_SOBRE_ACCION": NO_TABLE,
            "OPCION_SOBRE_FUTURO": NO_TABLE,
        },
        "panel_lider": {"tabla": "panel_lider", "simbolos": ["GGAL", "YPFD", "PAMP"]},
        "tablas": {name: _ranges_raw(rows) for name, rows in TABLES.items()},
    }


@pytest.fixture
def config() -> TickSizeConfig:
    return parse_tick_size_config(_raw_config())


def _boundaries(rows: list[tuple[str | None, str]]) -> list[tuple[Decimal, Decimal, Decimal]]:
    """(límite, tick del rango que termina ahí, tick del rango siguiente)."""
    return [
        (Decimal(upper), Decimal(tick), Decimal(rows[i + 1][1]))
        for i, (upper, tick) in enumerate(rows)
        if upper is not None
    ]


ALL_BOUNDARIES: list[tuple[str, Decimal, Decimal, Decimal]] = [
    (name, upper, tick, next_tick)
    for name, rows in TABLES.items()
    for upper, tick, next_tick in _boundaries(rows)
]


# --- Parseo de la config (AC-15, AC-17, AC-20) -----------------------------------------


def test_parse_valid_config_builds_immutable_tables(config: TickSizeConfig) -> None:
    assert config.version == "BYMA-CIR3569-2025-09-08"
    assert set(config.tables) == set(TABLES)
    assert config.panel_lider_table == "panel_lider"
    assert config.panel_lider_symbols == frozenset({"GGAL", "YPFD", "PAMP"})
    with pytest.raises(TypeError):
        config.tables["otra"] = config.tables["letras"]  # type: ignore[index]


def test_every_instrument_type_is_decided(config: TickSizeConfig) -> None:
    """AC-20: cada miembro de `InstrumentType` tiene tabla o figura como sin tabla."""
    assert set(config.assignment) == set(InstrumentType)
    assert config.assignment[InstrumentType.FUTURO] is None
    assert config.assignment[InstrumentType.BONO] == "renta_fija"


def test_parsed_values_are_exact_decimals(config: TickSizeConfig) -> None:
    """AC-17: límites y ticks son `Decimal` exactos; `"0.10"` se conserva."""
    for table in config.tables.values():
        for tick_range in table.ranges:
            assert type(tick_range.tick) is Decimal
            assert tick_range.upper is None or type(tick_range.upper) is Decimal
    assert config.tables["panel_lider"].ranges[3] == TickRange(Decimal(100), Decimal("0.10"))
    assert str(config.tables["panel_lider"].ranges[3].tick) == "0.10"


def test_parse_accepts_decimal_from_parse_float() -> None:
    """AC-17: un número sin comillas llega como `Decimal` (`parse_float=Decimal`)."""
    raw = _raw_config()
    raw["tablas"] = {**_tables(raw), "letras": [{"tick": Decimal("0.1")}]}
    config = parse_tick_size_config(raw)
    assert config.tables["letras"].ranges == (TickRange(None, Decimal("0.1")),)


def test_open_and_single_range_tables(config: TickSizeConfig) -> None:
    """AC-15: el último rango es abierto y Letras tiene un único rango."""
    assert config.tables["letras"].ranges == (TickRange(None, Decimal("0.001")),)
    for table in config.tables.values():
        assert table.ranges[-1].upper is None


# --- to_config_decimal (AC-16, AC-17) ---------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("0.10", Decimal("0.10")),
        (" 2.50 ", Decimal("2.50")),
        (5, Decimal(5)),
        (Decimal("0.001"), Decimal("0.001")),
    ],
)
def test_to_config_decimal_accepts(value: object, expected: Decimal) -> None:
    result = to_config_decimal(value, "loc")
    assert result == expected
    assert type(result) is Decimal


@pytest.mark.parametrize(
    "value",
    [0.1, True, False, "abc", "", "NaN", "inf", "-Infinity", Decimal("NaN"), None, [1]],
)
def test_to_config_decimal_rejects(value: object) -> None:
    with pytest.raises(TickSizeConfigError) as exc_info:
        to_config_decimal(value, "tablas.x[0]")
    assert exc_info.value.location == "tablas.x[0]"
    assert str(exc_info.value).startswith("tablas.x[0]: ")


# --- Validación de la config (AC-16, AC-20) ---------------------------------------------


def _tables(raw: dict[str, object]) -> dict[str, object]:
    tables = raw["tablas"]
    assert isinstance(tables, dict)
    return tables


def _section(raw: dict[str, object], key: str) -> dict[str, object]:
    section = raw[key]
    assert isinstance(section, dict)
    return section


def _set_range(name: str, index: int, value: object) -> Callable[[dict[str, object]], None]:
    def mutate(raw: dict[str, object]) -> None:
        ranges = _tables(raw)[name]
        assert isinstance(ranges, list)
        ranges[index] = value

    return mutate


def _set_table(name: str, value: object) -> Callable[[dict[str, object]], None]:
    def mutate(raw: dict[str, object]) -> None:
        _tables(raw)[name] = value

    return mutate


def _set_key(path: tuple[str, ...], value: object) -> Callable[[dict[str, object]], None]:
    def mutate(raw: dict[str, object]) -> None:
        target = raw
        for key in path[:-1]:
            target = _section(target, key)
        target[path[-1]] = value

    return mutate


def _del_key(path: tuple[str, ...]) -> Callable[[dict[str, object]], None]:
    def mutate(raw: dict[str, object]) -> None:
        target = raw
        for key in path[:-1]:
            target = _section(target, key)
        del target[path[-1]]

    return mutate


INVALID_CONFIGS: list[tuple[str, Callable[[dict[str, object]], None], str]] = [
    ("version faltante", _del_key(("version",)), "version"),
    ("version vacía", _set_key(("version",), "  "), "version"),
    ("version no string", _set_key(("version",), 3), "version"),
    ("sin tablas", _del_key(("tablas",)), "tablas"),
    ("tablas vacías", _set_key(("tablas",), {}), "tablas"),
    ("tablas no es tabla", _set_key(("tablas",), ["x"]), "tablas"),
    ("tabla vacía", _set_table("letras", []), "tablas.letras"),
    ("tabla no es lista", _set_table("letras", "0.001"), "tablas.letras"),
    ("rango no es tabla", _set_range("letras", 0, "0.001"), "tablas.letras[0]"),
    (
        "tick cero",
        _set_range("renta_fija", 2, {"hasta": "500", "tick": "0"}),
        "tablas.renta_fija[2]",
    ),
    (
        "tick negativo",
        _set_range("renta_fija", 2, {"hasta": "500", "tick": "-1"}),
        "tablas.renta_fija[2]",
    ),
    ("tick faltante", _set_range("renta_fija", 1, {"hasta": "100"}), "tablas.renta_fija[1]"),
    (
        "clave desconocida",
        _set_range("renta_fija", 1, {"hasta": "100", "tick": "0.01", "desde": "50"}),
        "tablas.renta_fija[1]",
    ),
    (
        "hasta no decimal",
        _set_range("renta_fija", 1, {"hasta": "abc", "tick": "0.01"}),
        "tablas.renta_fija[1]",
    ),
    (
        "hasta booleano",
        _set_range("renta_fija", 1, {"hasta": True, "tick": "0.01"}),
        "tablas.renta_fija[1]",
    ),
    (
        "hasta float",
        _set_range("renta_fija", 1, {"hasta": 100.0, "tick": "0.01"}),
        "tablas.renta_fija[1]",
    ),
    (
        "hasta cero",
        _set_range("renta_fija", 0, {"hasta": "0", "tick": "0.001"}),
        "tablas.renta_fija[0]",
    ),
    (
        "hasta repetido (superpuesto)",
        _set_range("renta_fija", 1, {"hasta": "50", "tick": "0.01"}),
        "tablas.renta_fija[1]",
    ),
    (
        "hasta decreciente (superpuesto)",
        _set_range("renta_fija", 2, {"hasta": "80", "tick": "0.05"}),
        "tablas.renta_fija[2]",
    ),
    (
        "rango abierto en el medio",
        _set_range("renta_fija", 3, {"tick": "0.10"}),
        "tablas.renta_fija[3]",
    ),
    (
        "último rango cerrado (hueco arriba)",
        _set_range("renta_fija", 7, {"hasta": "100000", "tick": "10.00"}),
        "tablas.renta_fija[7]",
    ),
    ("sin asignacion", _del_key(("asignacion",)), "asignacion"),
    ("asignacion sin un tipo", _del_key(("asignacion", "FUTURO")), "asignacion.FUTURO"),
    (
        "asignacion con tipo desconocido",
        _set_key(("asignacion", "BITCOIN"), NO_TABLE),
        "asignacion.BITCOIN",
    ),
    (
        "asignacion a tabla inexistente",
        _set_key(("asignacion", "BONO"), "renta_fija_bis"),
        "asignacion.BONO",
    ),
    ("asignacion no string", _set_key(("asignacion", "BONO"), 1), "asignacion.BONO"),
    ("sin panel_lider", _del_key(("panel_lider",)), "panel_lider"),
    ("panel_lider clave desconocida", _set_key(("panel_lider", "extra"), 1), "panel_lider"),
    ("panel_lider tabla inexistente", _set_key(("panel_lider", "tabla"), "x"), "panel_lider.tabla"),
    ("panel_lider sin simbolos", _del_key(("panel_lider", "simbolos")), "panel_lider.simbolos"),
    (
        "panel_lider simbolos no lista",
        _set_key(("panel_lider", "simbolos"), "GGAL"),
        "panel_lider.simbolos",
    ),
    (
        "panel_lider simbolo vacío",
        _set_key(("panel_lider", "simbolos"), ["GGAL", "  "]),
        "panel_lider.simbolos[1]",
    ),
    (
        "panel_lider simbolo con espacios",
        _set_key(("panel_lider", "simbolos"), [" GGAL"]),
        "panel_lider.simbolos[0]",
    ),
    (
        "panel_lider simbolo duplicado",
        _set_key(("panel_lider", "simbolos"), ["GGAL", "YPFD", "GGAL"]),
        "panel_lider.simbolos[2]",
    ),
    (
        "panel_lider simbolo no string",
        _set_key(("panel_lider", "simbolos"), [1]),
        "panel_lider.simbolos[0]",
    ),
    ("clave de primer nivel desconocida", _set_key(("asignasion",), {}), "asignasion"),
]


@pytest.mark.parametrize(
    ("mutate", "location"),
    [(mutate, location) for _, mutate, location in INVALID_CONFIGS],
    ids=[case for case, _, _ in INVALID_CONFIGS],
)
def test_parse_rejects_invalid_config(
    mutate: Callable[[dict[str, object]], None], location: str
) -> None:
    """AC-16 y AC-20: el error nombra la tabla, el rango o la clave inválida."""
    raw = copy.deepcopy(_raw_config())
    mutate(raw)
    with pytest.raises(TickSizeConfigError) as exc_info:
        parse_tick_size_config(raw)
    assert exc_info.value.location == location
    assert str(exc_info.value).startswith(f"{location}: ")
    assert exc_info.value.reason


def test_missing_instrument_type_names_it() -> None:
    """AC-20: un tipo nuevo sin decidir no pasa en silencio."""
    raw = _raw_config()
    del _section(raw, "asignacion")["OPCION_SOBRE_FUTURO"]
    with pytest.raises(TickSizeConfigError, match=r"asignacion\.OPCION_SOBRE_FUTURO: falta"):
        parse_tick_size_config(raw)


# --- lookup_tick (AC-10, AC-11, AC-12, AC-15) -------------------------------------------


@pytest.mark.parametrize(("name", "upper", "tick", "next_tick"), ALL_BOUNDARIES)
def test_one_tick_below_boundary_is_same_for_both_sides(
    config: TickSizeConfig, name: str, upper: Decimal, tick: Decimal, next_tick: Decimal
) -> None:
    """AC-10: `L - t` cae dentro del rango que termina en `L`."""
    del next_tick
    table = config.tables[name]
    for side in SIDES:
        assert lookup_tick(table, upper - tick, side) == tick


@pytest.mark.parametrize(("name", "upper", "tick", "next_tick"), ALL_BOUNDARIES)
def test_on_boundary_sell_uses_lower_range(
    config: TickSizeConfig, name: str, upper: Decimal, tick: Decimal, next_tick: Decimal
) -> None:
    """AC-11: precio == `L` y `SELL` (bajar) → tick del rango que termina en `L`."""
    del next_tick
    assert lookup_tick(config.tables[name], upper, "SELL") == tick


@pytest.mark.parametrize(("name", "upper", "tick", "next_tick"), ALL_BOUNDARIES)
def test_on_boundary_buy_uses_next_range(
    config: TickSizeConfig, name: str, upper: Decimal, tick: Decimal, next_tick: Decimal
) -> None:
    """AC-12: precio == `L` y `BUY` (subir) → tick del rango siguiente."""
    del tick
    assert lookup_tick(config.tables[name], upper, "BUY") == next_tick


@pytest.mark.parametrize(("name", "upper", "tick", "next_tick"), ALL_BOUNDARIES)
def test_one_tick_above_boundary_is_next_range_for_both_sides(
    config: TickSizeConfig, name: str, upper: Decimal, tick: Decimal, next_tick: Decimal
) -> None:
    """AC-12: `L + t_siguiente` ya está en el rango siguiente para ambos lados."""
    del tick
    table = config.tables[name]
    for side in SIDES:
        assert lookup_tick(table, upper + next_tick, side) == next_tick


def test_panel_lider_100_example(config: TickSizeConfig) -> None:
    """Ejemplo del plan: Panel líder en 100 → `0.10` bajando, `0.25` subiendo."""
    table = config.tables["panel_lider"]
    assert lookup_tick(table, Decimal(100), "SELL") == Decimal("0.10")
    assert lookup_tick(table, Decimal(100), "BUY") == Decimal("0.25")


@pytest.mark.parametrize(
    ("name", "midpoint", "expected"),
    [
        ("renta_fija", "75", "0.01"),
        ("panel_lider", "3", "0.005"),
        ("panel_lider", "30000", "20.00"),
        ("panel_general", "30000", "50.00"),
        ("panel_general", "0.5", "0.001"),
    ],
)
def test_midpoint_of_range_is_same_for_both_sides(
    config: TickSizeConfig, name: str, midpoint: str, expected: str
) -> None:
    """AC-10: dentro de un rango, `BUY` y `SELL` devuelven lo mismo."""
    for side in SIDES:
        assert lookup_tick(config.tables[name], Decimal(midpoint), side) == Decimal(expected)


@pytest.mark.parametrize("price", ["0.0001", "99.5", "1000000000"])
def test_single_range_table(config: TickSizeConfig, price: str) -> None:
    """AC-15: Letras tiene un único rango abierto que vale para cualquier precio."""
    for side in SIDES:
        assert lookup_tick(config.tables["letras"], Decimal(price), side) == Decimal("0.001")


@pytest.mark.parametrize("name", sorted(TABLES))
def test_open_last_range_above_last_limit(config: TickSizeConfig, name: str) -> None:
    """AC-15: por encima del último límite rige el tick del rango abierto."""
    table = config.tables[name]
    last = table.ranges[-1]
    for side in SIDES:
        assert lookup_tick(table, Decimal(10) ** 12, side) == last.tick


def test_lookup_without_open_range_is_unreachable() -> None:
    """La validación impide esta tabla; si se construye a mano, falla en voz alta."""
    table = TickTable(name="rota", ranges=(TickRange(Decimal(1), Decimal("0.01")),))
    with pytest.raises(AssertionError, match="rota"):
        lookup_tick(table, Decimal(2), "BUY")


@given(
    price=st.decimals(
        min_value=Decimal("0.001"),
        max_value=Decimal(100000),
        places=3,
        allow_nan=False,
        allow_infinity=False,
    )
)
def test_sides_differ_only_on_boundaries(price: Decimal) -> None:
    """AC-10 a AC-12: fuera de un límite exacto, `BUY` y `SELL` coinciden."""
    table = parse_tick_size_config(_raw_config()).tables["panel_lider"]
    limits = {r.upper for r in table.ranges if r.upper is not None}
    buy = lookup_tick(table, price, "BUY")
    sell = lookup_tick(table, price, "SELL")
    if price in limits:
        assert buy > sell
    else:
        assert buy == sell


# --- extract_ticker y resolve_table (AC-18, Panel líder) --------------------------------


@pytest.mark.parametrize(
    ("symbol", "ticker"),
    [
        ("MERV - XMEV - GGAL - 48hs", "GGAL"),
        ("MERV - XMEV - GGAL - CI", "GGAL"),
        ("GGAL - 48hs", "GGAL"),
        ("GGAL", "GGAL"),
        ("MERV - XMEV", "MERV"),
        ("DLR/DIC26", "DLR/DIC26"),
    ],
)
def test_extract_ticker(symbol: str, ticker: str) -> None:
    assert extract_ticker(symbol) == ticker


@pytest.mark.parametrize(
    ("symbol", "table"),
    [
        ("MERV - XMEV - GGAL - 48hs", "panel_lider"),
        ("GGAL - 48hs", "panel_lider"),
        ("YPFD", "panel_lider"),
        ("MERV - XMEV - HAVA - 48hs", "panel_general"),
        ("ggal", "panel_general"),
    ],
)
def test_resolve_table_for_accion(config: TickSizeConfig, symbol: str, table: str) -> None:
    """Acciones del Panel líder usan su tabla; el resto, Panel general (sensible a mayúsculas)."""
    resolved = resolve_table(config, InstrumentType.ACCION, symbol)
    assert resolved is not None
    assert resolved.name == table


@pytest.mark.parametrize(
    ("instrument_type", "table"),
    [
        (InstrumentType.BONO, "renta_fija"),
        (InstrumentType.OBLIGACION_NEGOCIABLE, "renta_fija"),
        (InstrumentType.LETRA, "letras"),
        (InstrumentType.CEDEAR, "panel_lider"),
    ],
)
def test_resolve_table_by_type(
    config: TickSizeConfig, instrument_type: InstrumentType, table: str
) -> None:
    """La lista de Panel líder solo aplica a `ACCION`; los demás tipos usan su asignación."""
    resolved = resolve_table(config, instrument_type, "MERV - XMEV - GGAL - 48hs")
    assert resolved is not None
    assert resolved.name == table


@pytest.mark.parametrize(
    "instrument_type",
    [
        InstrumentType.FUTURO,
        InstrumentType.OPCION_SOBRE_ACCION,
        InstrumentType.OPCION_SOBRE_FUTURO,
    ],
)
def test_resolve_table_without_table_returns_none(
    config: TickSizeConfig, instrument_type: InstrumentType
) -> None:
    """AC-18: los tipos asignados a "sin_tabla" no tienen tabla (el servicio lanza el error)."""
    assert resolve_table(config, instrument_type, "DLR/DIC26") is None
