"""Run bounded file extraction and commit a scoped v2 draft under its worker lease."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re

from sqlalchemy import func, insert, select
from sqlalchemy.engine import Connection, Engine

from app.db.v2_base import decimal_is_canonical, decimal_cmp
from app.db.v2_documents import Document
from app.db.v2_observations import ExtractionPage, Observation, ReportRevision, RevisionObservation
from app.services.v2_jobs import RunLease, claim_run, complete_run, fail_run
from app.services.v2_metadata import DateSelection, ExtractionMetadata, extract_metadata
from app.services.v2_pages import PageEvidence, PageExtractionError, extract_pages
from app.services.v2_parser import RawObservation, _QUALITATIVE, extract_observations
from app.services.v2_upload import UploadError, stage_upload


@dataclass(frozen=True)
class IngestLimits:
    max_bytes: int
    max_pages: int
    max_pixels_per_page: int

    def __post_init__(self):
        if any(type(value) is not int or value < 1 for value in asdict(self).values()):
            raise ValueError("Ingestion limits must be positive integers.")


@dataclass(frozen=True)
class RunOutcome:
    run_id: int
    status: str
    draft_id: int | None = None


@dataclass(frozen=True)
class _Candidate:
    raw: RawObservation
    reviewed: dict


@dataclass(frozen=True)
class _Page:
    evidence: PageEvidence
    observations: list[_Candidate]


class _InvalidEvidence(ValueError):
    pass


_LITERAL = r"[+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+\-−]?[0-9]+)?"
_NUMBER = re.compile(_LITERAL)
_QUALITATIVE_VALUE = re.compile(_QUALITATIVE, re.IGNORECASE)
_COMPARATORS = {"<": "<", "<=": "<=", "≤": "<=", ">": ">", ">=": ">=", "≥": ">=", "=": "="}
_INTERVAL_SINGLE = re.compile(rf"(<=?|>=?|[≤≥])\s*({_LITERAL})")
_INTERVAL_PAIR = re.compile(rf"({_LITERAL})\s*[-−–—]\s*({_LITERAL})")
_DOC = Document.__table__
_REVISION = ReportRevision.__table__


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _canonical_literal(text: str) -> str | None:
    # Bound the coefficient/exponent text before Decimal construction and expansion.
    if len(text) > 1024 or not _NUMBER.fullmatch(text):
        return None
    try:
        parsed = Decimal(text.replace("−", "-"))
    except InvalidOperation:
        return None
    if parsed.is_zero():
        return "0"
    _, digits, exponent = parsed.as_tuple()
    trailing_zeroes = len(digits) - len("".join(map(str, digits)).rstrip("0"))
    if parsed.adjusted() >= 128 or exponent + trailing_zeroes < -128:
        return None
    canonical = format(parsed, "f")
    if "." in canonical:
        canonical = canonical.rstrip("0").rstrip(".")
    return canonical if decimal_is_canonical(canonical) else None


def _result_value(raw: RawObservation) -> dict:
    decimal = _canonical_literal(raw.value_text)
    if decimal is not None:
        return {
            "kind": "numeric", "decimal": decimal,
            "comparator": _COMPARATORS[raw.comparator_text or "="], "text": None,
        }
    qualitative = raw.comparator_text is None and _QUALITATIVE_VALUE.fullmatch(raw.value_text)
    return {
        "kind": "qualitative" if qualitative else "unparsed", "decimal": None, "comparator": None,
        "text": raw.value_text,
    }


def _interval_bounds(literal: str) -> dict | None:
    single = _INTERVAL_SINGLE.fullmatch(literal)
    if single:
        comparator, text = single.groups()
        value = _canonical_literal(text)
        if value is None:
            return None
        direction = _COMPARATORS[comparator]
        lower = direction.startswith(">")
        inclusive = direction.endswith("=")
        return {
            "lower": value if lower else None, "upper": None if lower else value,
            "lower_inclusive": inclusive if lower else None,
            "upper_inclusive": None if lower else inclusive,
        }
    pair = _INTERVAL_PAIR.fullmatch(literal)
    if pair:
        lower, upper = map(_canonical_literal, pair.groups())
        if lower is not None and upper is not None and decimal_cmp(lower, upper) <= 0:
            return {"lower": lower, "upper": upper, "lower_inclusive": True, "upper_inclusive": True}
    return None


def _reviewed(raw: RawObservation) -> dict:
    bounds = _interval_bounds(raw.interval_text) if raw.interval_text is not None else None
    interval_status = "absent" if raw.interval_text is None else "parsed" if bounds is not None else "unparsed"
    return {
        "label": raw.label, "value": _result_value(raw), "unit_text": raw.unit_text, "unit_id": None,
        "flag_text": raw.flag_text, "specimen": raw.specimen_text, "property": None,
        "method": raw.method_text, "platform": None, "notes": None,
        "reported_interval": {
            "state": interval_status, "text": raw.interval_text, "unit_id": None, "bounds": bounds,
        },
        "match": None,
    }


def _draft_date(selection: DateSelection, page_ids: dict[int, int]) -> dict:
    candidate = selection.selected
    if candidate is None and len(selection.candidates) == 1:
        candidate = selection.candidates[0]
    if candidate is None:
        return {"value": None, "precision": "unknown", "origin": "unknown", "raw_text": None, "evidence_id": None}
    return {
        "value": candidate.value, "precision": candidate.precision, "origin": "extracted",
        "raw_text": candidate.evidence.raw_text, "evidence_id": page_ids[candidate.evidence.page_number],
    }


def _owned_file(db: Connection, lease: RunLease):
    return db.execute(select(
        _DOC.c.original_filename, _DOC.c.file_sha256, _DOC.c.file_bytes, _DOC.c.media_type,
    ).where(
        _DOC.c.owner_id == lease.owner_id, _DOC.c.id == lease.document_id,
        _DOC.c.storage_key == lease.storage_key, _DOC.c.kind == "file",
    )).one_or_none()


def _materialize(
    db: Connection, lease: RunLease, file_record, pages: list[_Page],
    metadata: ExtractionMetadata, created_at: str,
) -> int:
    if _owned_file(db, lease) != file_record:
        raise _InvalidEvidence
    scope = {"owner_id": lease.owner_id, "document_id": lease.document_id}
    page_ids = {}
    for page in pages:
        evidence = page.evidence
        page_ids[evidence.page_number] = db.execute(insert(ExtractionPage).values(
            **scope, run_id=lease.run_id, **asdict(evidence),
        )).inserted_primary_key[0]
    collection_date = _draft_date(metadata.collection_date, page_ids)
    report_date = _draft_date(metadata.report_date, page_ids)
    labs = {evidence.raw_text for evidence in metadata.lab_candidates}
    last_revision = db.execute(select(func.max(_REVISION.c.revision_number)).where(
        _REVISION.c.owner_id == lease.owner_id, _REVISION.c.document_id == lease.document_id,
    )).scalar_one()
    draft = db.execute(insert(ReportRevision).values(
        **scope, run_id=lease.run_id, revision_number=(last_revision or 0) + 1,
        base_revision_id=lease.base_revision_id, parent_revision_id=lease.base_revision_id,
        status="draft", title=file_record.original_filename, lab=next(iter(labs)) if len(labs) == 1 else None,
        report_date=_json(report_date), collection_date=_json(collection_date),
        collection_day=collection_date["value"] if collection_date["precision"] == "day" else None,
        tags="[]", created_at=created_at, reason="extraction_completed",
    )).inserted_primary_key[0]
    ordinal = 0
    for page in pages:
        for candidate in page.observations:
            ordinal += 1
            observation = db.execute(insert(Observation).values(
                **scope, run_id=lease.run_id, page_id=page_ids[page.evidence.page_number],
                ordinal=ordinal, raw=_json(asdict(candidate.raw)), created_at=created_at,
            )).inserted_primary_key[0]
            db.execute(insert(RevisionObservation).values(
                **scope, revision_id=draft, observation_id=observation, position=ordinal,
                disposition="included", reviewed=_json(candidate.reviewed),
            ))
    return draft


def _read_file(
    lease: RunLease, file_record, storage_root: Path, staging_dir: Path, limits: IngestLimits,
) -> list[_Page]:
    root = storage_root.resolve(strict=True)
    key = Path(lease.storage_key)
    if key.is_absolute() or ".." in key.parts:
        raise FileNotFoundError
    path = (root / key).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise FileNotFoundError
    with path.open("rb") as source, stage_upload(
        source, staging_dir, max_bytes=limits.max_bytes, max_pages=limits.max_pages,
        max_pixels_per_page=limits.max_pixels_per_page,
    ) as staged:
        if (staged.sha256, staged.size, staged.media_type) != (
            file_record.file_sha256, file_record.file_bytes, file_record.media_type,
        ):
            raise _InvalidEvidence
        return [
            _Page(page, [_Candidate(raw, _reviewed(raw)) for raw in extract_observations(page.page_text)])
            for page in extract_pages(
                staged.path, media_type=staged.media_type, page_count=staged.page_count,
                max_pixels_per_page=limits.max_pixels_per_page,
            )
        ]


def process_next_run(
    engine: Engine, *, storage_root: Path, staging_dir: Path, limits: IngestLimits,
    lease_seconds: int = 300, clock: Callable[[], datetime] = _now,
) -> RunOutcome | None:
    """Claim one queued or expired run, then extract outside the database write transaction."""
    lease = claim_run(engine, lease_seconds=lease_seconds, clock=clock)
    if lease is None:
        return None

    def failure(code: str) -> RunOutcome:
        recorded = fail_run(engine, lease, error_code=code, clock=clock)
        return RunOutcome(lease.run_id, "failed" if recorded else "stale")

    try:
        with engine.connect() as db:
            file_record = _owned_file(db, lease)
        if file_record is None:
            return failure("file_unavailable")
        pages = _read_file(lease, file_record, storage_root, staging_dir, limits)
        metadata = extract_metadata((page.evidence.page_number, page.evidence.page_text) for page in pages)
        created_at = clock().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

        def materialize(db: Connection, current_lease: RunLease) -> int:
            return _materialize(db, current_lease, file_record, pages, metadata, created_at)

        draft_id = complete_run(engine, lease, materialize, extraction_metadata=asdict(metadata), clock=clock)
    except FileNotFoundError:
        return failure("file_unavailable")
    except _InvalidEvidence:
        return failure("invalid_evidence")
    except (UploadError, PageExtractionError) as exc:
        code = "processing_limit" if exc.code in {
            "file_too_large", "too_many_pages", "too_many_pixels", "embedded_text_too_large",
        } else "extraction_failed"
        return failure(code)
    except Exception:
        return failure("extraction_failed")

    if draft_id is None:
        return failure("draft_state_changed")
    return RunOutcome(lease.run_id, "succeeded", draft_id)
