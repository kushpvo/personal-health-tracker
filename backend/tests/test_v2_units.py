from app.services.v2_classification import Bounds, classify_numeric
from app.services.v2_units import UnitRule, convert_measurement


def test_affine_conversion_converts_bounds_and_keeps_classification():
    rule = UnitRule("synthetic", 1, 1, "a", "b", "2", "-1")
    bounds = Bounds("3", "7", True, False)
    result = convert_measurement("7", "a", "b", concept_id=1, rules=[rule], bounds=bounds)
    assert (result.state, result.value, result.bounds) == ("converted", "13", Bounds("5", "13", True, False))
    assert classify_numeric(result.value, "=", result.unit, result.bounds, result.unit) == ("above", "classified")


def test_requires_reviewed_direction_concept_and_context():
    rule = UnitRule("synthetic", 1, 1, "a", "b", "2", "0", method="instrument-a")
    generic = UnitRule("other", 1, 1, "a", "b", "3", "0")
    assert convert_measurement("7", "b", "a", concept_id=1, rules=[rule]).state == "unsupported"
    assert convert_measurement("7", "a", "b", concept_id=2, rules=[rule]).state == "unsupported"
    assert convert_measurement("7", "a", "b", concept_id=1, rules=[rule]).reason == "missing_context"
    assert convert_measurement("7", "a", "b", concept_id=1, rules=[rule, generic]).state == "ambiguous"
    assert convert_measurement("7", "a", "b", concept_id=1, rules=[rule],
                               context={"method": "instrument-a"}).value == "14"


def test_unsupported_bound_never_returns_a_partially_converted_result():
    rule = UnitRule("synthetic", 1, 1, "a", "b", "10", "0")
    oversized = "9" * 128
    result = convert_measurement("7", "a", "b", concept_id=1, rules=[rule],
                                 bounds=Bounds(None, oversized, None, True))
    assert (result.state, result.reason, result.value, result.bounds) == (
        "unsupported", "result_not_representable", None, None,
    )
