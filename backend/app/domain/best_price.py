"""Mejor precio posible: mejor punta del libro y desplazamiento de un tick, sin I/O.

`BUY` mira los bids y sube un tick; `SELL` mira los asks y baja un tick. Todo en `Decimal`
exacto, en `DECIMAL_CONTEXT` y sin cuantizar (AC-20).
"""

from collections.abc import Iterable
from decimal import Decimal, localcontext
from typing import TypeIs, assert_never

from app.domain.numeric import DECIMAL_CONTEXT
from app.domain.tick_size import Side


def is_valid_price(value: Decimal | None) -> TypeIs[Decimal]:
    """`False` para `None`, NaN, ±inf, cero o negativo (AC-14).

    Chequea `is_finite()` antes de comparar: comparar un NaN de `Decimal` lanza `InvalidOperation`.
    """
    return value is not None and value.is_finite() and value > 0


def best_level_price(prices: Iterable[Decimal | None], side: Side) -> Decimal | None:
    """Mejor punta entre los precios válidos: `BUY` → el máximo (bids), `SELL` → el mínimo (asks).

    `None` si no hay ningún precio válido (AC-12, AC-13, AC-14).
    No asume que el libro venga ordenado.
    """
    valid = [price for price in prices if is_valid_price(price)]
    if not valid:
        return None
    match side:
        case "BUY":
            return max(valid)
        case "SELL":
            return min(valid)
        case _:
            assert_never(side)


def shift_by_tick(reference: Decimal, tick: Decimal, side: Side) -> Decimal | None:
    """`BUY` → reference + tick; `SELL` → reference - tick.

    `None` si el resultado es <= 0 (AC-19). Suma y resta exactas, sin cuantizar (AC-20).
    """
    with localcontext(DECIMAL_CONTEXT):
        match side:
            case "BUY":
                shifted = reference + tick
            case "SELL":
                shifted = reference - tick
            case _:
                assert_never(side)
    return shifted if shifted > 0 else None
