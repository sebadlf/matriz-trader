"""Bandas de precio por tipo de instrumento (AC-2, AC-3, AC-5, AC-10).

Una banda es un porcentaje sobre el precio base: se aceptan precios en
`[base * (1 - pct/100), base * (1 + pct/100)]`, límites incluidos. Todo en `Decimal`,
nunca en punto flotante.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from types import MappingProxyType
from typing import Final

from app.domain.numeric import DECIMAL_CONTEXT
from app.domain.utils_instrument import InstrumentType

NO_BAND: Final = "sin_banda"
_TOP_LEVEL_KEYS: Final = frozenset({"version", "bandas", "asignacion"})
_MIN_PCT: Final = Decimal(0)  # excluido
_MAX_PCT: Final = Decimal(100)  # excluido


class PriceBandsConfigError(ValueError):
    """Config de bandas inválida.

    `location` nombra la clave (`bandas.renta_fija`, `asignacion.BONO`).
    """

    def __init__(self, location: str, reason: str) -> None:
        super().__init__(f"{location}: {reason}")
        self.location = location
        self.reason = reason


@dataclass(frozen=True, slots=True)
class PriceBandsConfig:
    version: str
    bands: Mapping[str, Decimal]
    """Nombre de banda → porcentaje, con 0 < pct < 100."""
    assignment: Mapping[InstrumentType, Decimal | None]
    """Todos los miembros de `InstrumentType`; `None` = sin banda."""


def _as_mapping(value: object, location: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise PriceBandsConfigError(location, "se esperaba una tabla")
    return value


def _to_pct(value: object, location: str) -> Decimal:
    """`str` o `int` (no `bool`) → `Decimal` finito con 0 < pct < 100."""
    result: Decimal
    if isinstance(value, bool):
        raise PriceBandsConfigError(location, f"se esperaba un número decimal, no {value!r}")
    if isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation:
            raise PriceBandsConfigError(location, f"{value!r} no es un número decimal") from None
    else:
        raise PriceBandsConfigError(
            location, f"se esperaba un número decimal entre comillas, no {type(value).__name__}"
        )
    if not result.is_finite():
        raise PriceBandsConfigError(location, f"{value!r} no es un número finito")
    if not _MIN_PCT < result < _MAX_PCT:
        raise PriceBandsConfigError(
            location, f"{value!r} tiene que ser mayor que 0 y menor que 100"
        )
    return result


def _parse_version(raw: Mapping[str, object]) -> str:
    version = raw.get("version")
    if not isinstance(version, str) or not version.strip():
        raise PriceBandsConfigError("version", "falta o no es un texto no vacío")
    return version


def _parse_bands(raw: Mapping[str, object]) -> dict[str, Decimal]:
    if "bandas" not in raw:
        raise PriceBandsConfigError("bandas", "falta la tabla")
    table = _as_mapping(raw["bandas"], "bandas")
    if not table:
        raise PriceBandsConfigError("bandas", "la tabla está vacía")
    bands: dict[str, Decimal] = {}
    for name, value in table.items():
        location = f"bandas.{name}"
        if name == NO_BAND:
            raise PriceBandsConfigError(location, f"{NO_BAND!r} es un nombre reservado")
        bands[name] = _to_pct(value, location)
    return bands


def _parse_assignment(
    raw: Mapping[str, object], bands: Mapping[str, Decimal]
) -> dict[InstrumentType, Decimal | None]:
    if "asignacion" not in raw:
        raise PriceBandsConfigError("asignacion", "falta la tabla")
    table = _as_mapping(raw["asignacion"], "asignacion")
    valid_types = {member.value: member for member in InstrumentType}
    assignment: dict[InstrumentType, Decimal | None] = {}
    for key, value in table.items():
        location = f"asignacion.{key}"
        instrument_type = valid_types.get(key)
        if instrument_type is None:
            raise PriceBandsConfigError(location, "tipo de instrumento desconocido")
        if value == NO_BAND:
            assignment[instrument_type] = None
        elif isinstance(value, str) and value in bands:
            assignment[instrument_type] = bands[value]
        else:
            raise PriceBandsConfigError(
                location, f"{value!r} no es una banda de [bandas] ni {NO_BAND!r}"
            )
    for member in InstrumentType:
        if member not in assignment:
            raise PriceBandsConfigError(f"asignacion.{member.value}", "falta")
    return assignment


def parse_price_bands_config(raw: Mapping[str, object]) -> PriceBandsConfig:
    """Valida el dict de `tomllib` (AC-10). Lanza `PriceBandsConfigError` en el primer problema."""
    for key in raw:
        if key not in _TOP_LEVEL_KEYS:
            raise PriceBandsConfigError(key, "clave de primer nivel desconocida")
    version = _parse_version(raw)
    bands = _parse_bands(raw)
    assignment = _parse_assignment(raw, bands)
    return PriceBandsConfig(
        version=version,
        bands=MappingProxyType(bands),
        assignment=MappingProxyType(assignment),
    )


def band_limits(base: Decimal, pct: Decimal) -> tuple[Decimal, Decimal]:
    """(base * (1 - pct/100), base * (1 + pct/100)) en `DECIMAL_CONTEXT` (AC-2, AC-5)."""
    with localcontext(DECIMAL_CONTEXT):
        factor = pct / _MAX_PCT
        return base * (1 - factor), base * (1 + factor)


def is_price_within_band(price: Decimal, base: Decimal, pct: Decimal) -> bool:
    """`lower <= price <= upper` (AC-2, AC-3). Precondición: `price` y `base` finitos y > 0."""
    lower, upper = band_limits(base, pct)
    return lower <= price <= upper
