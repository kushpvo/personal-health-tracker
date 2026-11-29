import csv
from hashlib import sha256
from io import StringIO
import json

from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
import pytest

from app.api.v2_reads import create_v2_reads_router
from app.db.v2_base import create_v2_engine
from app.db.v2_schema import initialize_database
from app.services.v2_publication import confirm_revision


_NOW = "2025-02-01T00:00:00Z"
_OWNED_BYTES = b"Fictional first file"
_OTHER_BYTES = b"Another fictional file"
_DECIMAL = "5.00000000000000000001"
_ROUTE = "/api/v2"


@pytest.fixture
def staged(tmp_path):
    storage = tmp_path / "storage"
    (storage / "reports").mkdir(parents=True)
    (storage / "reports" / "first").write_bytes(_OWNED_BYTES)
    (storage / "reports" / "second").write_bytes(_OTHER_BYTES)
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'reads.sqlite'}")
    initialize_database(engine)
    with engine.begin() as db:
        db.exec_driver_sql(
            "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
            "(1, 'first', 'fixture', 'user', 1), (2, 'second', 'fixture', 'user', 1)"
        )
        db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)")
        for document, owner, key, filename, contents in (
            (1, 1, "reports/first", "fictional results.pdf", _OWNED_BYTES),
            (2, 2, "reports/second", "another.pdf", _OTHER_BYTES),
            (3, 1, "reports/missing", "missing.pdf", b"fictional missing file"),
        ):
            db.exec_driver_sql(
                "INSERT INTO documents (id, owner_id, subject_id, kind, original_filename, file_sha256, "
                "storage_key, media_type, file_bytes, uploaded_at) VALUES (?, ?, ?, 'file', ?, ?, ?, 'application/pdf', ?, ?)",
                (document, owner, owner, filename, sha256(contents).hexdigest(), key, len(contents), _NOW),
            )
        db.exec_driver_sql(
            "INSERT INTO documents (id, owner_id, subject_id, kind, uploaded_at) VALUES (4, 1, 1, 'manual', ?)",
            (_NOW,),
        )
        for document, owner, title in (
            (1, 1, "First published synthetic report"), (2, 2, "Second published synthetic report"),
            (4, 1, "Private draft"),
        ):
            db.exec_driver_sql(
                "INSERT INTO report_revisions (id, owner_id, document_id, revision_number, status, title, report_date, "
                "collection_date, tags, created_at, reason) VALUES (?, ?, ?, 1, 'draft', ?, ?, ?, '[]', ?, 'fixture')",
                (document, owner, document, title, '{"value":null,"precision":"unknown"}',
                 '{"value":null,"precision":"unknown"}', _NOW),
            )
            db.exec_driver_sql(
                "INSERT INTO observations (id, owner_id, document_id, created_at) VALUES (?, ?, ?, ?)",
                (document, owner, document, _NOW),
            )
            reviewed = {
                "label": title,
                "value": {"kind": "numeric", "decimal": _DECIMAL, "comparator": "=", "text": None},
                "reported_interval": {"state": "absent"},
            }
            db.exec_driver_sql(
                "INSERT INTO revision_observations (owner_id, document_id, revision_id, observation_id, position, "
                "disposition, reviewed) VALUES (?, ?, ?, ?, 1, 'included', ?)",
                (owner, document, document, document, json.dumps(reviewed)),
            )
    for owner in (1, 2):
        confirm_revision(
            engine, owner_id=owner, actor_id=owner, document_id=owner, expected_draft_id=owner,
            expected_active_revision_id=None, reason="Fictional review", key="confirm",
        )

    def effective_owner(test_owner: int = Header(alias="X-Test-Owner")) -> int:
        return test_owner

    app = FastAPI()
    app.include_router(create_v2_reads_router(engine=engine, storage_root=storage, effective_owner=effective_owner))
    try:
        with TestClient(app) as client:
            yield client, storage, engine
    finally:
        engine.dispose()


def _request(client, path, owner=1):
    return client.get(_ROUTE + path, headers={"X-Test-Owner": str(owner)})


def test_published_and_csv_json_exports_only_show_effective_owner(staged):
    client, _, _ = staged
    published = _request(client, "/reports/1/published")
    assert published.status_code == 200
    assert published.headers["cache-control"] == "private, no-store"
    assert published.json()["id"] == 1
    result, = published.json()["observations"]
    assert result["reviewed"]["value"]["decimal"] == _DECIMAL
    assert result["interpretation"]["reason"] == "unmapped_concept"

    export = _request(client, "/exports/observations?format=json").json()
    assert export["schema_version"] == 2
    report, = export["reports"]
    assert report["revision"] == published.json()
    assert report["report"]["draft_revision_id"] is None
    csv_response = _request(client, "/exports/observations?format=csv")
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.headers["content-disposition"] == 'attachment; filename="observations.csv"'
    csv_row, = csv.DictReader(StringIO(csv_response.text))
    assert csv_row["report_id"] == "1" and csv_row["reviewed_value"] == _DECIMAL

    other = _request(client, "/exports/observations", owner=2).json()
    assert [report["report"]["id"] for report in other["reports"]] == [2]
    assert _request(client, "/exports/observations?format=html").status_code == 422
    assert _request(client, "/exports/observations", owner=999).json()["reports"] == []


def test_missing_unpublished_and_inaccessible_resources_have_same_response(staged):
    client, _, _ = staged
    for path in (
        "/reports/2/published", "/reports/3/published", "/reports/4/published", "/reports/999/published",
        "/reports/2/download", "/reports/3/download", "/reports/4/download", "/reports/999/download",
    ):
        response = _request(client, path)
        assert response.status_code == 404
        assert response.json() == {"error": {"code": "report_not_found", "message": "Report not found.", "fields": []}}


def test_original_file_is_streamed_with_private_attachment_headers(staged):
    client, _, _ = staged
    response = _request(client, "/reports/1/download")
    assert response.status_code == 200
    assert response.content == _OWNED_BYTES
    assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''fictional%20results.pdf"
    assert int(response.headers["content-length"]) == len(_OWNED_BYTES)
    assert response.headers["cache-control"] == "private, no-store"
    assert "storage" not in str(response.headers) and "reports/first" not in str(response.headers)
    assert _request(client, "/reports/2/download", owner=2).content == _OTHER_BYTES


def test_download_rejects_symlink_and_traversal_even_for_owner(staged, tmp_path):
    client, storage, engine = staged
    original = storage / "reports" / "first"
    original.unlink()
    original.symlink_to(storage / "reports" / "second")
    with engine.begin() as db:
        db.exec_driver_sql("UPDATE documents SET file_bytes = ? WHERE id = 1", (len(_OTHER_BYTES),))
    assert _request(client, "/reports/1/download").status_code == 404

    outside = tmp_path / "outside"
    outside.write_bytes(_OWNED_BYTES)
    with engine.begin() as db:
        db.exec_driver_sql(
            "UPDATE documents SET storage_key = '../outside', file_bytes = ? WHERE id = 1", (len(_OWNED_BYTES),),
        )
    assert _request(client, "/reports/1/download").status_code == 404
