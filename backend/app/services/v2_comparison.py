"""Exact deltas for compatible, uncensored published measurements."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from typing import Iterable

from app.db.v2_base import decimal_is_canonical


@dataclass(frozen=True)
class ComparableResult:
    collection_day: date | None
    concept_id: int | None
    concept_code_id: int | None
    unit_id: int | None
    specimen: str | None
    method: str | None
    property: str | None
    value: str | None
    comparator: str | None


@dataclass(frozen=True)
class ApprovedComparison:
    left_code_id: int
    right_code_id: int
    specimen: str
    method: str
    property: str


@dataclass(frozen=True)
class Change:
    absolute: Decimal
    percent: Decimal | None


def exact_change(
    prior: ComparableResult, latest: ComparableResult, rules: Iterable[ApprovedComparison] = (),
) -> Change | None:
    if (prior.collection_day is None or latest.collection_day is None or prior.collection_day >= latest.collection_day
            or prior.comparator != "=" or latest.comparator != "="
            or not decimal_is_canonical(prior.value) or not decimal_is_canonical(latest.value)):
        return None
    context = (prior.concept_id, prior.unit_id, prior.specimen, prior.method, prior.property)
    if None in context or context != (latest.concept_id, latest.unit_id, latest.specimen, latest.method, latest.property):
        return None
    if prior.concept_code_id != latest.concept_code_id:
        if not any(
            {rule.left_code_id, rule.right_code_id} == {prior.concept_code_id, latest.concept_code_id}
            and (rule.specimen, rule.method, rule.property) == context[2:]
            for rule in rules
        ):
            return None
    with localcontext() as arithmetic:
        arithmetic.prec = 600
        baseline = Decimal(prior.value)
        change = Decimal(latest.value) - baseline
        # Percentage is presentation-only and may be a repeating decimal.
        percentage = (change * 100 / abs(baseline)).quantize(Decimal("0.1")) if baseline else None
    return Change(change, percentage)
