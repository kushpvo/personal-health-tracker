from collections import Counter
import json

import pytest

from app.db.seed_audit import SEED_DIR, audit_legacy_seed, main


@pytest.fixture
def baseline():
    rows = json.loads((SEED_DIR / "biomarkers.json").read_text(encoding="utf-8"))
    ledger = json.loads((SEED_DIR / "audit-ledger.json").read_text(encoding="utf-8"))
    return rows, ledger


def test_legacy_inventory_covers_all_source_rows_and_keeps_review_findings_separate(baseline):
    rows, ledger = baseline
    report = audit_legacy_seed(rows, ledger)

    assert report["mode"] == "legacy_audit"
    assert report["source_rows"] == report["accounted_rows"] == report["pending_rows"] == 104
    assert {finding["severity"] for finding in report["findings"]} == {"review"}
    assert Counter(finding["code"] for finding in report["findings"]) == {
        "missing_provenance": 104,
        "empty_conversions": 40,
        "duplicate_code": 9,
        "unsupported_alternate_unit": 1,
    }
    names_by_key = {entry["legacy_key"]: entry["legacy_name"] for entry in ledger["entries"]}
    duplicate = next(
        finding for finding in report["findings"]
        if finding["code"] == "duplicate_code" and "3051-0" in finding["message"]
    )
    assert {names_by_key[key] for key in duplicate["legacy_keys"]} == {"Free T3", "Reverse T3"}
    unsupported = next(
        finding for finding in report["findings"]
        if finding["code"] == "unsupported_alternate_unit"
    )
    assert "10^3/uL" in unsupported["message"]
    assert "10^3/uL -> K/uL" in unsupported["message"]
    assert "K/uL -> 10^3/uL" in unsupported["message"]

    assert audit_legacy_seed(rows[::-1], {**ledger, "entries": ledger["entries"][::-1]}) == report


def test_legacy_inventory_detects_row_drift_and_invalid_disposition(baseline):
    rows, ledger = baseline
    rows[0]["aliases"].append("Drifted alias")
    ledger["entries"][1]["status"] = "mapped"
    report = audit_legacy_seed(rows, ledger)

    assert report["accounted_rows"] == 103
    assert {
        (finding["code"], tuple(finding["legacy_keys"]))
        for finding in report["findings"]
        if finding["severity"] == "error"
    } == {
        ("coverage_mismatch", ()),
        ("missing_legacy_row", ("legacy-001",)),
        ("invalid_disposition", ("legacy-002",)),
    }


def test_legacy_audit_output_formats(capsys):
    assert main([]) == 0
    assert "104/104 rows accounted for, 104 pending curation" in capsys.readouterr().out
    assert main(["--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "legacy_audit"
    assert report["accounted_rows"] == 104


def test_legacy_audit_returns_nonzero_for_failing_inventory(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("app.db.seed_audit.SEED_DIR", tmp_path)
    (tmp_path / "biomarkers.json").write_text("[]", encoding="utf-8")
    (tmp_path / "audit-ledger.json").write_text('{"entries": []}', encoding="utf-8")

    assert main(["--format", "json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["findings"][0]["code"] == "invalid_legacy_keys"
