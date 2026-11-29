"""Select one eligible laboratory interval using recorded collection context."""

from dataclasses import dataclass
from datetime import date
from typing import Iterable

from app.services.v2_classification import Bounds


@dataclass(frozen=True)
class CollectionContext:
    collection_day: date | None = None
    age_days: int | None = None
    lab: str | None = None
    specimen: str | None = None
    method: str | None = None
    platform: str | None = None
    physiology: str | None = None
    pregnancy: str | None = None
    population: str | None = None


@dataclass(frozen=True)
class IntervalCandidate:
    key: str
    version: int
    concept_id: int
    unit: str
    bounds: Bounds
    kind: str
    review_state: str
    lab: str | None = None
    specimen: str | None = None
    method: str | None = None
    platform: str | None = None
    physiology: str | None = None
    pregnancy: str | None = None
    population: str | None = None
    age_min_days: int | None = None
    age_max_days: int | None = None
    effective_from: date | None = None
    effective_through: date | None = None


def select_fallback(
    concept_id: int | None, context: CollectionContext, candidates: Iterable[IntervalCandidate],
) -> tuple[IntervalCandidate | None, str | None]:
    """Use only when the original report supplied no interval."""
    if concept_id is None:
        return None, "unmapped_concept"
    eligible = []
    incomplete_context = False
    for candidate in candidates:
        if (candidate.concept_id, candidate.kind, candidate.review_state) != (
            concept_id, "laboratory_reference", "approved",
        ):
            continue
        verdict = _applicability(candidate, context)
        if verdict is True:
            eligible.append(candidate)
        elif verdict is None:
            incomplete_context = True
    if len(eligible) > 1:
        return None, "ambiguous_interval"
    if incomplete_context:
        return None, "missing_context"
    if not eligible:
        return None, "missing_interval"
    return eligible[0], None


def _applicability(candidate: IntervalCandidate, context: CollectionContext) -> bool | None:
    missing = False
    for field in ("lab", "specimen", "method", "platform", "physiology", "pregnancy", "population"):
        expected = getattr(candidate, field)
        actual = getattr(context, field)
        if expected is None:
            continue
        if actual is None:
            missing = True
        elif actual != expected:
            return False

    for actual, lower, upper in (
        (context.age_days, candidate.age_min_days, candidate.age_max_days),
        (context.collection_day, candidate.effective_from, candidate.effective_through),
    ):
        if lower is None and upper is None:
            continue
        if actual is None:
            missing = True
        elif (lower is not None and actual < lower) or (upper is not None and actual > upper):
            return False
    return None if missing else True
