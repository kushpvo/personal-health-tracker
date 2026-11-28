"""Apply reviewed, directional unit rules without losing decimal precision."""

from dataclasses import dataclass
from decimal import Decimal, Inexact, localcontext
from typing import Callable, Iterable, Mapping

from app.db.v2_base import decimal_is_canonical
from app.services.v2_classification import Bounds


@dataclass(frozen=True)
class UnitRule:
    key: str
    version: int
    concept_id: int
    from_unit: str
    to_unit: str
    factor: str | None = None
    offset: str | None = None
    formula_id: str | None = None
    specimen: str | None = None
    property: str | None = None
    method: str | None = None


@dataclass(frozen=True)
class Conversion:
    state: str
    reason: str | None = None
    value: str | None = None
    unit: str | None = None
    bounds: Bounds | None = None
    rule: UnitRule | None = None


def convert_measurement(
    value: str, from_unit: str | None, to_unit: str | None, *,
    concept_id: int | None, rules: Iterable[UnitRule], bounds: Bounds | None = None,
    context: Mapping[str, str | None] | None = None,
    formulas: Mapping[str, Callable[[Decimal], Decimal]] | None = None,
) -> Conversion:
    """Convert a value and optional same-source-unit bounds as one operation.

    The caller supplies verified case-sensitive unit codes and active approved rules.
    Raw report values and spellings stay in the observation evidence.
    """
    points = [value]
    if bounds is not None:
        points.extend(point for point in (bounds.lower, bounds.upper) if point is not None)
    if not all(decimal_is_canonical(point) for point in points):
        raise ValueError("Measurement and bounds must be canonical decimal strings.")
    if not from_unit or not to_unit:
        return Conversion("unsupported", "unit_unknown")
    if from_unit == to_unit:
        return Conversion("exact", value=value, unit=to_unit, bounds=bounds)

    known = context or {}
    applicable = []
    potentially_applicable = False
    for rule in rules:
        if (rule.concept_id, rule.from_unit, rule.to_unit) != (concept_id, from_unit, to_unit):
            continue
        required = {key: getattr(rule, key) for key in ("specimen", "property", "method")
                    if getattr(rule, key) is not None}
        if any(known.get(key) not in (None, expected) for key, expected in required.items()):
            continue
        if any(known.get(key) is None for key in required):
            potentially_applicable = True
        else:
            applicable.append(rule)
    if len(applicable) > 1 or (applicable and potentially_applicable):
        return Conversion("ambiguous", "conversion_ambiguous")
    if not applicable:
        return Conversion("unsupported", "missing_context" if potentially_applicable else "conversion_unsupported")

    rule = applicable[0]
    formula = (formulas or {}).get(rule.formula_id) if rule.formula_id else None
    if rule.formula_id and formula is None:
        return Conversion("unsupported", "conversion_unsupported")

    def transform(point: str | None) -> str | None:
        if point is None:
            return None
        with localcontext() as precision:
            # At most 256 significant digits per operand. This also covers
            # adding offsets when two inputs have disjoint decimal places.
            precision.prec = 600
            precision.traps[Inexact] = True
            number = Decimal(point)
            if formula is not None:
                result = formula(number)
            else:
                if not decimal_is_canonical(rule.factor) or not decimal_is_canonical(rule.offset):
                    raise ValueError("Invalid affine rule.")
                factor = Decimal(rule.factor)
                if factor <= 0:
                    raise ValueError("A conversion factor must be positive.")
                result = number * factor + Decimal(rule.offset)
            if not result.is_finite() or (result and not -128 <= result.adjusted() < 128):
                raise ValueError("Result cannot be represented.")
            if not result:
                return "0"
            output = format(result, "f")
            if "." in output:
                output = output.rstrip("0").rstrip(".")
            if not decimal_is_canonical(output):
                raise ValueError("Result cannot be represented.")
            return output

    try:
        converted_value = transform(value)
        converted_bounds = None if bounds is None else Bounds(
            transform(bounds.lower), transform(bounds.upper), bounds.lower_inclusive, bounds.upper_inclusive,
        )
    except (ArithmeticError, ValueError):
        return Conversion("unsupported", "result_not_representable")
    return Conversion("converted", value=converted_value, unit=to_unit, bounds=converted_bounds, rule=rule)
