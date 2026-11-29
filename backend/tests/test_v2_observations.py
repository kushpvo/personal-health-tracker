import json
import csv
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.exc import IntegrityError

from app.db.v2_base import create_v2_engine
from app.db.v2_documents import Document
from app.db.v2_observations import (
    ExtractionPage, ExtractionRun, Interpretation, MutationKey, Observation,
    PendingFileDeletion, ReportRevision, RevisionObservation,
)
from app.db.v2_schema import initialize_database
from app.services.v2_publication import InterpretationDraft, PublicationError, confirm_revision
from app.services.v2_results import export_csv, published_export


NOW = "2025-01-18T09:00:02Z"
CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "v2_contract.json").read_text())


@pytest.fixture
def database(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'observations.sqlite'}")
    try:
        initialize_database(engine)
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) "
                "VALUES (1, 'first', 'test', 'user', 1), (2, 'second', 'test', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)")
            db.execute(insert(Document).values(
                id=11, owner_id=1, subject_id=1, kind="file", uploaded_at=NOW,
                original_filename="synthetic-report.pdf", file_sha256="a" * 64,
                storage_key="first/file", media_type="application/pdf", file_bytes=12,
            ))
            db.execute(insert(Document).values(
                id=12, owner_id=1, subject_id=1, kind="manual", uploaded_at=NOW,
            ))
            db.execute(insert(Document).values(
                id=13, owner_id=2, subject_id=2, kind="file", uploaded_at=NOW,
                original_filename="synthetic-report.pdf", file_sha256="a" * 64,
                storage_key="second/file", media_type="application/pdf", file_bytes=12,
            ))
        yield engine
    finally:
        engine.dispose()


def add_run(db, id=21, **changes):
    fields = dict(
        id=id, owner_id=1, document_id=11, requested_at=NOW, started_at=NOW,
        finished_at=NOW, status="succeeded", parser_version="test", attempt_count=1,
    )
    db.execute(insert(ExtractionRun).values(**{**fields, **changes}))


def add_page(db, id=31, **changes):
    fields = dict(
        id=id, owner_id=1, document_id=11, run_id=21,
        **CONTRACT["extraction_page_response"],
    )
    db.execute(insert(ExtractionPage).values(**{**fields, **changes}))


def add_observation(db, id=101, **changes):
    raw = CONTRACT["extracted_draft_response"]["observations"][0]["raw"]
    fields = dict(
        id=id, owner_id=1, document_id=11, run_id=21, page_id=31, ordinal=1,
        raw=json.dumps(raw), created_at=NOW,
    )
    db.execute(insert(Observation).values(**{**fields, **changes}))


def add_revision(db, id=201, **changes):
    fixture = CONTRACT["extracted_draft_response"]
    fields = dict(
        id=id, owner_id=1, document_id=11, run_id=21, revision_number=1, status="draft",
        title=fixture["title"], report_date=json.dumps(fixture["report_date"]),
        collection_date=json.dumps(fixture["collection_date"]),
        collection_day=fixture["collection_date"]["value"],
        tags="[]", created_at=NOW, reason="test",
    )
    db.execute(insert(ReportRevision).values(**{**fields, **changes}))


def add_reviewed(db, id=501, **changes):
    fixture = CONTRACT["extracted_draft_response"]["observations"][0]
    fields = dict(
        id=id, owner_id=1, document_id=11, revision_id=201, observation_id=101,
        position=1, disposition="included", reviewed=json.dumps(fixture["reviewed"]),
    )
    db.execute(insert(RevisionObservation).values(**{**fields, **changes}))


def add_interpretation(db, **changes):
    fields = dict(
        owner_id=1, document_id=11, revision_id=201, revision_observation_id=501,
        status="unknown", reason="missing_interval", engine_version="test",
        collection_context="{}", interpreted_at=NOW,
    )
    db.execute(insert(Interpretation).values(**{**fields, **changes}))


def test_confirmation_replays_safely_and_preserves_previous_result_on_failure(database):
    def interpret(revision, observation):
        return InterpretationDraft("unknown", "missing_interval", "test", {})

    with database.begin() as db:
        add_run(db)
        add_page(db)
        add_observation(db)
        add_revision(db)
        add_reviewed(db)

    initial = dict(owner_id=1, actor_id=1, document_id=11, expected_draft_id=201,
                   expected_active_revision_id=None, reason="confirmed", key="first", interpret=interpret)
    assert confirm_revision(database, **initial) == 201
    assert confirm_revision(database, **initial) == 201
    with pytest.raises(PublicationError, match="idempotency_key_reused"):
        confirm_revision(database, **{**initial, "reason": "changed"})
    with pytest.raises(PublicationError, match="document_not_found"):
        confirm_revision(database, **{**initial, "owner_id": 2, "actor_id": 2})

    with database.begin() as db:
        add_revision(db, 202, revision_number=2, parent_revision_id=201, base_revision_id=201)
        add_reviewed(db, 502, revision_id=202)
        add_observation(db, 102, ordinal=2)
        add_reviewed(db, 503, revision_id=202, observation_id=102, position=2)

    def fail_second(revision, row):
        if row["observation_id"] == 102:
            raise RuntimeError("interpretation failed")
        return interpret(revision, row)

    replacement = {**initial, "expected_draft_id": 202, "expected_active_revision_id": 201, "key": "second"}
    with pytest.raises(RuntimeError, match="interpretation failed"):
        confirm_revision(database, **{**replacement, "interpret": fail_second})
    with database.connect() as db:
        assert db.execute(select(ReportRevision.status).order_by(ReportRevision.id)).scalars().all() == [
            "confirmed", "draft",
        ]
        assert db.execute(select(Interpretation.revision_id)).scalars().all() == [201]

    assert confirm_revision(database, **replacement) == 202
    with database.connect() as db:
        assert db.execute(select(ReportRevision.status).order_by(ReportRevision.id)).scalars().all() == [
            "superseded", "confirmed",
        ]
        assert db.execute(select(Interpretation.revision_id).order_by(Interpretation.id)).scalars().all() == [
            201, 202, 202,
        ]
        assert published_export(db, 2)["reports"] == []
        export = published_export(db, 1)
        assert [report["revision"]["id"] for report in export["reports"]] == [202]
        rows = list(csv.DictReader(StringIO(export_csv(export))))
        assert [row["observation_id"] for row in rows] == ["101", "102"]
        assert json.loads(rows[0]["source_evidence_json"]) == CONTRACT["extracted_draft_response"]["observations"][0]["raw"]


def test_extraction_visibility_scope_and_state(database):
    with database.begin() as db:
        add_run(db, status="running", finished_at=None, lease_token="first", lease_expires_at=NOW)
        add_run(db, 22, owner_id=2, document_id=13)
        add_page(db)
        add_page(db, 32, owner_id=2, document_id=13, run_id=22)

        with pytest.raises(IntegrityError):
            add_run(db, 23, status="running", finished_at=None)
        with pytest.raises(IntegrityError):
            add_run(db, 23, status="queued", started_at=None, finished_at=None, attempt_count=0)

        add_observation(db)
        add_observation(db, 102, ordinal=2)
        rows = db.execute(select(Observation.id, Observation.raw).order_by(Observation.id)).all()
        assert [row.id for row in rows] == [101, 102]
        assert rows[0].raw == rows[1].raw
        assert json.loads(rows[0].raw)["value_text"] == "5.00000000000000000001"
        assert json.loads(rows[0].raw)["comparator_text"] == "<"

    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        with database.begin() as db:
            add_observation(db, 103, ordinal=3, page_id=32)

    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        with database.begin() as db:
            add_page(db, 33, run_id=22, page_number=2)

    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        with database.begin() as db:
            add_run(db, 24, owner_id=2, document_id=11)


def test_revisions_enforce_scope_single_publication_and_history(database):
    with database.begin() as db:
        add_run(db)
        add_run(db, 22)
        add_page(db)
        add_page(db, 32, run_id=22)
        add_observation(db)
        add_observation(db, 102, run_id=22, page_id=32)
        add_observation(
            db, 103, document_id=12, run_id=None, page_id=None, ordinal=None, raw=None,
        )
        add_revision(db)
        add_reviewed(db)

        with pytest.raises(IntegrityError, match="share scope and extraction run"):
            add_reviewed(db, 502, observation_id=102, position=2)
        with pytest.raises(IntegrityError, match="share scope and extraction run"):
            add_reviewed(db, 502, observation_id=103, position=2)
        with pytest.raises(IntegrityError):
            add_revision(db, 202, revision_number=2)
        with pytest.raises(IntegrityError):
            add_revision(db, 202, revision_number=2, collection_day="2025-01-19")

        db.exec_driver_sql(
            "UPDATE report_revisions SET status = 'confirmed', confirmed_at = ?, "
            "confirmation_reason = 'test' WHERE id = 201", (NOW,),
        )
        add_revision(db, 202, revision_number=2, base_revision_id=201, parent_revision_id=201)
        with pytest.raises(IntegrityError):
            db.exec_driver_sql(
                "UPDATE report_revisions SET status = 'confirmed', confirmed_at = ?, "
                "confirmation_reason = 'test' WHERE id = 202", (NOW,),
            )
        with pytest.raises(IntegrityError, match="Unsupported report revision transition"):
            db.exec_driver_sql(
                "UPDATE report_revisions SET status = 'rejected', confirmed_at = NULL, "
                "confirmation_reason = NULL, closed_at = ?, close_reason = 'test' WHERE id = 201", (NOW,),
            )

        with pytest.raises(IntegrityError, match="immutable"):
            db.exec_driver_sql("UPDATE observations SET raw = '{}' WHERE id = 101")
        with pytest.raises(IntegrityError, match="immutable"):
            db.exec_driver_sql("UPDATE report_revisions SET title = 'changed' WHERE id = 201")
        with pytest.raises(IntegrityError, match="enclosing document"):
            db.exec_driver_sql("DELETE FROM report_revisions WHERE id = 202")


def test_interpretations_and_file_deletion_cascade_with_document(database):
    with database.begin() as db:
        add_run(db)
        add_page(db)
        add_observation(db)
        add_observation(db, 102, ordinal=2)
        add_revision(db)
        add_reviewed(db)
        add_reviewed(
            db, 502, observation_id=102, position=2, disposition="excluded",
            exclusion_reason="Duplicate report line reviewed by owner",
        )

        with pytest.raises(IntegrityError, match="requires an included"):
            add_interpretation(db, revision_observation_id=502)
        with pytest.raises(IntegrityError, match="requires an included"):
            add_interpretation(db, owner_id=2, document_id=13)
        add_interpretation(db)
        with pytest.raises(IntegrityError):
            add_interpretation(db)

        db.exec_driver_sql(
            "UPDATE report_revisions SET status = 'confirmed', confirmed_at = ?, "
            "confirmation_reason = 'test', confirmed_by_user_id = 2 WHERE id = 201", (NOW,),
        )
        with pytest.raises(IntegrityError, match="share scope and extraction run"):
            add_reviewed(db, 503, position=3)
        with pytest.raises(IntegrityError, match="written once"):
            db.exec_driver_sql("UPDATE revision_observations SET normalization = '{}' WHERE id = 501")
        add_run(db, 22, base_revision_id=201)
        add_revision(db, 202, revision_number=2, run_id=22, parent_revision_id=201, base_revision_id=201)
        db.execute(insert(MutationKey).values(
            owner_id=1, document_id=11, operation="confirm", key="key", request_hash="a" * 64,
            response_json="{}", response_status=200, created_at=NOW,
        ))
        assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []

        db.exec_driver_sql("DELETE FROM users WHERE id = 2")
        assert db.exec_driver_sql(
            "SELECT confirmed_by_user_id FROM report_revisions WHERE id = 201"
        ).scalar_one() is None
        db.exec_driver_sql("DELETE FROM documents WHERE id = 11")
        db.exec_driver_sql("DELETE FROM documents WHERE id = 12")

        for table in (
            ExtractionRun, ExtractionPage, Observation, ReportRevision, RevisionObservation,
            Interpretation, MutationKey,
        ):
            assert db.execute(select(table.id)).scalars().all() == []
        assert db.execute(
            select(PendingFileDeletion.storage_key).order_by(PendingFileDeletion.storage_key)
        ).scalars().all() == ["first/file", "second/file"]
        assert db.execute(text("PRAGMA foreign_key_check")).all() == []
