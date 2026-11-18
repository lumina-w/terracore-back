"""Converting a dose to the unit its supply's stock is kept in."""

from decimal import ROUND_HALF_UP, Decimal

from rest_framework.exceptions import ValidationError

# Spellings that name the same unit. ml and cc are the same volume.
_ALIASES = {"cc": "ml", "mililitro": "ml", "mililitros": "ml", "gr": "g", "gramo": "g"}

STOCK_STEP = Decimal("0.001")


def normalize_unit(unit: str) -> str:
    text = (unit or "").strip().lower()
    return _ALIASES.get(text, text)


def dose_to_stock(supply, dose, dose_unit, field="dose") -> Decimal:
    """How much of `supply` (in its own `unit`) a dose of `dose` `dose_unit` uses.

    Same unit: the dose itself. Otherwise the supply's presentation equivalence
    converts it (`content_per_unit` of `content_unit` per unit): 5 ml of a box of
    200 ml are 0.025 boxes. Rounded to the stock's 3 decimals, never below 0.001
    so a tiny dose still leaves its movement. Without a usable equivalence the
    dose cannot be discounted and the record is refused on `field`.
    """
    dose = Decimal(str(dose))
    unit = normalize_unit(dose_unit)
    if unit == normalize_unit(supply.unit):
        return dose
    content = supply.content_per_unit
    if content and unit == normalize_unit(supply.content_unit):
        quantity = (dose / content).quantize(STOCK_STEP, rounding=ROUND_HALF_UP)
        return max(quantity, STOCK_STEP)
    raise ValidationError(
        {
            field: (
                f"'{supply.name}' está en {supply.unit} y la dosis en {dose_unit}. "
                f"Registra en Insumos cuántos {dose_unit} trae cada {supply.unit}."
            )
        }
    )
