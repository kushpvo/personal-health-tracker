"""Exercise the staged services before the v2 HTTP routes are enabled."""

import csv
from io import BytesIO, StringIO
import json
import shutil

import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import select

from app.db.v2_base import create_v2_engine
from app.db.v2_observations import ReportRevision, RevisionObservation
from app.db.v2_schema import initialize_database
from app.services.v2_ingest import IngestLimits, process_next_run
from app.services.v2_jobs import JobConflict, queue_run, write_transaction
from app.services.v2_publication import PublicationError, confirm_revision
from app.services.v2_results import export_csv, published_export
from app.services.v2_review import save_draft
from app.services.v2_upload import store_document


_LIMITS = IngestLimits(max_bytes=100_000, max_pages=2, max_pixels_per_page=2_000_000)
_SOURCE_VALUE = "5.00000000000000000001"
_CORRECTION = "8.00000000000000000001"
_TS = "2025-04-09T00:00:00Z"


def _document_bytes():
    stream = BytesIO()
    pdf = canvas.Canvas(stream)
    pdf.drawString(40, 760, "Laboratory: Fictional Laboratory")
    pdf.drawString(40, 745, "Collection Date: 03/04/2025")
    pdf.drawString(40, 730, "Report Date: 2025-04-09")
    for y in (690, 670):
        pdf.drawString(40, y, "Fictional marker")
        pdf.drawString(200, y, f"<{_SOURCE_VALUE}")
        pdf.drawString(360, y, "custom")
        pdf.drawString(420, y, "3-7")
        pdf.drawString(480, y, "H")
    pdf.save()
    stream.seek(0)
    return stream


@pytest.fixture
def journey_engine(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'journey.sqlite'}")
    try:
        initialize_database(engine)
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'first', 'fixture', 'user', 1), (2, 'second', 'fixture', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (owner_id) VALUES (1), (2)")
            db.exec_driver_sql(
                "INSERT INTO sources (id, key, citation, publisher) VALUES "
                "(1, 'fictional', 'Synthetic unit for testing', 'Fixture')"
            )
            db.exec_driver_sql(
                "INSERT INTO source_releases (id, source_id, upstream_version, retrieved_at, sha256, license) "
                "VALUES (1, 1, '1', ?, ?, 'Fixture only')", (_TS, "a" * 64),
            )
            db.exec_driver_sql(
                "INSERT INTO seed_releases (id, key, manifest_sha256, imported_at, importer_version, validator_version, "
                "reviewer, change_notes) VALUES (1, 'fixture', ?, ?, '1', '1', 'Fixture', 'Synthetic')", ("b" * 64, _TS),
            )
            db.exec_driver_sql(
                "INSERT INTO units (id, ucum_code, display_label, source_release_id, source_locator, seed_release_id, "
                "review_state, reviewer, reviewed_at) VALUES (1, '1', '1', 1, 'Synthetic unit', 1, 'approved', 'Fixture', ?)",
                (_TS,),
            )
        yield engine
    finally:
        engine.dispose()


def _review_payload(engine, draft_id, *, replacement=False):
    revision = ReportRevision.__table__
    rows = RevisionObservation.__table__
    with engine.connect() as db:
        draft = db.execute(select(revision).where(revision.c.id == draft_id)).mappings().one()
        candidates = db.execute(select(rows).where(rows.c.revision_id == draft_id).order_by(rows.c.position)).mappings().all()
    assert len(candidates) == 2
    edits = []
    for row in candidates:
        reviewed = json.loads(row["reviewed"])
        reviewed.pop("match")
        reviewed["unit_id"] = 1
        reviewed["reported_interval"]["unit_id"] = 1
        first = row["position"] == 1
        if replacement and first:
            reviewed["value"].update(decimal=_CORRECTION, comparator="=")
        edits.append({
            "observation_id": row["observation_id"], "position": row["position"],
            "disposition": "included" if first else "excluded",
            "exclusion_reason": None if first else "Repeated fictional print line",
            "concept_id": None, "concept_code_id": None, "reviewed": reviewed,
        })
    return dict(
        expected_draft_id=draft_id, title=draft["title"], lab=draft["lab"],
        report_date=json.loads(draft["report_date"]),
        collection_date=dict(value="2025-03-04", precision="day"), tags=[],
        observations=edits, reason="Reviewed synthetic source evidence",
    )


@pytest.mark.skipif(
    not (shutil.which("pdftotext") and shutil.which("pdfinfo")),
    reason="Poppler tools are required for the real PDF extraction path",
)
def test_synthetic_report_journey(journey_engine, tmp_path):
    engine = journey_engine
    storage = tmp_path / "storage"
    receipt = store_document(
        engine, owner_id=1, source=_document_bytes(), filename="fictional.pdf", storage_dir=storage,
        key="upload", parser_version="fixture", max_bytes=_LIMITS.max_bytes, max_pages=_LIMITS.max_pages,
        max_pixels_per_page=_LIMITS.max_pixels_per_page,
    )
    assert receipt.status_code == 201
    owner = dict(owner_id=1, actor_id=1, document_id=receipt.document_id)

    def process():
        outcome = process_next_run(
            engine, storage_root=storage, staging_dir=tmp_path / "worker", limits=_LIMITS,
        )
        assert outcome.status == "succeeded"
        return outcome.draft_id

    first_draft_id = process()
    with engine.connect() as db:
        assert published_export(db, 1)["reports"] == []
    first_id = save_draft(engine, **owner, payload=_review_payload(engine, first_draft_id), key="edit")
    first_confirmation = dict(
        expected_draft_id=first_id, expected_active_revision_id=None, reason="Fictional review", key="confirm",
    )
    with pytest.raises(PublicationError, match="document_not_found"):
        confirm_revision(engine, **dict(owner, owner_id=2, actor_id=2), **first_confirmation)
    assert confirm_revision(engine, **owner, **first_confirmation) == first_id
    with engine.connect() as db:
        before = json.loads(json.dumps(published_export(db, 1)))
        assert published_export(db, 2, document_id=receipt.document_id)["reports"] == []
    report, = before["reports"]
    first, = report["revision"]["observations"]
    assert report["revision"]["collection_date"]["value"] == "2025-03-04"
    assert first["raw"]["value_text"] == first["reviewed"]["value"]["decimal"] == _SOURCE_VALUE
    assert first["interpretation"]["reason"] == "censored_overlap"
    csv_row, = csv.DictReader(StringIO(export_csv(before)))
    assert (csv_row["reviewed_value"], csv_row["comparator"], csv_row["reported_flag"]) == (_SOURCE_VALUE, "<", "H")
    assert csv_row["normalized_value"] == _SOURCE_VALUE
    assert json.loads(csv_row["normalization_json"]) == first["normalization"]
    assert json.loads(csv_row["interpretation_json"]) == first["interpretation"]

    with write_transaction(engine) as db:
        with pytest.raises(JobConflict, match="report_not_found"):
            queue_run(db, owner_id=2, document_id=receipt.document_id, parser_version="fixture")
        queue_run(db, owner_id=1, document_id=receipt.document_id, parser_version="fixture")
        assert published_export(db, 1) == before
    replacement_draft_id = process()
    replacement_id = save_draft(
        engine, **owner, payload=_review_payload(engine, replacement_draft_id, replacement=True), key="replacement-edit",
    )
    with engine.connect() as db:
        assert published_export(db, 1) == before
    assert confirm_revision(
        engine, **owner, expected_draft_id=replacement_id, expected_active_revision_id=first_id,
        reason="Fictional replacement", key="replacement-confirm",
    ) == replacement_id
    with engine.connect() as db:
        replacement, = published_export(db, 1)["reports"]
        assert published_export(db, 2)["reports"] == []
        assert db.scalar(select(ReportRevision.status).where(ReportRevision.id == first_id)) == "superseded"
    current, = replacement["revision"]["observations"]
    assert replacement["report"]["active_revision_id"] == replacement_id
    assert current["raw"]["value_text"] == _SOURCE_VALUE
    assert current["reviewed"]["value"]["decimal"] == _CORRECTION
    assert current["interpretation"]["status"] == "above"
