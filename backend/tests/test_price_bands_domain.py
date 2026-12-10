"""Bandas de precio: límites y parseo de la configuración (AC-2, AC-3, AC-5, AC-10)."""

import inspect
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain import price_bands
from app.domain.price_bands import (
    NO_BAND,
    PriceBandsConfigError,
    band_limits,
    is_price_within_band,
    parse_price_bands_config,
)
from app.domain.utils_instrument import InstrumentType


def _valid_raw() -> dict[str, object]:
    return {
        "version": "BYMA-CIR3569-2025-09-08",
        "bandas": {"renta_variable": "5.00", "renta_fija": "3.00"},
        "asignacion": {
            "ACCION": "renta_variable",
            "CEDEAR": "renta_variable",
            "BONO": "renta_fija",
            "OBLIGACION_NEGOCIABLE": "renta_fija",
            "LETRA": "renta_fija",
            "FUTURO": NO_BAND,
            "OPCION_SOBRE_ACCION": NO_BAND,
            "OPCION_SOBRE_FUTURO": NO_BAND,
        },
    }


# --- band_limits / is_price_within_band (AC-2, AC-3, AC-5) ---


def test_band_limits_are_exact_decimals() -> None:
    lower, upper = band_limits(Decimal(1000), Decimal("5.00"))
    assert (lower, upper) == (Decimal("950.00"), Decimal("1050.00"))
    assert isinstance(lower, Decimal)
    assert isinstance(upper, Decimal)


def test_band_limits_renta_fija() -> None:
    assert band_limits(Decimal(100), Decimal("3.00")) == (Decimal("97.00"), Decimal("103.00"))


@pytest.mark.parametrize(
    "price",
    ["950", "950.00", "950.01", "1000", "1049.99", "1050", "1050.00"],
)
def test_price_inside_band_including_limits(price: str) -> None:
    assert is_price_within_band(Decimal(price), Decimal(1000), Decimal("5.00")) is True


@pytest.mark.parametrize(
    "price",
    ["949.99", "949.99999999", "1050.01", "1050.00000001"],
)
def test_price_outside_band(price: str) -> None:
    assert is_price_within_band(Decimal(price), Decimal(1000), Decimal("5.00")) is False


@pytest.mark.parametrize(
    ("price", "expected"),
    [("97", True), ("103", True), ("96.99", False), ("103.01", False)],
)
def test_renta_fija_examples(price: str, *, expected: bool) -> None:
    assert is_price_within_band(Decimal(price), Decimal(100), Decimal("3.00")) is expected


def test_domain_module_does_not_use_float() -> None:
    assert "float(" not in inspect.getsource(price_bands)


_positive = st.decimals(
    min_value=Decimal("0.00000001"),
    max_value=Decimal(10_000_000),
    allow_nan=False,
    allow_infinity=False,
    places=8,
)
_pct = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("99.99"), allow_nan=False, places=2)


@given(price=_positive, base=_positive, pct=_pct)
def test_within_band_matches_limits(price: Decimal, base: Decimal, pct: Decimal) -> None:
    lower, upper = band_limits(base, pct)
    assert is_price_within_band(price, base, pct) is (lower <= price <= upper)


# --- parse_price_bands_config (AC-10) ---


def test_parse_valid_config() -> None:
    config = parse_price_bands_config(_valid_raw())
    assert config.version == "BYMA-CIR3569-2025-09-08"
    assert config.bands == {"renta_variable": Decimal("5.00"), "renta_fija": Decimal("3.00")}
    assert set(config.assignment) == set(InstrumentType)
    assert config.assignment[InstrumentType.ACCION] == Decimal("5.00")
    assert config.assignment[InstrumentType.BONO] == Decimal("3.00")
    assert config.assignment[InstrumentType.FUTURO] is None


def test_parsed_config_is_read_only() -> None:
    config = parse_price_bands_config(_valid_raw())
    with pytest.raises(TypeError):
        config.bands["renta_fija"] = Decimal(1)  # type: ignore[index]


def test_integer_percentage_is_accepted() -> None:
    raw = _valid_raw()
    raw["bandas"] = {"renta_variable": 5, "renta_fija": "3.00"}
    assert parse_price_bands_config(raw).bands["renta_variable"] == Decimal(5)


def _with(path: str, value: object) -> dict[str, object]:
    """Copia de la config válida con `path` (`a` o `a.b`) reemplazado; `...` borra la clave."""
    raw = _valid_raw()
    top, _, sub = path.partition(".")
    if not sub:
        if value is ...:
            del raw[top]
        else:
            raw[top] = value
        return raw
    table = raw[top]
    assert isinstance(table, dict)
    table = dict(table)
    if value is ...:
        del table[sub]
    else:
        table[sub] = value
    raw[top] = table
    return raw


@pytest.mark.parametrize(
    ("raw", "location"),
    [
        pytest.param(_with("version", ...), "version", id="sin-version"),
        pytest.param(_with("version", "  "), "version", id="version-vacia"),
        pytest.param(_with("version", 1), "version", id="version-no-texto"),
        pytest.param(_with("extra", "x"), "extra", id="clave-desconocida"),
        pytest.param(_with("bandas", ...), "bandas", id="sin-bandas"),
        pytest.param(_with("bandas", {}), "bandas", id="bandas-vacia"),
        pytest.param(_with("bandas", "5"), "bandas", id="bandas-no-tabla"),
        pytest.param(_with("bandas.renta_fija", "abc"), "bandas.renta_fija", id="no-decimal"),
        pytest.param(_with("bandas.renta_fija", 3.0), "bandas.renta_fija", id="float"),
        pytest.param(_with("bandas.renta_fija", True), "bandas.renta_fija", id="bool"),
        pytest.param(_with("bandas.renta_fija", "NaN"), "bandas.renta_fija", id="nan"),
        pytest.param(_with("bandas.renta_fija", "Infinity"), "bandas.renta_fija", id="inf"),
        pytest.param(_with("bandas.renta_fija", "0"), "bandas.renta_fija", id="cero"),
        pytest.param(_with("bandas.renta_fija", "100"), "bandas.renta_fija", id="cien"),
        pytest.param(_with("bandas.renta_fija", "-1"), "bandas.renta_fija", id="negativo"),
        pytest.param(_with("bandas.sin_banda", "1"), "bandas.sin_banda", id="nombre-reservado"),
        pytest.param(_with("asignacion", ...), "asignacion", id="sin-asignacion"),
        pytest.param(_with("asignacion", "x"), "asignacion", id="asignacion-no-tabla"),
        pytest.param(_with("asignacion.SWAP", NO_BAND), "asignacion.SWAP", id="tipo-desconocido"),
        pytest.param(_with("asignacion.LETRA", ...), "asignacion.LETRA", id="miembro-faltante"),
        pytest.param(_with("asignacion.BONO", "otra"), "asignacion.BONO", id="banda-inexistente"),
        pytest.param(_with("asignacion.BONO", 3), "asignacion.BONO", id="banda-no-texto"),
    ],
)
def test_invalid_config_names_the_key(raw: dict[str, object], location: str) -> None:
    with pytest.raises(PriceBandsConfigError) as excinfo:
        parse_price_bands_config(raw)
    assert excinfo.value.location == location
    assert excinfo.value.reason
    assert str(excinfo.value).startswith(f"{location}: ")
