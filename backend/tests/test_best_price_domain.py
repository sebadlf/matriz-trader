"""Mejor punta del libro y desplazamiento de un tick (AC-12, AC-13, AC-14, AC-19, AC-20)."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.best_price import best_level_price, is_valid_price, shift_by_tick
from app.domain.tick_size import Side

INVALID_PRICES: list[Decimal | None] = [
    None,
    Decimal("NaN"),
    Decimal("sNaN"),
    Decimal("Infinity"),
    Decimal("-Infinity"),
    Decimal(0),
    Decimal("-0"),
    Decimal("-0.01"),
]

positive_prices = st.decimals(
    min_value=Decimal("0.0001"),
    max_value=Decimal(1_000_000),
    allow_nan=False,
    allow_infinity=False,
    places=4,
)


@pytest.mark.parametrize("value", INVALID_PRICES)
def test_is_valid_price_rechaza_none_nan_infinito_cero_y_negativo(value: Decimal | None) -> None:
    assert is_valid_price(value) is False


@pytest.mark.parametrize("value", [Decimal("0.0001"), Decimal(1), Decimal("1050.25")])
def test_is_valid_price_acepta_positivos_finitos(value: Decimal) -> None:
    assert is_valid_price(value) is True


def test_best_level_price_buy_devuelve_el_bid_mas_alto_sin_asumir_orden() -> None:
    bids = [Decimal("99.5"), Decimal("100.25"), Decimal(98)]

    assert best_level_price(bids, "BUY") == Decimal("100.25")


def test_best_level_price_sell_devuelve_el_ask_mas_bajo_sin_asumir_orden() -> None:
    asks = [Decimal(101), Decimal("100.75"), Decimal("102.5")]

    assert best_level_price(asks, "SELL") == Decimal("100.75")


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_best_level_price_ignora_niveles_invalidos(side: Side) -> None:
    prices = [*INVALID_PRICES, Decimal("100.5")]

    assert best_level_price(prices, side) == Decimal("100.5")


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_best_level_price_sin_precios_validos_devuelve_none(side: Side) -> None:
    assert best_level_price(INVALID_PRICES, side) is None
    assert best_level_price([], side) is None


def test_best_level_price_acepta_un_generador() -> None:
    assert best_level_price((Decimal(x) for x in ("1", "3", "2")), "BUY") == Decimal(3)


def test_shift_by_tick_buy_suma_un_tick_exacto() -> None:
    result = shift_by_tick(Decimal("100.25"), Decimal("0.05"), "BUY")

    assert isinstance(result, Decimal)
    assert result == Decimal("100.30")


def test_shift_by_tick_sell_resta_un_tick_exacto() -> None:
    result = shift_by_tick(Decimal("100.25"), Decimal("0.05"), "SELL")

    assert isinstance(result, Decimal)
    assert result == Decimal("100.20")


def test_shift_by_tick_no_redondea_una_referencia_fuera_de_grilla() -> None:
    assert shift_by_tick(Decimal("100.123"), Decimal("0.05"), "BUY") == Decimal("100.173")


@pytest.mark.parametrize(
    ("reference", "tick"),
    [(Decimal("0.05"), Decimal("0.05")), (Decimal("0.01"), Decimal("0.05"))],
)
def test_shift_by_tick_sell_que_queda_en_cero_o_negativo_devuelve_none(
    reference: Decimal, tick: Decimal
) -> None:
    assert shift_by_tick(reference, tick, "SELL") is None


def test_shift_by_tick_sell_apenas_positivo_devuelve_el_precio() -> None:
    assert shift_by_tick(Decimal("0.06"), Decimal("0.05"), "SELL") == Decimal("0.01")


@given(reference=positive_prices, ticks=st.integers(min_value=1, max_value=1000))
def test_shift_by_tick_es_exacto_y_reversible(reference: Decimal, ticks: int) -> None:
    tick = Decimal(ticks) * Decimal("0.0001")

    up = shift_by_tick(reference, tick, "BUY")

    assert up is not None
    assert up - reference == tick
    assert shift_by_tick(up, tick, "SELL") == reference
