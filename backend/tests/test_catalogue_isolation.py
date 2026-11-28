from datetime import datetime

import pytest

from app.db.models import Biomarker, Report, ReportResult, UnknownBiomarker
from app.services.pipeline import _match_biomarker


@pytest.fixture
def marker(test_db):
    biomarker = Biomarker(
        name="Synthetic test",
        aliases=["synthetic test alias"],
        default_unit="g/L",
        alternate_units=["g/dL"],
        unit_conversions={"g/L": {"g/dL": 0.1}, "g/dL": {"g/L": 10}},
        optimal_min=140,
        optimal_max=160,
        sufficient_min=130,
        sufficient_max=170,
    )
    test_db.add(biomarker)
    test_db.commit()
    return biomarker


def test_unknown_resolution_is_scoped_to_owned_unresolved_rows(
    client, test_db, create_user, auth_headers, marker
):
    alice = create_user(username="alice")
    bob = create_user(username="bob")
    report_a = Report(
        filename="alice.pdf",
        original_filename="alice.pdf",
        file_path="/tmp/alice.pdf",
        user_id=alice.id,
        uploaded_at=datetime(2025, 1, 1),
        status="done",
    )
    report_b = Report(
        filename="bob.pdf",
        original_filename="bob.pdf",
        file_path="/tmp/bob.pdf",
        user_id=bob.id,
        uploaded_at=datetime(2025, 1, 2),
        status="done",
    )
    shared_name = "Unrecognized synthetic test"
    private_name = "Bob's unrecognized synthetic test"
    legacy_date = datetime(2024, 12, 30)
    legacy_marker = Biomarker(name="Legacy synthetic test")
    test_db.add(legacy_marker)
    test_db.flush()

    shared = UnknownBiomarker(
        raw_name=shared_name,
        raw_unit="catalogue unit",
        times_seen=23,
        first_seen_at=legacy_date,
        last_seen_at=legacy_date,
        resolved_biomarker_id=legacy_marker.id,
    )
    private = UnknownBiomarker(
        raw_name=private_name,
        raw_unit="g/dL",
        first_seen_at=legacy_date,
        last_seen_at=legacy_date,
    )
    test_db.add_all([report_a, report_b, shared, private])
    test_db.flush()

    alice_rows = [
        ReportResult(
            report_id=report_a.id,
            raw_name=shared_name,
            value=value,
            unit="g/L",
            is_flagged_unknown=True,
        )
        for value in [140, 150]
    ]
    bob_rows = [
        ReportResult(
            report_id=report_b.id,
            raw_name=name,
            value=14,
            unit="g/dL",
            is_flagged_unknown=True,
        )
        for name in [shared_name, private_name]
    ]
    test_db.add_all(alice_rows + bob_rows)
    test_db.commit()

    alice_headers = auth_headers(alice)
    bob_headers = auth_headers(bob)
    listed = client.get("/api/unknowns", headers=alice_headers)
    assert listed.status_code == 200
    assert listed.json() == [
        {
            "id": shared.id,
            "raw_name": shared_name,
            "raw_unit": "g/L",
            "times_seen": 2,
            "first_seen_at": "2025-01-01T00:00:00",
            "last_seen_at": "2025-01-01T00:00:00",
            "resolved_biomarker_id": None,
        }
    ]
    bob_before = client.get("/api/unknowns", headers=bob_headers).json()
    assert {item["id"] for item in bob_before} == {shared.id, private.id}
    request_body = {"biomarker_id": marker.id}

    denied = client.patch(
        f"/api/unknowns/{private.id}/resolve", json=request_body, headers=alice_headers
    )
    assert denied.status_code == 404
    assert _match_biomarker(shared_name, test_db) is None

    resolved = client.patch(
        f"/api/unknowns/{shared.id}/resolve", json=request_body, headers=alice_headers
    )
    assert resolved.status_code == 200
    assert resolved.json()["resolved_biomarker_id"] == marker.id
    assert client.get("/api/unknowns", headers=alice_headers).json() == []
    assert client.get("/api/unknowns", headers=bob_headers).json() == bob_before

    repeat = client.patch(
        f"/api/unknowns/{shared.id}/resolve", json=request_body, headers=alice_headers
    )
    assert repeat.status_code == 404

    test_db.expire_all()
    assert shared.resolved_biomarker_id == legacy_marker.id
    assert private.resolved_biomarker_id is None
    assert marker.aliases == ["synthetic test alias"]
    assert _match_biomarker(shared_name, test_db) is None
    assert _match_biomarker(private_name, test_db) is None
    for result in alice_rows:
        assert result.biomarker_id == marker.id
        assert result.human_matched is True
        assert result.is_flagged_unknown is False
        assert result.unit == "g/L"
    for result in bob_rows:
        assert result.biomarker_id is None
        assert result.human_matched is False
        assert result.is_flagged_unknown is True


@pytest.mark.parametrize("role", ["user", "admin"])
def test_default_unit_mutation_is_disabled(
    client, create_user, auth_headers, marker, role
):
    requester = create_user(username="requester", role=role)
    observer = create_user(username="observer")
    path = f"/api/biomarkers/{marker.id}"
    before = client.get(path, headers=auth_headers(observer))
    assert before.status_code == 200
    assert before.json()["biomarker"]["default_unit"] == "g/L"

    response = client.patch(
        f"{path}/default-unit",
        json={"unit": "g/dL"},
        headers=auth_headers(requester),
    )
    assert response.status_code == 403
    assert client.get(path, headers=auth_headers(observer)).json() == before.json()
