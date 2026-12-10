"""El TOML de bandas versionado (`backend/config/price_bands.toml`) contra el Anexo BYMA N° 3569.

Si alguien edita el archivo y un porcentaje deja de coincidir con el Anexo, un
`InstrumentType` queda sin decidir o el archivo deja de cargar, el gate del backend falla
(AC-4, AC-11). También cubre la carga desde disco: archivo faltante o inválido (AC-10) y
valor nuevo tras «reiniciar», es decir, limpiar las cachés (AC-9).
"""

import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Final

import pytest

from app.core.config import DEFAULT_PRICE_BANDS_FILE, get_settings
from app.domain.price_bands import PriceBandsConfig, is_price_within_band
from app.domain.utils_instrument import InstrumentType
from app.services.utils_instrument import (
    PriceBandsConfigLoadError,
    get_price_bands_config,
    load_price_bands_config,
)

# Transcripción independiente del Anexo de la Circular BYMA N° 3569 (versión 08-09-2025),
# sección «Bandas de Precio»; `None` = sin banda (no está en el Anexo).
EXPECTED_PCT: Final[dict[InstrumentType, Decimal | None]] = {
    InstrumentType.ACCION: Decimal(5),
    InstrumentType.CEDEAR: Decimal(5),
    InstrumentType.BONO: Decimal(3),
    InstrumentType.OBLIGACION_NEGOCIABLE: Decimal(3),
    InstrumentType.LETRA: Decimal(3),
    InstrumentType.FUTURO: None,
    InstrumentType.OPCION_SOBRE_ACCION: None,
    InstrumentType.OPCION_SOBRE_FUTURO: None,
}

MINIMAL_TOML: Final = """\
version = "test"

[bandas]
unica = {pct}

[asignacion]
ACCION = "unica"
CEDEAR = "unica"
BONO = "unica"
OBLIGACION_NEGOCIABLE = "unica"
LETRA = "unica"
FUTURO = "sin_banda"
OPCION_SOBRE_ACCION = "sin_banda"
{extra}
"""

_LAST_MEMBER: Final = 'OPCION_SOBRE_FUTURO = "sin_banda"'


def _toml(pct: str = '"5.00"', extra: str = _LAST_MEMBER) -> str:
    return MINIMAL_TOML.format(pct=pct, extra=extra)


@pytest.fixture(autouse=True)
def clear_caches() -> Iterator[None]:
    """`get_settings` y `get_price_bands_config` se cachean por proceso; cada test limpia."""
    get_settings.cache_clear()
    get_price_bands_config.cache_clear()
    yield
    get_settings.cache_clear()
    get_price_bands_config.cache_clear()


@pytest.fixture(scope="module")
def versioned() -> PriceBandsConfig:
    return load_price_bands_config(DEFAULT_PRICE_BANDS_FILE)


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


# --- Archivo versionado (AC-4, AC-11) ---


def test_versioned_file_loads(versioned: PriceBandsConfig) -> None:
    assert versioned.version == "BYMA-CIR3569-2025-09-08"


def test_settings_default_loads_versioned_file() -> None:
    assert get_settings().price_bands_file == DEFAULT_PRICE_BANDS_FILE
    assert get_price_bands_config().version == "BYMA-CIR3569-2025-09-08"


def test_every_instrument_type_is_decided(versioned: PriceBandsConfig) -> None:
    assert set(versioned.assignment) == set(InstrumentType)


def test_percentages_match_annex(versioned: PriceBandsConfig) -> None:
    assert dict(versioned.assignment) == EXPECTED_PCT


def test_versioned_values_are_decimal(versioned: PriceBandsConfig) -> None:
    for pct in versioned.bands.values():
        assert type(pct) is Decimal


@pytest.mark.parametrize(
    ("instrument_type", "base", "price", "expected"),
    [
        (InstrumentType.ACCION, "1000", "1050", True),
        (InstrumentType.ACCION, "1000", "1050.01", False),
        (InstrumentType.ACCION, "1000", "950", True),
        (InstrumentType.ACCION, "1000", "949.99", False),
        (InstrumentType.BONO, "100", "97", True),
        (InstrumentType.BONO, "100", "96.99", False),
        (InstrumentType.BONO, "100", "103", True),
        (InstrumentType.BONO, "100", "103.01", False),
    ],
)
def test_annex_examples(
    versioned: PriceBandsConfig,
    instrument_type: InstrumentType,
    base: str,
    price: str,
    *,
    expected: bool,
) -> None:
    pct = versioned.assignment[instrument_type]
    assert pct is not None
    assert is_price_within_band(Decimal(price), Decimal(base), pct) is expected


# --- Carga desde disco (AC-10) ---


def test_missing_file_names_the_path(tmp_path: Path) -> None:
    path = tmp_path / "no_existe.toml"
    with pytest.raises(PriceBandsConfigLoadError, match=re.escape("no_existe.toml")):
        load_price_bands_config(path)


def test_invalid_toml_syntax_names_the_path(tmp_path: Path) -> None:
    path = _write(tmp_path / "roto.toml", "version = \n[bandas")
    with pytest.raises(PriceBandsConfigLoadError, match=re.escape("roto.toml")):
        load_price_bands_config(path)


@pytest.mark.parametrize(
    ("pct", "extra", "location"),
    [
        ('"0"', _LAST_MEMBER, "bandas.unica"),
        ('"100"', _LAST_MEMBER, "bandas.unica"),
        ('"-1"', _LAST_MEMBER, "bandas.unica"),
        ('"abc"', _LAST_MEMBER, "bandas.unica"),
        ('"NaN"', _LAST_MEMBER, "bandas.unica"),
        ("5.00", _LAST_MEMBER, "bandas.unica"),
        ('"5.00"', "", "asignacion.OPCION_SOBRE_FUTURO"),
        ('"5.00"', 'OPCION_SOBRE_FUTURO = "otra"', "asignacion.OPCION_SOBRE_FUTURO"),
        ('"5.00"', f'{_LAST_MEMBER}\nSWAP = "unica"', "asignacion.SWAP"),
    ],
)
def test_invalid_config_names_path_and_key(
    tmp_path: Path, pct: str, extra: str, location: str
) -> None:
    path = _write(tmp_path / "bandas.toml", _toml(pct, extra))
    with pytest.raises(PriceBandsConfigLoadError) as exc_info:
        load_price_bands_config(path)
    message = str(exc_info.value)
    assert str(path) in message
    assert location in message


def test_quoted_value_keeps_its_scale(tmp_path: Path) -> None:
    path = _write(tmp_path / "bandas.toml", _toml('"5.00"'))
    pct = load_price_bands_config(path).bands["unica"]
    assert type(pct) is Decimal
    assert str(pct) == "5.00"


# --- Cambio de valor + «reinicio» (AC-9) ---


def test_changed_value_is_used_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "bandas.toml", _toml('"5.00"'))
    monkeypatch.setenv("PRICE_BANDS_FILE", str(path))

    first = get_price_bands_config()
    assert first.assignment[InstrumentType.ACCION] == Decimal("5.00")

    _write(path, _toml('"7.50"'))
    assert get_price_bands_config() is first  # sin reinicio sigue la config cacheada

    get_settings.cache_clear()
    get_price_bands_config.cache_clear()
    assert get_price_bands_config().assignment[InstrumentType.ACCION] == Decimal("7.50")
