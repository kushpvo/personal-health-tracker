from dataclasses import replace
from datetime import date
from decimal import Decimal

from app.services.v2_comparison import ApprovedComparison, ComparableResult, exact_change


def test_changes_require_comparable_dated_exact_values():
    initial = ComparableResult(date(2026, 1, 1), 1, 1, 1, "sample", "method", "property", "2", "=")
    later = replace(initial, collection_day=date(2026, 2, 1), value="3")
    assert exact_change(initial, later).absolute == Decimal(1)
    assert exact_change(initial, later).percent == Decimal(50)
    assert exact_change(replace(initial, value="0"), later).percent is None
    for changed in (replace(later, unit_id=2), replace(later, method=None),
                    replace(later, comparator="<"), replace(later, collection_day=None)):
        assert exact_change(initial, changed) is None
    other_code = replace(later, concept_code_id=2)
    assert exact_change(initial, other_code) is None
    rule = ApprovedComparison(1, 2, "sample", "method", "property")
    assert exact_change(initial, other_code, [rule]).absolute == Decimal(1)
