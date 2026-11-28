from datetime import date
from unittest.mock import patch

import pytest

from app.db.models import Report, ReportResult


def create_report(db, user, file_path="/unused.pdf"):
    report = Report(
        filename="report.pdf",
        original_filename="report.pdf",
        file_path=file_path,
        report_name="Saved report",
        sample_date=date(2025, 1, 12),
        status="done",
        ocr_raw_text="Original extraction",
        tags="Saved tag",
        user_id=user.id,
    )
    db.add(report)
    db.flush()
    return report


def create_result(db, report, name):
    result = ReportResult(
        report_id=report.id,
        raw_name=name,
        value=92.0,
        unit="mg/dL",
        notes="Saved note",
        human_matched=True,
    )
    db.add(result)
    db.flush()
    return result


@pytest.mark.parametrize("owner", ["same user", "other user", "missing"])
@pytest.mark.parametrize("operation", ["edit", "delete", "note"])
def test_review_rejects_invalid_result_ids_atomically(
    client, test_db, create_user, auth_headers, owner, operation
):
    user = create_user()
    report = create_report(test_db, user)
    edited = create_result(test_db, report, "Edited result")
    deleted = create_result(test_db, report, "Deleted result")
    unrelated = None
    if owner != "missing":
        unrelated_owner = user if owner == "same user" else create_user(username="other")
        unrelated_report = create_report(test_db, unrelated_owner)
        unrelated = create_result(test_db, unrelated_report, "Unrelated result")
    test_db.commit()

    invalid_id = unrelated.id if unrelated is not None else 99999
    body = {
        "report_name": "Changed report",
        "sample_date": "2025-02-18",
        "tags": "Changed tag",
        "results": [{"id": edited.id, "value": 123.0, "unit": "mmol/L"}],
        "deleted_result_ids": [deleted.id],
        "result_notes": {str(edited.id): "Changed note"},
    }
    if operation == "edit":
        body["results"].append({"id": invalid_id, "value": 999.0, "unit": "mmol/L"})
    elif operation == "delete":
        body["deleted_result_ids"].append(invalid_id)
    else:
        body["result_notes"][str(invalid_id)] = "Unrelated note"

    response = client.put(
        f"/api/reports/{report.id}/review", json=body, headers=auth_headers(user)
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Review contains an invalid report result ID."
    test_db.refresh(report)
    assert (report.report_name, report.sample_date, report.tags) == (
        "Saved report",
        date(2025, 1, 12),
        "Saved tag",
    )
    for result in [edited, deleted] + ([unrelated] if unrelated is not None else []):
        test_db.refresh(result)
        assert (result.value, result.unit, result.notes) == (92.0, "mg/dL", "Saved note")


@pytest.mark.parametrize("operation", ["edit", "insert"])
def test_review_rejects_invalid_biomarker_ids_atomically(
    client, test_db, create_user, auth_headers, operation
):
    user = create_user()
    report = create_report(test_db, user)
    edited = create_result(test_db, report, "Edited result")
    test_db.commit()
    body = {
        "report_name": "Changed report",
        "results": [{"id": edited.id, "value": 123.0, "unit": "mmol/L"}],
    }
    if operation == "edit":
        body["results"][0]["biomarker_id"] = 99999
    else:
        body["new_results"] = [{"biomarker_id": 99999, "value": 123.0, "unit": "mmol/L"}]

    response = client.put(
        f"/api/reports/{report.id}/review", json=body, headers=auth_headers(user)
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Review contains an invalid biomarker ID."
    test_db.refresh(report)
    test_db.refresh(edited)
    assert report.report_name == "Saved report"
    assert (edited.value, edited.unit) == (92.0, "mg/dL")
    assert [result.id for result in report.results] == [edited.id]


def test_reprocess_preserves_reviewed_results(
    client, test_db, create_user, auth_headers, tmp_path
):
    user = create_user()
    other = create_user(username="other")
    original_file = tmp_path / "report.pdf"
    original_file.write_bytes(b"%PDF-1.4 fake")
    report = create_report(test_db, user, str(original_file))
    corrected = create_result(test_db, report, "Corrected result")
    test_db.commit()

    with patch("app.api.reports.run_pipeline") as pipeline:
        forbidden = client.post(
            f"/api/reports/{report.id}/reprocess", headers=auth_headers(other)
        )
        response = client.post(
            f"/api/reports/{report.id}/reprocess", headers=auth_headers(user)
        )

    assert forbidden.status_code == 404
    assert response.status_code == 409
    assert "temporarily unavailable" in response.json()["detail"]
    pipeline.assert_not_called()
    test_db.refresh(report)
    test_db.refresh(corrected)
    assert (report.status, report.ocr_raw_text) == ("done", "Original extraction")
    assert original_file.read_bytes() == b"%PDF-1.4 fake"
    assert (corrected.value, corrected.unit, corrected.notes, corrected.human_matched) == (
        92.0,
        "mg/dL",
        "Saved note",
        True,
    )
