"""Classify numeric results against an already selected, same-unit interval."""

from dataclasses import dataclass
from decimal import Decimal

from app.db.v2_base import decimal_is_canonical


@dataclass(frozen=True)
class Bounds:
    lower: str | None
    upper: str | None
    lower_inclusive: bool | None
    upper_inclusive: bool | None


def classify_numeric(
    value: str, comparator: str, result_unit: str | None,
    bounds: Bounds | None, interval_unit: str | None,
) -> tuple[str, str]:
    if not decimal_is_canonical(value) or comparator not in {"=", "<", "<=", ">", ">="}:
        raise ValueError("Invalid numeric observation.")
    if bounds is None:
        return "unknown", "missing_interval"
    lo = _parse_endpoint(bounds.lower, bounds.lower_inclusive)
    hi = _parse_endpoint(bounds.upper, bounds.upper_inclusive)
    if lo is None and hi is None:
        raise ValueError("An interval needs at least one endpoint.")
    if lo is not None and hi is not None:
        if lo > hi or (lo == hi and not (bounds.lower_inclusive and bounds.upper_inclusive)):
            raise ValueError("The interval is empty.")
    if not result_unit or not interval_unit:
        return "indeterminate", "unit_unknown"
    if result_unit != interval_unit:
        return "indeterminate", "conversion_unsupported"

    point = Decimal(value)
    at_or_below = lo is not None and (point < lo or (point == lo and not bounds.lower_inclusive))
    at_or_above = hi is not None and (point > hi or (point == hi and not bounds.upper_inclusive))
    if comparator == "=":
        if at_or_below:
            return "below", "classified"
        if at_or_above:
            return "above", "classified"
        return "within", "classified"
    if comparator in {"<", "<="}:
        if at_or_below or (lo == point and comparator == "<"):
            return "below", "classified"
        if lo is None and (hi is None or point < hi or (
            point == hi and (bounds.upper_inclusive or comparator == "<")
        )):
            return "within", "classified"
    else:
        if at_or_above or (hi == point and comparator == ">"):
            return "above", "classified"
        if hi is None and (lo is None or point > lo or (
            point == lo and (bounds.lower_inclusive or comparator == ">")
        )):
            return "within", "classified"
    return "indeterminate", "censored_overlap"


def _parse_endpoint(value: str | None, inclusive: bool | None) -> Decimal | None:
    if value is None and inclusive is None:
        return None
    if not decimal_is_canonical(value) or type(inclusive) is not bool:
        raise ValueError("Invalid interval endpoint.")
    return Decimal(value)
