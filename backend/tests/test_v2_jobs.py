from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import insert, select, text

from app.db.v2_base import create_v2_engine
from app.db.v2_observations import ExtractionPage, ExtractionRun, ReportRevision
from app.db.v2_schema import initialize_database
from app.services.v2_jobs import JobConflict, claim_run, complete_run, fail_run, queue_run, write_transaction


_NOW = datetime(2025, 1, 2, 13, 30, 15, 500000, tzinfo=timezone.utc)
_NOW_TEXT = "2025-01-02T13:30:15.500000Z"
_RUN = ExtractionRun.__table__
_REVISION = ReportRevision.__table__
_PAGE = ExtractionPage.__table__


def _clock(seconds=0):
    return lambda: _NOW + timedelta(seconds=seconds)


@pytest.fixture
def database(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'worker.sqlite'}")
    initialize_database(engine)
    try:
        with engine.begin() as db:
            db.execute(text(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'first', 'fixture', 'user', 1), (2, 'second', 'fixture', 'user', 1)"
            ))
            db.execute(text("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)"))
            db.execute(text(
                "INSERT INTO documents (id, owner_id, subject_id, kind, original_filename, file_sha256, "
                "storage_key, media_type, file_bytes, uploaded_at) VALUES "
                "(11, 1, 1, 'file', 'synthetic.pdf', 'fixture-1', 'owner/1/fixture', 'application/pdf', 1, :now), "
                "(12, 2, 2, 'file', 'synthetic.pdf', 'fixture-2', 'owner/2/fixture', 'application/pdf', 1, :now), "
                "(13, 1, 1, 'manual', NULL, NULL, NULL, NULL, NULL, :now)"
            ), {"now": _NOW_TEXT})
        yield engine
    finally:
        engine.dispose()


def _queue(engine, owner_id=1, document_id=11, at=0):
    with write_transaction(engine) as db:
        return queue_run(db, owner_id=owner_id, document_id=document_id, parser_version="fixture", clock=_clock(at))


def _draft(db, lease, *, number=1):
    db.execute(insert(_PAGE).values(
        owner_id=lease.owner_id, document_id=lease.document_id, run_id=lease.run_id,
        page_number=1, text_strategy="embedded", page_text="Fictional result",
    ))
    return db.execute(insert(_REVISION).values(
        owner_id=lease.owner_id, document_id=lease.document_id, run_id=lease.run_id,
        revision_number=number, base_revision_id=lease.base_revision_id, parent_revision_id=lease.base_revision_id,
        status="draft", title="Fixture", report_date="{}", collection_date="{}", tags="[]",
        created_at=_NOW_TEXT, reason="extraction_completed",
    )).inserted_primary_key[0]


def _confirmed(db):
    return db.execute(insert(_REVISION).values(
        owner_id=1, document_id=11, revision_number=1, status="confirmed",
        title="Prior publication", report_date="{}", collection_date="{}", tags="[]",
        created_at=_NOW_TEXT, reason="fixture", confirmed_at=_NOW_TEXT, confirmation_reason="fixture",
    )).inserted_primary_key[0]


def _never_materialize(*args):
    pytest.fail("A worker without authority must not start materialization.")


def test_queue_pins_publication_and_rejects_other_owners_or_overlaps(database):
    with write_transaction(database) as db:
        base_id = _confirmed(db)
    with pytest.raises(JobConflict, match="report_not_found"):
        _queue(database, owner_id=2)
    with pytest.raises(JobConflict, match="reprocess_not_available"):
        _queue(database, document_id=13)
    run_id = _queue(database)
    with pytest.raises(JobConflict, match="extraction_in_progress"):
        _queue(database)
    lease = claim_run(database, clock=_clock())
    assert (lease.owner_id, lease.document_id, lease.run_id, lease.base_revision_id) == (1, 11, run_id, base_id)
    assert not fail_run(database, replace(lease, owner_id=2), clock=_clock())
    assert complete_run(database, replace(lease, document_id=12), _never_materialize, clock=_clock()) is None

    assert fail_run(database, lease, error_code="Private OCR content must not be stored", clock=_clock(1))
    retry_id = _queue(database, at=2)
    assert retry_id != run_id
    with database.connect() as db:
        failed = db.execute(select(_RUN).where(_RUN.c.id == run_id)).mappings().one()
        assert (failed.status, failed.error_code, failed.lease_token) == ("failed", "extraction_failed", None)
        assert db.scalar(select(_REVISION.c.status).where(_REVISION.c.id == base_id)) == "confirmed"


def test_restart_and_two_connections_cannot_claim_same_live_run(database):
    run_id = _queue(database)
    restart = create_v2_engine(database.url)
    barrier = Barrier(2)

    def claim(engine):
        barrier.wait(timeout=5)
        return claim_run(engine, lease_seconds=2, clock=_clock())

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            futures = [workers.submit(claim, engine) for engine in (database, restart)]
            leases = [future.result(timeout=10) for future in futures]
        lease, = [lease for lease in leases if lease]
        assert (lease.run_id, lease.attempt_count) == (run_id, 1)
        assert claim_run(restart, lease_seconds=3, clock=_clock(1)) is None
        assert not fail_run(database, lease, clock=_clock(2))
        assert complete_run(database, lease, _never_materialize, clock=_clock(2)) is None

        current = claim_run(restart, lease_seconds=3, clock=_clock(2))
        assert current.run_id == run_id
        assert current.attempt_count == 2
        assert current.token != lease.token
        assert not fail_run(database, lease, clock=_clock(3))
        assert complete_run(database, lease, _never_materialize, clock=_clock(3)) is None
        assert fail_run(restart, current, error_code="ocr_timeout", clock=_clock(3))
        with database.connect() as db:
            assert db.execute(select(_RUN.c.error_code, _RUN.c.started_at)).one() == ("ocr_timeout", _NOW_TEXT)
    finally:
        restart.dispose()


def test_success_and_metadata_commit_with_draft_and_previous_publication(database):
    with write_transaction(database) as db:
        base_id = _confirmed(db)
    run_id = _queue(database)
    lease = claim_run(database, clock=_clock())
    draft_id = complete_run(
        database, lease, lambda db, lease: _draft(db, lease, number=2),
        extraction_metadata={"lab": "Synthetic laboratory"}, clock=_clock(1),
    )
    assert draft_id is not None
    assert complete_run(database, lease, _never_materialize, clock=_clock(1)) is None
    with pytest.raises(JobConflict, match="draft_exists"):
        _queue(database, at=2)
    with database.connect() as db:
        assert db.execute(select(_RUN.c.status, _RUN.c.lease_token, _RUN.c.metadata)).one() == (
            "succeeded", None, '{"lab": "Synthetic laboratory"}',
        )
        assert db.execute(select(_REVISION.c.id, _REVISION.c.status, _REVISION.c.run_id).order_by(_REVISION.c.id)).all() == [
            (base_id, "confirmed", None), (draft_id, "draft", run_id),
        ]
        assert db.scalar(select(_PAGE.c.run_id)) == run_id


def test_callback_failure_and_mid_transaction_expiry_roll_back_evidence(database):
    _queue(database)
    lease = claim_run(database, lease_seconds=3, clock=_clock())

    def wrong_draft(db, lease):
        return _draft(db, lease) + 1

    with pytest.raises(JobConflict, match="invalid_extraction_draft"):
        complete_run(database, lease, wrong_draft, clock=_clock(1))
    times = iter((_NOW + timedelta(seconds=2), _NOW + timedelta(seconds=3)))
    assert complete_run(database, lease, _draft, clock=lambda: next(times)) is None
    with database.connect() as db:
        assert db.scalar(select(_RUN.c.status)) == "running"
        assert db.execute(select(_PAGE)).all() == []
        assert db.execute(select(_REVISION)).all() == []

    reclaimed = claim_run(database, lease_seconds=3, clock=_clock(3))
    assert complete_run(database, reclaimed, _draft, clock=_clock(4)) is not None


def test_changed_publication_or_deleted_document_blocks_completion(database):
    run_id = _queue(database)
    lease = claim_run(database, clock=_clock())
    with write_transaction(database) as db:
        active_id = _confirmed(db)
    assert complete_run(database, lease, _never_materialize, clock=_clock(1)) is None
    with database.connect() as db:
        assert db.scalar(select(_REVISION.c.status).where(_REVISION.c.id == active_id)) == "confirmed"
        assert db.scalar(select(_RUN.c.status).where(_RUN.c.id == run_id)) == "running"

    with write_transaction(database) as db:
        db.execute(text("DELETE FROM documents WHERE id = 11 AND owner_id = 1"))
    assert not fail_run(database, lease, clock=_clock(2))
    assert complete_run(database, lease, _never_materialize, clock=_clock(2)) is None
    with database.connect() as db:
        assert db.execute(select(_RUN)).all() == []
