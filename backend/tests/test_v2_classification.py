import pytest

from app.services.v2_classification import Bounds, classify_numeric


@pytest.mark.parametrize(("value", "op", "bounds", "expected"), [
    ("5", "<", Bounds("3", "7", True, True), ("indeterminate", "censored_overlap")),
    ("3", "<", Bounds("3", "7", True, True), ("below", "classified")),
    ("3", "<=", Bounds("3", "7", True, True), ("indeterminate", "censored_overlap")),
    ("3", "<=", Bounds("3", "7", False, True), ("below", "classified")),
    ("7", ">", Bounds("3", "7", True, True), ("above", "classified")),
    ("7", ">=", Bounds("3", "7", True, True), ("indeterminate", "censored_overlap")),
    ("7", ">=", Bounds("3", "7", True, False), ("above", "classified")),
    ("0", "=", Bounds("0", None, False, None), ("below", "classified")),
    ("0", "=", Bounds("0", None, True, None), ("within", "classified")),
    ("0", ">", Bounds("0", None, False, None), ("within", "classified")),
    ("0", "<", Bounds(None, "0", None, False), ("within", "classified")),
    ("0", "<=", Bounds(None, "0", None, False), ("indeterminate", "censored_overlap")),
    ("1.0000000000000001", "=", Bounds(None, "1", None, True), ("above", "classified")),
    ("0", "=", None, ("unknown", "missing_interval")),
])
def test_endpoint_and_comparator_semantics(value, op, bounds, expected):
    assert classify_numeric(value, op, "u", bounds, "u") == expected


def test_units_must_be_verified_and_equal_before_classifying():
    interval = Bounds("3", "7", True, True)
    assert classify_numeric("5", "=", None, interval, "u") == ("indeterminate", "unit_unknown")
    assert classify_numeric("5", "=", "v", interval, "u") == ("indeterminate", "conversion_unsupported")
