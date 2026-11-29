"""Durable v2 extraction leases and atomic completion on worker-owned connections."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from sqlalchemy import and_, insert, or_, select, update
from sqlalchemy.engine import Connection, Engine

from app.db.v2_documents import Document
from app.db.v2_observations import ExtractionRun, ReportRevision


class JobConflict(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class RunLease:
    owner_id: int
    document_id: int
    run_id: int
    base_revision_id: int | None
    storage_key: str = field(repr=False)
    parser_version: str
    ocr_version: str | None
    attempt_count: int
    expires_at: str
    token: str = field(repr=False)


class _LeaseLost(Exception):
    pass


_RUN = ExtractionRun.__table__
_DOC = Document.__table__
_REVISION = ReportRevision.__table__
_LIVE_STATES = ("queued", "running")
_FAILURE_CODES = frozenset({
    "extraction_failed", "file_unavailable", "ocr_timeout", "processing_limit", "invalid_evidence",
    "draft_state_changed",
})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_text(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Extraction clock must return a timezone-aware instant.")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


@contextmanager
def write_transaction(engine: Engine) -> Iterator[Connection]:
    """Serialize state checks and writes for a staged v2 mutation."""
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        yield db


def _revision_id(db: Connection, owner_id: int, document_id: int, status: str) -> int | None:
    return db.execute(select(_REVISION.c.id).where(
        _REVISION.c.owner_id == owner_id,
        _REVISION.c.document_id == document_id,
        _REVISION.c.status == status,
    )).scalar_one_or_none()


def queue_run(
    db: Connection,
    *,
    owner_id: int,
    document_id: int,
    parser_version: str,
    ocr_version: str | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> int:
    """Queue a new run in the caller's write_transaction, pinning the current publication."""
    kind = db.execute(select(_DOC.c.kind).where(
        _DOC.c.owner_id == owner_id, _DOC.c.id == document_id,
    )).scalar_one_or_none()
    if kind is None:
        raise JobConflict("report_not_found")
    if kind != "file":
        raise JobConflict("reprocess_not_available")
    existing = db.execute(select(_RUN.c.id).where(
        _RUN.c.owner_id == owner_id, _RUN.c.document_id == document_id, _RUN.c.status.in_(_LIVE_STATES),
    )).scalar_one_or_none()
    if existing is not None:
        raise JobConflict("extraction_in_progress")
    if _revision_id(db, owner_id, document_id, "draft") is not None:
        raise JobConflict("draft_exists")
    active = _revision_id(db, owner_id, document_id, "confirmed")
    return db.execute(insert(_RUN).values(
        owner_id=owner_id,
        document_id=document_id,
        base_revision_id=active,
        status="queued",
        requested_at=_utc_text(clock()),
        parser_version=parser_version,
        ocr_version=ocr_version,
        attempt_count=0,
    )).inserted_primary_key[0]


def claim_run(
    engine: Engine,
    *,
    lease_seconds: int = 300,
    clock: Callable[[], datetime] = _utc_now,
) -> RunLease | None:
    """Claim the oldest available run. This entry point belongs to the trusted worker."""
    if type(lease_seconds) is not int or lease_seconds <= 0:
        raise ValueError("A lease requires a positive duration in whole seconds.")
    with write_transaction(engine) as db:
        instant = clock()
        now = _utc_text(instant)
        row = db.execute(select(_RUN, _DOC.c.storage_key).join(_DOC, and_(
            _DOC.c.owner_id == _RUN.c.owner_id, _DOC.c.id == _RUN.c.document_id,
        )).where(_DOC.c.kind == "file", or_(
            _RUN.c.status == "queued",
            and_(_RUN.c.status == "running", _RUN.c.lease_expires_at <= now),
        )).order_by(_RUN.c.requested_at, _RUN.c.id).limit(1)).mappings().one_or_none()
        if row is None:
            return None
        token = uuid4().hex
        expires_at = _utc_text(instant + timedelta(seconds=lease_seconds))
        attempt_count = row["attempt_count"] + 1
        db.execute(update(_RUN).where(
            _RUN.c.id == row["id"], _RUN.c.owner_id == row["owner_id"], _RUN.c.document_id == row["document_id"],
        ).values(
            status="running", started_at=row["started_at"] or now, attempt_count=attempt_count,
            lease_token=token, lease_expires_at=expires_at,
        ))
        return RunLease(
            owner_id=row["owner_id"], document_id=row["document_id"], run_id=row["id"],
            base_revision_id=row["base_revision_id"], storage_key=row["storage_key"],
            parser_version=row["parser_version"], ocr_version=row["ocr_version"],
            attempt_count=attempt_count, expires_at=expires_at, token=token,
        )


def _live_conditions(lease: RunLease, now: str):
    return (
        _RUN.c.owner_id == lease.owner_id, _RUN.c.document_id == lease.document_id, _RUN.c.id == lease.run_id,
        _RUN.c.status == "running", _RUN.c.lease_token == lease.token, _RUN.c.lease_expires_at > now,
    )


def _finish(db: Connection, lease: RunLease, now: str, *, status: str, **values) -> bool:
    result = db.execute(update(_RUN).where(*_live_conditions(lease, now)).values(
        status=status, finished_at=now, lease_token=None, lease_expires_at=None, **values,
    ))
    return result.rowcount == 1


def fail_run(
    engine: Engine,
    lease: RunLease,
    *,
    error_code: str = "extraction_failed",
    clock: Callable[[], datetime] = _utc_now,
) -> bool:
    """Record a scrubbed terminal error only if the lease still belongs to this worker."""
    error_code = error_code if isinstance(error_code, str) and error_code in _FAILURE_CODES else "extraction_failed"
    with write_transaction(engine) as db:
        return _finish(db, lease, _utc_text(clock()), status="failed", error_code=error_code)


def complete_run(
    engine: Engine,
    lease: RunLease,
    materialize: Callable[[Connection, RunLease], int],
    *,
    extraction_metadata: dict | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> int | None:
    """Commit worker-written evidence and its first draft alongside run success.

    The callback writes through the supplied connection and returns the new draft ID.
    It runs inside the guarded SQLite write transaction, so OCR and file I/O belong
    before this call. Return None if the lease has expired or the pinned state
    changed. Callback errors propagate after rollback and can be recorded by fail_run.
    """
    metadata = None
    if extraction_metadata is not None:
        if not isinstance(extraction_metadata, dict):
            raise ValueError("Extraction metadata must be an object.")
        metadata = json.dumps(extraction_metadata, ensure_ascii=False, allow_nan=False)
    try:
        with write_transaction(engine) as db:
            now = _utc_text(clock())
            run = db.execute(select(_RUN.c.id, _RUN.c.base_revision_id).join(_DOC, and_(
                _DOC.c.owner_id == _RUN.c.owner_id, _DOC.c.id == _RUN.c.document_id,
            )).where(*_live_conditions(lease, now))).one_or_none()
            if run is None or run.base_revision_id != lease.base_revision_id:
                return None
            active = _revision_id(db, lease.owner_id, lease.document_id, "confirmed")
            if active != run.base_revision_id or _revision_id(db, lease.owner_id, lease.document_id, "draft") is not None:
                return None

            draft_id = materialize(db, lease)
            draft = db.execute(select(_REVISION.c.id).where(
                _REVISION.c.id == draft_id,
                _REVISION.c.owner_id == lease.owner_id,
                _REVISION.c.document_id == lease.document_id,
                _REVISION.c.run_id == lease.run_id,
                _REVISION.c.base_revision_id == active,
                _REVISION.c.parent_revision_id == active,
                _REVISION.c.status == "draft",
            )).scalar_one_or_none()
            if draft is None or _revision_id(db, lease.owner_id, lease.document_id, "confirmed") != active:
                raise JobConflict("invalid_extraction_draft")

            if not _finish(db, lease, _utc_text(clock()), status="succeeded", metadata=metadata):
                raise _LeaseLost
            return draft_id
    except _LeaseLost:
        return None
