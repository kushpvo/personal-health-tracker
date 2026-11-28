"""Owner-scoped, immutable draft review snapshots for staged v2 reports."""

from datetime import date, datetime, timezone
from hashlib import sha256
import json
import re

from sqlalchemy import and_, func, insert, select, update

from app.db.v2_base import decimal_cmp, decimal_is_canonical
from app.db.v2_catalogue import ConceptCode, TestConcept, Unit
from app.db.v2_documents import Document
from app.db.v2_observations import ExtractionRun, MutationKey, Observation, ReportRevision, RevisionObservation
from app.services.v2_jobs import write_transaction


class ReviewError(ValueError):
    def __init__(self, code: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code)


_REVISION = ReportRevision.__table__
_ROW = RevisionObservation.__table__
_SOURCE = Observation.__table__
_METADATA = ("title", "lab", "report_date", "collection_date", "tags")
_DATE_FIELDS = ("value", "precision", "origin", "raw_text", "evidence_id")
_REVIEW_TEXT = ("unit_text", "flag_text", "specimen", "property", "method", "platform", "notes")
_UNKNOWN_DATE = dict(value=None, precision="unknown", origin="unknown", raw_text=None, evidence_id=None)
_DATE_PATTERN = {
    "year": r"[0-9]{4}",
    "month": r"[0-9]{4}-[0-9]{2}",
    "day": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
}


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _object(value, path, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise ReviewError("invalid_fields", path)
    return value


def _text(value, path, *, nullable=False):
    if nullable and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ReviewError("invalid_text", path)
    return value


def _id(value, path, *, nullable=False):
    if nullable and value is None:
        return None
    if type(value) is not int or not 1 <= value < 2 ** 63:
        raise ReviewError("invalid_id", path)
    return value


def _choice(value, path, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ReviewError("invalid_value", path)
    return value


def _owned(table, owner_id, document_id):
    return (table.c.owner_id == owner_id, table.c.document_id == document_id)


def _current(db, owner_id, document_id, status):
    return db.execute(select(_REVISION).where(
        *_owned(_REVISION, owner_id, document_id), _REVISION.c.status == status,
    )).mappings().one_or_none()


def _draft(db, owner_id, document_id, expected):
    existing = _current(db, owner_id, document_id, "draft")
    if existing is None or existing["id"] != expected:
        raise ReviewError("stale_draft")
    return existing


def _request(db, owner_id, document_id, operation, key, body):
    kind = db.scalar(select(Document.kind).where(Document.owner_id == owner_id, Document.id == document_id))
    if kind is None:
        raise ReviewError("document_not_found")
    if not isinstance(key, str) or not key.strip() or len(key) > 128:
        raise ReviewError("invalid_idempotency_key")
    try:
        request_hash = sha256(_json([document_id, body]).encode()).hexdigest()
    except (ValueError, TypeError):
        raise ReviewError("invalid_fields") from None
    stored = db.execute(select(MutationKey.request_hash, MutationKey.response_json).where(
        MutationKey.owner_id == owner_id, MutationKey.operation == operation, MutationKey.key == key,
    )).one_or_none()
    if stored is not None and stored.request_hash != request_hash:
        raise ReviewError("idempotency_key_reused")
    return kind, request_hash, json.loads(stored.response_json)["revision_id"] if stored else None


def _remember(db, owner_id, document_id, operation, key, digest, revision_id, status, now):
    db.execute(insert(MutationKey).values(
        owner_id=owner_id, operation=operation, key=key, request_hash=digest,
        document_id=document_id, response_json=_json({"revision_id": revision_id}),
        response_status=status, created_at=now,
    ))


def _date_evidence(value, previous, kind, path):
    item = {"value": None, "precision": "unknown"} if value is None else _object(
        value, path, _DATE_FIELDS[:2], _DATE_FIELDS[2:],
    )
    precision = _choice(item["precision"], f"{path}.precision", (*_DATE_PATTERN, "unknown"))
    selected = item["value"]
    if precision == "unknown":
        if selected is not None:
            raise ReviewError("invalid_date", f"{path}.value")
    elif not isinstance(selected, str) or re.fullmatch(_DATE_PATTERN[precision], selected) is None:
        raise ReviewError("invalid_date", f"{path}.value")
    else:
        try:
            day = selected + {"year": "-01-01", "month": "-01", "day": ""}[precision]
            date.fromisoformat(day)
        except ValueError:
            raise ReviewError("invalid_date", f"{path}.value") from None

    prior = {**_UNKNOWN_DATE, **previous}
    same_selection = (selected, precision) == (prior["value"], prior["precision"])
    if same_selection:
        result = prior
    else:
        origin = ("manual" if selected is not None else "unknown") if kind == "manual" else "reviewed"
        result = {**prior, "value": selected, "precision": precision, "origin": origin}
    for field in ("raw_text", "evidence_id"):
        if item.get(field) is not None and (type(item[field]) is not type(prior[field]) or item[field] != prior[field]):
            raise ReviewError("invalid_date_evidence", f"{path}.{field}")
    if item.get("origin") is not None and item["origin"] not in (prior["origin"], result["origin"]):
        raise ReviewError("invalid_date_evidence", f"{path}.origin")
    return result


def _metadata(body, old, kind):
    title = _text(body["title"], "title")
    lab = _text(body["lab"], "lab", nullable=True)
    tags = body["tags"]
    if not isinstance(tags, list):
        raise ReviewError("invalid_fields", "tags")
    for index, tag in enumerate(tags):
        _text(tag, f"tags[{index}]")
    dates = {field: _date_evidence(body[field], json.loads(old[field]), kind, field)
             for field in ("report_date", "collection_date")}
    collection = dates["collection_date"]
    return dict(
        title=title, lab=lab, tags=_json(tags), report_date=_json(dates["report_date"]),
        collection_date=_json(collection), collection_day=collection["value"] if collection["precision"] == "day" else None,
    )


def _result(value, path):
    fields = ("decimal", "comparator", "text")
    selected = _object(value, path, ("kind",), fields)
    result = {**dict.fromkeys(fields), **selected}
    kind = _choice(result["kind"], f"{path}.kind", ("numeric", "qualitative", "unparsed"))
    if kind == "numeric":
        if not decimal_is_canonical(result["decimal"]):
            raise ReviewError("invalid_decimal", f"{path}.decimal")
        _choice(result["comparator"], f"{path}.comparator", ("=", "<", "<=", ">", ">="))
        if result["text"] is not None:
            raise ReviewError("invalid_result", path)
    else:
        if result["comparator"] is not None or result["decimal"] is not None:
            raise ReviewError("invalid_result", path)
        _text(result["text"], f"{path}.text", nullable=kind == "unparsed")
    return result


def _bounds(value, path):
    fields = ("lower", "upper", "lower_inclusive", "upper_inclusive")
    bounds = {**dict.fromkeys(fields), **_object(value, path, (), fields)}
    lower, upper = bounds["lower"], bounds["upper"]
    if lower is None and upper is None:
        raise ReviewError("invalid_bounds", path)
    for side in ("lower", "upper"):
        endpoint, inclusive = bounds[side], bounds[f"{side}_inclusive"]
        if (endpoint is None and inclusive is not None or
                endpoint is not None and (not decimal_is_canonical(endpoint) or type(inclusive) is not bool)):
            raise ReviewError("invalid_bounds", f"{path}.{side}")
    order = decimal_cmp(lower, upper)
    if order == 1 or (order == 0 and not (bounds["lower_inclusive"] and bounds["upper_inclusive"])):
        raise ReviewError("invalid_bounds", path)
    return bounds


def _unit(db, value, previous, path):
    unit_id = _id(value, path, nullable=True)
    if unit_id is not None:
        query = select(Unit.id).where(Unit.id == unit_id)
        if unit_id != previous:
            query = query.where(Unit.review_state == "approved")
        if db.scalar(query) is None:
            raise ReviewError("invalid_reference", path)
    return unit_id


def _interval(db, value, previous, originally_printed, path):
    optional = ("text", "unit_id", "bounds")
    interval = {**dict.fromkeys(optional), **_object(value, path, ("state",), optional)}
    state = _choice(interval["state"], f"{path}.state", ("absent", "parsed", "unparsed", "cleared"))
    had_interval = originally_printed or previous.get("state") in ("parsed", "unparsed", "cleared")
    if state == "absent" or state == "cleared":
        if any(interval[field] is not None for field in optional) or (state == "cleared") != had_interval:
            raise ReviewError("invalid_interval_state", path)
    else:
        _text(interval["text"], f"{path}.text", nullable=state == "parsed")
        _unit(db, interval["unit_id"], previous.get("unit_id"), f"{path}.unit_id")
        if state == "parsed":
            interval["bounds"] = _bounds(interval["bounds"], f"{path}.bounds")
        elif interval["bounds"] is not None:
            raise ReviewError("invalid_interval_state", path)
    return interval


def _mapping(db, item, previous, path):
    concept = _id(item["concept_id"], f"{path}.concept_id", nullable=True)
    code = _id(item["concept_code_id"], f"{path}.concept_code_id", nullable=True)
    if concept is not None:
        query = select(TestConcept.id).where(TestConcept.id == concept)
        if concept != previous.get("concept_id"):
            query = query.where(TestConcept.active.is_(True), TestConcept.review_state == "approved")
        if db.scalar(query) is None:
            raise ReviewError("invalid_reference", f"{path}.concept_id")
    if code is not None:
        query = select(ConceptCode.id).where(ConceptCode.id == code, ConceptCode.concept_id == concept)
        if (concept, code) != (previous.get("concept_id"), previous.get("concept_code_id")):
            query = query.where(ConceptCode.review_state == "approved")
        if db.scalar(query) is None:
            raise ReviewError("invalid_reference", f"{path}.concept_code_id")
    return concept, code


def _reviewed(db, item, old, raw, lab_unchanged, mapping_unchanged, path):
    fields = (*_REVIEW_TEXT, "unit_id")
    content = {**dict.fromkeys(fields), **_object(item, path, ("label", "value", "reported_interval"), fields)}
    _text(content["label"], f"{path}.label")
    for field in _REVIEW_TEXT:
        _text(content[field], f"{path}.{field}", nullable=True)
    _unit(db, content["unit_id"], old.get("unit_id"), f"{path}.unit_id")
    content["value"] = _result(content["value"], f"{path}.value")
    content["reported_interval"] = _interval(
        db, content["reported_interval"], old.get("reported_interval") or {}, raw.get("interval_text") is not None,
        f"{path}.reported_interval",
    )
    same_match_context = lab_unchanged and mapping_unchanged and all(
        content[field] == old.get(field) for field in ("label", "specimen", "property", "method")
    )
    content["match"] = old.get("match") if same_match_context else None
    return _json(content)


def _source_rows(db, owner_id, document_id, revision_id):
    return db.execute(select(_ROW, _SOURCE.c.raw).join(_SOURCE, and_(
        _SOURCE.c.owner_id == _ROW.c.owner_id, _SOURCE.c.document_id == _ROW.c.document_id,
        _SOURCE.c.id == _ROW.c.observation_id,
    )).where(*_owned(_ROW, owner_id, document_id), _ROW.c.revision_id == revision_id)).mappings().all()


def _validated_rows(db, submitted, previous, lab_unchanged):
    if not isinstance(submitted, list):
        raise ReviewError("invalid_fields", "observations")
    previous_by_id = {row["observation_id"]: row for row in previous}
    existing, positions, result = set(), set(), []
    for index, item in enumerate(submitted):
        path = f"observations[{index}]"
        _object(item, path, ("observation_id", "position", "disposition", "exclusion_reason",
                             "concept_id", "concept_code_id", "reviewed"))
        observation_id = _id(item["observation_id"], f"{path}.observation_id", nullable=True)
        old = {}
        if observation_id is not None:
            if observation_id in existing or observation_id not in previous_by_id:
                raise ReviewError("invalid_observation_membership", f"{path}.observation_id")
            old = previous_by_id[observation_id]
            existing.add(observation_id)
        position = _id(item["position"], f"{path}.position")
        if position in positions:
            raise ReviewError("duplicate_position", f"{path}.position")
        positions.add(position)
        disposition = _choice(item["disposition"], f"{path}.disposition", ("included", "excluded"))
        reason = item["exclusion_reason"]
        if disposition == "excluded":
            _text(reason, f"{path}.exclusion_reason")
        elif reason is not None:
            raise ReviewError("invalid_exclusion_reason", f"{path}.exclusion_reason")
        concept_id, concept_code_id = _mapping(db, item, old, path)
        reviewed = _reviewed(
            db, item["reviewed"], json.loads(old["reviewed"]) if old else {}, json.loads(old["raw"] or "{}") if old else {},
            lab_unchanged, (concept_id, concept_code_id) == (old.get("concept_id"), old.get("concept_code_id")),
            f"{path}.reviewed",
        )
        result.append(dict(
            observation_id=observation_id, position=position, disposition=disposition,
            exclusion_reason=reason, concept_id=concept_id, concept_code_id=concept_code_id, reviewed=reviewed,
        ))
    if existing != previous_by_id.keys():
        raise ReviewError("invalid_observation_membership", "observations")
    return result


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _new_draft(db, parent, base, metadata, actor, reason, now):
    owner, document = parent["owner_id"], parent["document_id"]
    number = db.scalar(select(func.max(_REVISION.c.revision_number)).where(*_owned(_REVISION, owner, document)))
    return db.execute(insert(_REVISION).values(
        owner_id=owner, document_id=document, run_id=parent["run_id"], revision_number=number + 1,
        parent_revision_id=parent["id"], base_revision_id=base, status="draft",
        actor_user_id=actor, created_at=now, reason=reason, **metadata,
    )).inserted_primary_key[0]


def _materialize_rows(db, owner, document, draft_id, rows, now):
    for row in rows:
        observation_id = row["observation_id"]
        if observation_id is None:
            observation_id = db.execute(insert(_SOURCE).values(
                owner_id=owner, document_id=document, created_at=now,
            )).inserted_primary_key[0]
        values = {**row, "observation_id": observation_id}
        db.execute(insert(_ROW).values(
            **values, owner_id=owner, document_id=document, revision_id=draft_id,
        ))


def save_draft(engine, *, owner_id: int, actor_id: int, document_id: int, payload: dict, key: str) -> int:
    """Save full editable content as a new draft. Existing rows require explicit disposition."""
    operation = "save_draft"
    with write_transaction(engine) as db:
        kind, digest, replay = _request(db, owner_id, document_id, operation, key, payload)
        if replay is not None:
            return replay
        _object(payload, "$", ("expected_draft_id", "reason", "observations", *_METADATA))
        expected = _id(payload["expected_draft_id"], "expected_draft_id")
        reason = _text(payload["reason"], "reason")
        prior = _draft(db, owner_id, document_id, expected)
        metadata = _metadata(payload, prior, kind)
        rows = _validated_rows(
            db, payload["observations"], _source_rows(db, owner_id, document_id, expected),
            prior["lab"] == metadata["lab"],
        )
        now = _now()
        db.execute(update(_REVISION).where(
            *_owned(_REVISION, owner_id, document_id), _REVISION.c.id == expected, _REVISION.c.status == "draft",
        ).values(
            status="draft_archived", closed_at=now, closed_by_user_id=actor_id, close_reason=reason,
        ))
        draft_id = _new_draft(db, prior, prior["base_revision_id"], metadata, actor_id, reason, now)
        _materialize_rows(db, owner_id, document_id, draft_id, rows, now)
        _remember(db, owner_id, document_id, operation, key, digest, draft_id, 200, now)
        return draft_id


def begin_draft(
    engine, *, owner_id: int, actor_id: int, document_id: int,
    expected_active_revision_id: int, reason: str, key: str,
) -> int:
    """Clone the active publication into a new editable draft without its derived fields."""
    operation = "begin_draft"
    with write_transaction(engine) as db:
        _, digest, replay = _request(db, owner_id, document_id, operation, key, [expected_active_revision_id, reason])
        if replay is not None:
            return replay
        _id(expected_active_revision_id, "expected_active_revision_id")
        _text(reason, "reason")
        active = _current(db, owner_id, document_id, "confirmed")
        if active is None or active["id"] != expected_active_revision_id:
            raise ReviewError("stale_revision")
        if _current(db, owner_id, document_id, "draft") is not None:
            raise ReviewError("draft_exists")
        if db.scalar(select(ExtractionRun.id).where(
            ExtractionRun.owner_id == owner_id, ExtractionRun.document_id == document_id,
            ExtractionRun.status.in_(("queued", "running")),
        )) is not None:
            raise ReviewError("extraction_in_progress")
        metadata = {field: active[field] for field in (*_METADATA, "collection_day")}
        now = _now()
        draft_id = _new_draft(db, active, active["id"], metadata, actor_id, reason, now)
        row_fields = ("observation_id", "position", "disposition", "exclusion_reason", "concept_id", "concept_code_id", "reviewed")
        rows = [{field: row[field] for field in row_fields}
                for row in _source_rows(db, owner_id, document_id, active["id"])]
        _materialize_rows(db, owner_id, document_id, draft_id, rows, now)
        _remember(db, owner_id, document_id, operation, key, digest, draft_id, 201, now)
        return draft_id


def reject_draft(
    engine, *, owner_id: int, actor_id: int, document_id: int, expected_draft_id: int, reason: str, key: str,
) -> int:
    """Close the expected draft and retain its rows and its rejection audit."""
    operation = "reject_draft"
    with write_transaction(engine) as db:
        _, digest, replay = _request(db, owner_id, document_id, operation, key, [expected_draft_id, reason])
        if replay is not None:
            return replay
        _id(expected_draft_id, "expected_draft_id")
        _text(reason, "reason")
        _draft(db, owner_id, document_id, expected_draft_id)
        now = _now()
        db.execute(update(_REVISION).where(
            *_owned(_REVISION, owner_id, document_id), _REVISION.c.id == expected_draft_id, _REVISION.c.status == "draft",
        ).values(
            status="rejected", closed_at=now, closed_by_user_id=actor_id, close_reason=reason,
        ))
        _remember(db, owner_id, document_id, operation, key, digest, expected_draft_id, 200, now)
        return expected_draft_id
