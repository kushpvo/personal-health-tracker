"""Transactional confirmation of staged report revisions."""

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from typing import Callable

from sqlalchemy import insert, select, update

from app.db.v2_base import decimal_is_canonical
from app.db.v2_documents import Document
from app.db.v2_observations import Interpretation, MutationKey, ReportRevision, RevisionObservation


class PublicationError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class InterpretationDraft:
    status: str
    reason: str
    engine_version: str
    collection_context: dict
    applied_interval: dict | None = None
    normalization: dict | None = None


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_included(reviewed: dict) -> None:
    value = reviewed.get("value")
    if not isinstance(value, dict):
        raise PublicationError("invalid_reviewed_value")
    if value.get("kind") == "numeric":
        if (not decimal_is_canonical(value.get("decimal")) or value.get("comparator") not in
                {"=", "<", "<=", ">", ">="} or value.get("text") is not None):
            raise PublicationError("invalid_reviewed_value")
    elif value.get("kind") == "qualitative":
        if (not isinstance(value.get("text"), str) or not value["text"].strip() or
                value.get("decimal") is not None or value.get("comparator") is not None):
            raise PublicationError("invalid_reviewed_value")
    else:
        raise PublicationError("unparsed_reviewed_value")
    interval = reviewed.get("reported_interval")
    if not isinstance(interval, dict) or interval.get("state") not in {"absent", "parsed", "cleared"}:
        raise PublicationError("unreviewed_reported_interval")


def confirm_revision(
    engine, *, owner_id: int, actor_id: int, document_id: int, expected_draft_id: int,
    expected_active_revision_id: int | None, reason: str, key: str,
    interpret: Callable[[dict, dict], InterpretationDraft] | None = None,
) -> int:
    """Publish one immutable snapshot. The interpreter is server-owned and side-effect free."""
    if not reason.strip() or not key.strip() or len(key) > 128:
        raise PublicationError("invalid_confirmation")
    operation = "confirm_revision"
    digest = sha256(_json([document_id, expected_draft_id, expected_active_revision_id, reason]).encode()).hexdigest()
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        if db.execute(select(Document.id).where(Document.owner_id == owner_id,
                                              Document.id == document_id)).scalar_one_or_none() is None:
            raise PublicationError("document_not_found")
        replay = db.execute(select(MutationKey.__table__).where(
            MutationKey.owner_id == owner_id, MutationKey.operation == operation, MutationKey.key == key,
        )).mappings().one_or_none()
        if replay is not None:
            if replay["request_hash"] != digest:
                raise PublicationError("idempotency_key_reused")
            return json.loads(replay["response_json"])["revision_id"]

        revisions = ReportRevision.__table__
        owned = (revisions.c.owner_id == owner_id, revisions.c.document_id == document_id)
        draft = db.execute(select(revisions).where(*owned, revisions.c.status == "draft")).mappings().one_or_none()
        active = db.execute(select(revisions.c.id).where(*owned, revisions.c.status == "confirmed")).scalar_one_or_none()
        if (draft is None or draft["id"] != expected_draft_id or active != expected_active_revision_id or
                draft["base_revision_id"] != active):
            raise PublicationError("stale_revision")

        rows = RevisionObservation.__table__
        included = db.execute(select(rows).where(
            rows.c.owner_id == owner_id, rows.c.document_id == document_id,
            rows.c.revision_id == expected_draft_id, rows.c.disposition == "included",
        ).order_by(rows.c.position)).mappings().all()
        if not included:
            raise PublicationError("no_included_observations")
        for row in included:
            reviewed = json.loads(row["reviewed"])
            _validate_included(reviewed)
            observation = {**row, "reviewed": reviewed}
            if interpret is None:
                from app.services.v2_interpreter import interpret_observation

                result = interpret_observation(db, dict(draft), observation)
            else:
                result = interpret(dict(draft), observation)
            db.execute(insert(Interpretation).values(
                owner_id=owner_id, document_id=document_id, revision_id=expected_draft_id,
                revision_observation_id=row["id"], status=result.status, reason=result.reason,
                engine_version=result.engine_version, interpreted_at=now,
                applied_interval=_json(result.applied_interval) if result.applied_interval is not None else None,
                collection_context=_json(result.collection_context),
            ))
            if result.normalization is not None:
                db.execute(update(rows).where(rows.c.id == row["id"]).values(normalization=_json(result.normalization)))

        if active is not None:
            db.execute(update(revisions).where(*owned, revisions.c.id == active).values(
                status="superseded", closed_at=now, closed_by_user_id=actor_id, close_reason=reason,
            ))
        db.execute(update(revisions).where(*owned, revisions.c.id == expected_draft_id).values(
            status="confirmed", confirmed_at=now, confirmed_by_user_id=actor_id, confirmation_reason=reason,
        ))
        db.execute(insert(MutationKey).values(
            owner_id=owner_id, operation=operation, key=key, request_hash=digest,
            document_id=document_id, response_json=_json({"revision_id": expected_draft_id}),
            response_status=200, created_at=now,
        ))
    return expected_draft_id
