from dataclasses import replace
from datetime import date

from app.services.v2_classification import Bounds
from app.services.v2_fallback import CollectionContext, IntervalCandidate, select_fallback


BASE = IntervalCandidate("synthetic", 1, 1, "u", Bounds("0", "7", True, True),
                         "laboratory_reference", "approved")


def test_context_is_checked_at_collection_and_both_date_endpoints_are_inclusive():
    candidate = replace(BASE, lab="example lab", age_min_days=100,
                        effective_from=date(2026, 1, 1), effective_through=date(2026, 2, 1))
    context = CollectionContext(date(2026, 2, 1), 100, lab="example lab")
    assert select_fallback(1, context, [candidate]) == (candidate, None)
    assert select_fallback(1, replace(context, age_days=None), [candidate]) == (None, "missing_context")
    assert select_fallback(1, replace(context, age_days=99), [candidate]) == (None, "missing_interval")
    assert select_fallback(1, replace(context, collection_day=date(2026, 2, 2)), [candidate]) == (
        None, "missing_interval",
    )


def test_refuses_overlap_and_potential_competition_but_ignores_ineligible_records():
    scoped = replace(BASE, key="method-specific", method="test method")
    assert select_fallback(1, CollectionContext(), [BASE, scoped]) == (None, "missing_context")
    assert select_fallback(1, CollectionContext(method="test method"), [BASE, scoped]) == (
        None, "ambiguous_interval",
    )
    assert select_fallback(1, CollectionContext(), [BASE, replace(scoped, review_state="candidate"),
                                                   replace(BASE, kind="wellness_target")]) == (BASE, None)
