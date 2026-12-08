"""Tablas de tick size (Anexo BYMA N° 3569): validación de la config y búsqueda pura.

Sin I/O: el servicio lee el TOML (`tomllib`, `parse_float=Decimal`) y entrega acá el dict
ya parseado. Cada rango declara solo su límite superior incluido (`hasta`); el inferior es
el `hasta` del rango anterior, excluido (0 para el primero), y solo el último es abierto.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from types import MappingProxyType
from typing import Final, Literal, assert_never

from app.domain.utils_instrument import InstrumentType

Side = Literal["BUY", "SELL"]
"""Mismos valores que `matriz_client.types.Side`.

Se redeclara porque el dominio no importa `matriz_client`.
"""

NO_TABLE: Final = "sin_tabla"

_TOP_LEVEL_KEYS: Final = frozenset({"version", "asignacion", "panel_lider", "tablas"})
_RANGE_KEYS: Final = frozenset({"hasta", "tick"})
_PANEL_LIDER_KEYS: Final = frozenset({"tabla", "simbolos"})
_MERV_PREFIX: Final = "MERV"
_MERV_TICKER_INDEX: Final = 2


class TickSizeConfigError(ValueError):
    """Configuración de ticks inválida. `location` nombra la tabla o el rango (AC-16)."""

    def __init__(self, location: str, reason: str) -> None:
        super().__init__(f"{location}: {reason}")
        self.location = location
        self.reason = reason


@dataclass(frozen=True, slots=True)
class TickRange:
    upper: Decimal | None  # incluido; None = abierto (último rango)
    tick: Decimal  # > 0


@dataclass(frozen=True, slots=True)
class TickTable:
    name: str
    ranges: tuple[TickRange, ...]  # ≥ 1; `upper` estrictamente creciente; solo el último es None


@dataclass(frozen=True, slots=True)
class TickSizeConfig:
    version: str
    tables: Mapping[str, TickTable]  # MappingProxyType
    assignment: Mapping[InstrumentType, str | None]  # None = "sin_tabla"; todas las claves
    panel_lider_table: str
    panel_lider_symbols: frozenset[str]


def to_config_decimal(value: object, location: str) -> Decimal:
    """`str` → `Decimal(str)`; `int` (no `bool`) → `Decimal(int)`; `Decimal` → tal cual.

    `float`, `bool`, NaN, ±inf o string no decimal → `TickSizeConfigError` (AC-16, AC-17).
    """
    result: Decimal
    if isinstance(value, bool):
        raise TickSizeConfigError(location, f"se esperaba un número decimal, no {value!r}")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation:
            raise TickSizeConfigError(location, f"{value!r} no es un número decimal") from None
    else:
        raise TickSizeConfigError(
            location, f"se esperaba un número decimal entre comillas, no {type(value).__name__}"
        )
    if not result.is_finite():
        raise TickSizeConfigError(location, f"{value!r} no es un número finito")
    return result


def _as_mapping(value: object, location: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TickSizeConfigError(location, "se esperaba una tabla")
    return value


def _as_sequence(value: object, location: str) -> Sequence[object]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise TickSizeConfigError(location, "se esperaba una lista")
    return value


def _parse_range(raw: object, location: str) -> TickRange:
    entry = _as_mapping(raw, location)
    unknown = sorted(set(entry) - _RANGE_KEYS)
    if unknown:
        raise TickSizeConfigError(location, f"claves desconocidas: {', '.join(unknown)}")
    if "tick" not in entry:
        raise TickSizeConfigError(location, "falta `tick`")
    tick = to_config_decimal(entry["tick"], location)
    if tick <= 0:
        raise TickSizeConfigError(location, f"el tick debe ser mayor a 0 (es {tick})")
    upper: Decimal | None = None
    if "hasta" in entry:
        upper = to_config_decimal(entry["hasta"], location)
        if upper <= 0:
            raise TickSizeConfigError(location, f"`hasta` debe ser mayor a 0 (es {upper})")
    return TickRange(upper=upper, tick=tick)


def _parse_table(name: str, raw: object) -> TickTable:
    location = f"tablas.{name}"
    items = _as_sequence(raw, location)
    if not items:
        raise TickSizeConfigError(location, "la tabla no tiene rangos")
    ranges = tuple(_parse_range(item, f"{location}[{i}]") for i, item in enumerate(items))
    last_index = len(ranges) - 1
    previous: Decimal | None = None
    for i, tick_range in enumerate(ranges):
        range_location = f"{location}[{i}]"
        if tick_range.upper is None:
            if i != last_index:
                raise TickSizeConfigError(
                    range_location, "solo el último rango puede omitir `hasta`"
                )
            continue
        if i == last_index:
            raise TickSizeConfigError(
                range_location,
                "el último rango no debe tener `hasta` (dejaría precios sin tick)",
            )
        if previous is not None and tick_range.upper <= previous:
            raise TickSizeConfigError(
                range_location,
                f"`hasta` ({tick_range.upper}) debe ser mayor que el del rango anterior "
                f"({previous}): los rangos se superponen",
            )
        previous = tick_range.upper
    return TickTable(name=name, ranges=ranges)


def _parse_version(raw: Mapping[str, object]) -> str:
    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise TickSizeConfigError("version", "se esperaba un texto no vacío")
    return version


def _parse_tables(raw: Mapping[str, object]) -> Mapping[str, TickTable]:
    if "tablas" not in raw:
        raise TickSizeConfigError("tablas", "falta la sección")
    tables_raw = _as_mapping(raw["tablas"], "tablas")
    if not tables_raw:
        raise TickSizeConfigError("tablas", "no hay tablas definidas")
    return MappingProxyType({name: _parse_table(name, value) for name, value in tables_raw.items()})


def _parse_assignment(
    raw: Mapping[str, object], tables: Mapping[str, TickTable]
) -> Mapping[InstrumentType, str | None]:
    if "asignacion" not in raw:
        raise TickSizeConfigError("asignacion", "falta la sección")
    assignment_raw = _as_mapping(raw["asignacion"], "asignacion")
    for key in assignment_raw:
        if key not in InstrumentType.__members__:
            raise TickSizeConfigError(f"asignacion.{key}", "tipo desconocido")
    assignment: dict[InstrumentType, str | None] = {}
    for member in InstrumentType:
        location = f"asignacion.{member.name}"
        if member.name not in assignment_raw:
            raise TickSizeConfigError(location, "falta")
        value = assignment_raw[member.name]
        if value == NO_TABLE:
            assignment[member] = None
        elif isinstance(value, str) and value in tables:
            assignment[member] = value
        else:
            raise TickSizeConfigError(
                location, f"{value!r} no es una tabla de [tablas] ni {NO_TABLE!r}"
            )
    return MappingProxyType(assignment)


def _parse_panel_lider(
    raw: Mapping[str, object], tables: Mapping[str, TickTable]
) -> tuple[str, frozenset[str]]:
    if "panel_lider" not in raw:
        raise TickSizeConfigError("panel_lider", "falta la sección")
    panel = _as_mapping(raw["panel_lider"], "panel_lider")
    unknown = sorted(set(panel) - _PANEL_LIDER_KEYS)
    if unknown:
        raise TickSizeConfigError("panel_lider", f"claves desconocidas: {', '.join(unknown)}")
    table = panel.get("tabla")
    if not isinstance(table, str) or table not in tables:
        raise TickSizeConfigError("panel_lider.tabla", f"{table!r} no es una tabla de [tablas]")
    if "simbolos" not in panel:
        raise TickSizeConfigError("panel_lider.simbolos", "falta")
    symbols_raw = _as_sequence(panel["simbolos"], "panel_lider.simbolos")
    symbols: set[str] = set()
    for i, symbol in enumerate(symbols_raw):
        location = f"panel_lider.simbolos[{i}]"
        if not isinstance(symbol, str) or not symbol.strip():
            raise TickSizeConfigError(location, "se esperaba un ticker no vacío")
        if symbol != symbol.strip():
            raise TickSizeConfigError(
                location, f"{symbol!r} tiene espacios al principio o al final"
            )
        if symbol in symbols:
            raise TickSizeConfigError(location, f"{symbol!r} está duplicado")
        symbols.add(symbol)
    return table, frozenset(symbols)


def parse_tick_size_config(raw: Mapping[str, object]) -> TickSizeConfig:
    """Valida el dict de `tomllib` y arma la config inmutable (AC-15, AC-16, AC-17, AC-20).

    Lanza `TickSizeConfigError` en el primer problema; nunca devuelve una config parcial.
    """
    version = _parse_version(raw)
    tables = _parse_tables(raw)
    assignment = _parse_assignment(raw, tables)
    panel_lider_table, panel_lider_symbols = _parse_panel_lider(raw, tables)
    unknown = sorted(set(raw) - _TOP_LEVEL_KEYS)
    if unknown:
        raise TickSizeConfigError(unknown[0], "clave de primer nivel desconocida")
    return TickSizeConfig(
        version=version,
        tables=tables,
        assignment=assignment,
        panel_lider_table=panel_lider_table,
        panel_lider_symbols=panel_lider_symbols,
    )


def extract_ticker(symbol: str) -> str:
    """Ticker de un símbolo de Matriz: `"MERV - XMEV - GGAL - 48hs"` → `"GGAL"`;
    `"GGAL - 48hs"` → `"GGAL"`; `"GGAL"` → `"GGAL"`."""
    parts = [part.strip() for part in symbol.split(" - ")]
    if len(parts) > _MERV_TICKER_INDEX and parts[0] == _MERV_PREFIX:
        return parts[_MERV_TICKER_INDEX]
    return parts[0]


def resolve_table(
    config: TickSizeConfig, instrument_type: InstrumentType, symbol: str
) -> TickTable | None:
    """Tabla para el tipo; `ACCION` con ticker en `panel_lider_symbols` → `panel_lider_table`.

    `None` si el tipo está asignado a "sin_tabla" (AC-18).
    """
    if (
        instrument_type is InstrumentType.ACCION
        and extract_ticker(symbol) in config.panel_lider_symbols
    ):
        return config.tables[config.panel_lider_table]
    name = config.assignment[instrument_type]
    if name is None:
        return None
    return config.tables[name]


def _includes(tick_range: TickRange, price: Decimal, side: Side) -> bool:
    if tick_range.upper is None or price < tick_range.upper:
        return True
    if price > tick_range.upper:
        return False
    match side:
        case "SELL":
            return True
        case "BUY":
            return False
        case _:
            assert_never(side)


def lookup_tick(table: TickTable, price: Decimal, side: Side) -> Decimal:
    """Tick del rango donde cae `price` (> 0).

    `side` es la DIRECCIÓN del desplazamiento del precio respecto del base, no la punta del libro:
    `BUY` = incremento, `SELL` = decremento. Solo importa cuando `price` es exactamente un `upper`:
    `SELL` devuelve el tick de ese rango (AC-11) y `BUY` el del rango siguiente (AC-12).
    Dentro de un rango, ambos lados devuelven lo mismo (AC-10).
    """
    for tick_range in table.ranges:
        if _includes(tick_range, price, side):
            return tick_range.tick
    raise AssertionError(f"la tabla {table.name!r} no tiene rango abierto al final")
