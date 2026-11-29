from io import BytesIO
import json
import shutil

import pytest
from reportlab.pdfgen import canvas
from sqlalchemy import select

from app.db.v2_base import create_v2_engine
from app.db.v2_documents import Document
from app.db.v2_observations import ExtractionPage, ExtractionRun, Observation, ReportRevision, RevisionObservation
from app.db.v2_schema import initialize_database
from app.services.v2_ingest import IngestLimits, _canonical_literal, process_next_run
from app.services.v2_jobs import queue_run, write_transaction
from app.services.v2_publication import InterpretationDraft, confirm_revision
from app.services.v2_results import published_export
from app.services.v2_upload import store_document


_LIMITS = IngestLimits(max_bytes=250_000, max_pages=4, max_pixels_per_page=2_000_000)
_NEEDS_POPPLER = pytest.mark.skipif(
    not (shutil.which("pdftotext") and shutil.which("pdfinfo")),
    reason="Poppler tools are required for worker integration",
)


@pytest.fixture
def database(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'ingest.sqlite'}")
    try:
        initialize_database(engine)
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'first', 'test', 'user', 1), (2, 'second', 'test', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (owner_id) VALUES (1), (2)")
        yield engine
    finally:
        engine.dispose()


def _store(database, tmp_path, *, extra=False):
    source = BytesIO()
    pdf = canvas.Canvas(source)
    pdf.drawString(40, 760, "Laboratory: Fictional Laboratory")
    pdf.drawString(40, 745, "Collection Date: 03/04/2025")
    pdf.drawString(40, 730, "Report Date: 2025-04-09")
    for y in (690, 670):
        pdf.drawString(40, y, "Fictional marker")
        pdf.drawString(200, y, "<5.00000000000000000001")
        pdf.drawString(360, y, "custom")
        pdf.drawString(420, y, "3-7")
        pdf.drawString(480, y, "H")
    if extra:
        pdf.drawString(40, 650, "Fictional screen")
        pdf.drawString(200, 650, "Not Detected")
        pdf.drawString(40, 630, "Ambiguous punctuation")
        pdf.drawString(200, 630, "1,234")
        pdf.drawString(360, 630, "custom")
        pdf.drawString(420, 630, "See note")
    pdf.save()
    source.seek(0)
    receipt = store_document(
        database, owner_id=1, source=source, filename="fictional-result.pdf",
        storage_dir=tmp_path / "storage", key="first-upload", parser_version="synthetic-1",
        max_bytes=_LIMITS.max_bytes, max_pages=_LIMITS.max_pages,
        max_pixels_per_page=_LIMITS.max_pixels_per_page,
    )
    return receipt.document_id


def _process(database, tmp_path):
    return process_next_run(
        database, storage_root=tmp_path / "storage", staging_dir=tmp_path / "worker-staging", limits=_LIMITS,
    )


@_NEEDS_POPPLER
def test_worker_creates_owner_scoped_draft_with_exact_source_evidence(database, tmp_path):
    document = _store(database, tmp_path, extra=True)
    outcome = _process(database, tmp_path)

    assert outcome.status == "succeeded"
    assert not list((tmp_path / "worker-staging").iterdir())
    assert _process(database, tmp_path) is None
    with database.connect() as db:
        run = db.execute(select(ExtractionRun.__table__)).mappings().one()
        assert (run["id"], run["status"], run["attempt_count"]) == (outcome.run_id, "succeeded", 1)
        assert run["lease_token"] is None
        candidate, = json.loads(run["metadata"])["collection_date"]["candidates"]
        assert candidate["possible_values"] == ["2025-03-04", "2025-04-03"]

        page = db.execute(select(ExtractionPage.__table__)).mappings().one()
        assert (page["owner_id"], page["document_id"], page["run_id"], page["page_number"]) == (
            1, document, outcome.run_id, 1,
        )
        assert page["text_strategy"] == "embedded"

        draft = db.execute(select(ReportRevision.__table__)).mappings().one()
        assert (draft["id"], draft["status"], draft["lab"], draft["collection_day"]) == (
            outcome.draft_id, "draft", "Fictional Laboratory", None,
        )
        assert json.loads(draft["collection_date"]) == {
            "value": None, "precision": "unknown", "origin": "extracted",
            "raw_text": "03/04/2025", "evidence_id": page["id"],
        }
        assert json.loads(draft["report_date"])["value"] == "2025-04-09"

        original = db.execute(select(Observation.__table__).order_by(Observation.ordinal)).mappings().all()
        reviewed = db.execute(select(RevisionObservation.__table__).order_by(RevisionObservation.position)).mappings().all()
        assert [item["ordinal"] for item in original] == [1, 2, 3, 4]
        assert [item["observation_id"] for item in reviewed] == [item["id"] for item in original]
        assert all(item["page_id"] == page["id"] and item["owner_id"] == 1 for item in original)
        raw = json.loads(original[0]["raw"])
        repeated = json.loads(original[1]["raw"])
        assert (raw["value_text"], raw["unit_text"], raw["interval_text"], raw["flag_text"]) == (
            "5.00000000000000000001", "custom", "3-7", "H",
        )
        assert raw["source_line"] == page["page_text"].splitlines()[raw["line_start"] - 1]
        assert raw["line_start"] < repeated["line_start"]
        assert all(item["concept_id"] is None for item in reviewed)

        first, repeat, qualitative, unclear = [json.loads(item["reviewed"]) for item in reviewed]
        assert first == repeat
        assert first["value"] == {
            "kind": "numeric", "decimal": "5.00000000000000000001", "comparator": "<", "text": None,
        }
        assert first["unit_id"] is None and first["match"] is None
        assert first["reported_interval"] == {
            "state": "parsed", "text": "3-7", "unit_id": None,
            "bounds": {"lower": "3", "upper": "7", "lower_inclusive": True, "upper_inclusive": True},
        }
        assert qualitative["value"]["kind"] == "qualitative"
        assert qualitative["value"]["text"] == "Not Detected"
        assert unclear["value"]["kind"] == "unparsed"
        assert unclear["value"]["text"] == "1,234"
        assert unclear["reported_interval"]["state"] == "unparsed"
        assert unclear["reported_interval"]["text"] == "See note"
        assert published_export(db, 1)["reports"] == []
        assert published_export(db, 2)["reports"] == []


@_NEEDS_POPPLER
def test_failed_replacement_rolls_back_partial_evidence_and_preserves_publication(database, tmp_path):
    document = _store(database, tmp_path)
    first = _process(database, tmp_path)

    def interpret(_draft, _observation):
        return InterpretationDraft("indeterminate", "unit_unknown", "synthetic-1", {})

    published_id = confirm_revision(
        database, owner_id=1, actor_id=1, document_id=document, expected_draft_id=first.draft_id,
        expected_active_revision_id=None, reason="synthetic review", key="confirm", interpret=interpret,
    )
    with write_transaction(database) as db:
        published_before = published_export(db, 1)
        failed_run = queue_run(db, owner_id=1, document_id=document, parser_version="synthetic-1")
        db.exec_driver_sql(
            "CREATE TRIGGER synthetic_failure BEFORE INSERT ON revision_observations "
            "WHEN NEW.position = 2 BEGIN SELECT RAISE(ABORT, 'redacted report content'); END"
        )

    failed = _process(database, tmp_path)

    assert (failed.run_id, failed.status, failed.draft_id) == (failed_run, "failed", None)
    assert not list((tmp_path / "worker-staging").iterdir())
    with write_transaction(database) as db:
        run = db.execute(select(ExtractionRun.__table__).where(ExtractionRun.id == failed_run)).mappings().one()
        assert run["status"] == "failed"
        assert run["error_code"] == "extraction_failed"
        assert run["base_revision_id"] == published_id
        for model in (ExtractionPage, Observation, ReportRevision):
            assert db.execute(select(model.id).where(model.run_id == failed_run)).all() == []
        assert published_export(db, 1) == published_before
        db.exec_driver_sql("DROP TRIGGER synthetic_failure")
        retry_run = queue_run(db, owner_id=1, document_id=document, parser_version="synthetic-1")

    retry = _process(database, tmp_path)
    assert (retry.run_id, retry.status) == (retry_run, "succeeded")
    with database.connect() as db:
        draft = db.execute(select(ReportRevision.__table__).where(ReportRevision.id == retry.draft_id)).mappings().one()
        assert (draft["parent_revision_id"], draft["base_revision_id"], draft["status"]) == (
            published_id, published_id, "draft",
        )
        assert published_export(db, 1) == published_before


@_NEEDS_POPPLER
def test_worker_refuses_modified_stored_document(database, tmp_path):
    document = _store(database, tmp_path)
    with database.connect() as db:
        key = db.execute(select(Document.storage_key).where(Document.id == document)).scalar_one()
    with (tmp_path / "storage" / key).open("ab") as stored:
        stored.write(b"modified")
    result = _process(database, tmp_path)

    assert result.status == "failed"
    with database.connect() as db:
        assert db.execute(select(ExtractionRun.error_code)).scalar_one() == "invalid_evidence"
        assert db.execute(select(ExtractionPage.id)).all() == []
        assert db.execute(select(ReportRevision.id)).all() == []


@pytest.mark.parametrize(("literal", "canonical"), [
    ("0003.1400", "3.14"),
    ("1.230E−4", "0.000123"),
    ("-0.00e20", "0"),
    ("1e127", "1" + "0" * 127),
    ("1e-128", "0." + "0" * 127 + "1"),
    ("1e-129", None),
    ("1e100000000", None),
    ("1,234", None),
    ("1.2e-1.3", None),
])
def test_canonicalization_never_infers_locale_or_expands_unbounded_exponents(literal, canonical):
    assert _canonical_literal(literal) == canonical
