from datetime import date
import json

import pytest
from sqlalchemy import insert, select, text, update

from app.db.v2_base import create_v2_engine
from app.db.v2_catalogue import (
    ConceptUnit, ConversionRule, ReferenceInterval, SeedRelease, Source, SourceRelease, TestConcept as CatalogueConcept, Unit,
)
from app.db.v2_observations import ExtractionPage, ExtractionRun, Interpretation, Observation, ReportRevision, RevisionObservation
from app.db.v2_schema import initialize_database
from app.services.v2_publication import PublicationError, confirm_revision


_TS = "2025-01-18T09:00:00Z"
_PROVENANCE = dict(source_release_id=1, source_locator="Synthetic row 1", seed_release_id=1,
                   review_state="approved", reviewer="Synthetic reviewer", reviewed_at=_TS)
_DEFAULT_BOUNDS = dict(lower="0.4", upper="0.6", lower_inclusive=True, upper_inclusive=True)


@pytest.fixture
def database():
    engine = create_v2_engine("sqlite://")
    initialize_database(engine)
    try:
        with engine.begin() as db:
            db.execute(text(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES (1, 'fixture', 'fixture', 'user', 1)"
            ))
            db.execute(text(
                "INSERT INTO subjects (id, owner_id, date_of_birth, physiology, pregnancy, population) "
                "VALUES (1, 1, '2025-01-01', 'profile physiology', 'profile pregnancy', 'profile population')"
            ))
            db.execute(text(
                "INSERT INTO documents (id, owner_id, subject_id, kind, original_filename, file_sha256, "
                "storage_key, media_type, file_bytes, uploaded_at) VALUES "
                "(1, 1, 1, 'file', 'fixture.pdf', 'fixture-hash', 'fixture-file', 'application/pdf', 1, :now)"
            ), {"now": _TS})
            db.execute(insert(Source).values(id=1, key="fictional", citation="Synthetic release", publisher="Test"))
            db.execute(insert(SourceRelease).values(
                id=1, source_id=1, upstream_version="one", sha256="a" * 64, retrieved_at=_TS, license="Fixture only",
            ))
            db.execute(insert(SeedRelease).values(
                id=1, key="fixture", manifest_sha256="b" * 64, imported_at=_TS, importer_version="1",
                validator_version="1", reviewer="Test", change_notes="Fictional seed",
            ))
            db.execute(insert(CatalogueConcept).values(
                **_PROVENANCE, id=1, key="fictional-marker", display_name="Fictional marker",
                value_type="numeric", active=True, category="Synthetic",
            ))
            for id_, code in enumerate(("L", "dL", "mL"), start=1):
                db.execute(insert(Unit).values(**_PROVENANCE, id=id_, ucum_code=code, display_label=code))
                db.execute(insert(ConceptUnit).values(
                    **_PROVENANCE, concept_id=1, unit_id=id_, purpose="canonical" if code == "mL" else "supported",
                ))
            db.execute(insert(ConversionRule).values(
                **_PROVENANCE, key="fixture-l-ml", version=1, concept_id=1, from_unit_id=1, to_unit_id=3,
                kind="affine", factor="1000", offset="0",
            ))
            db.execute(insert(ConversionRule).values(
                **_PROVENANCE, key="fixture-dl-ml", version=1, concept_id=1, from_unit_id=2, to_unit_id=3,
                kind="affine", factor="100", offset="0",
            ))
        yield engine
    finally:
        engine.dispose()


def _add_interval(db, **changes):
    values = dict(
        _PROVENANCE, id=1, key="fictional-range", version=1, concept_id=1, unit_id=1,
        kind="laboratory_reference", **_DEFAULT_BOUNDS,
        lab="Synthetic lab", specimen="Synthetic specimen", age_min_days=15, age_max_days=20,
        effective_from=date(2025, 1, 1), evidence_summary="Fictional interval",
    )
    db.execute(insert(ReferenceInterval).values(**dict(values, **changes)))


def _draft(engine, *, reported, decimal="0.5", comparator="=", unit_id=1, concept_id=1, collection="2025-01-18",
           qualitative=False, raw_interval=None):
    reviewed = dict(
        label="Fictional marker", unit_id=unit_id, unit_text="L", specimen="Synthetic specimen",
        method="Synthetic method", property="Synthetic property", platform=None, flag_text="H",
        value=dict(kind="qualitative", text="Fictional result", decimal=None, comparator=None) if qualitative else
        dict(kind="numeric", text=None, decimal=decimal, comparator=comparator),
        reported_interval=reported,
    )
    full_day = collection is not None and len(collection) == 10
    meta = dict(value=collection, precision="day" if full_day else "month" if collection else "unknown",
                origin="manual" if collection else "unknown", raw_text=None, evidence_id=None)
    with engine.begin() as db:
        extraction = {}
        if raw_interval is not None:
            db.execute(insert(ExtractionRun.__table__).values(
                id=1, owner_id=1, document_id=1, status="succeeded", parser_version="fixture",
                requested_at=_TS, started_at=_TS, finished_at=_TS, attempt_count=1,
            ))
            db.execute(insert(ExtractionPage.__table__).values(
                id=1, owner_id=1, document_id=1, run_id=1, page_number=1,
                text_strategy="embedded", page_text=raw_interval,
            ))
            extraction = dict(run_id=1, page_id=1, ordinal=1, raw=json.dumps({"interval_text": raw_interval}))
        db.execute(insert(ReportRevision.__table__).values(
            id=1, owner_id=1, document_id=1, revision_number=1, status="draft", title="Synthetic result",
            lab="Synthetic lab", report_date='{"value":"2025-02-01","precision":"day"}', collection_date=json.dumps(meta),
            collection_day=collection if full_day else None, tags="[]", created_at=_TS, reason="fixture",
            run_id=extraction.get("run_id"),
        ))
        db.execute(insert(Observation.__table__).values(id=1, owner_id=1, document_id=1, created_at=_TS, **extraction))
        db.execute(insert(RevisionObservation.__table__).values(
            id=1, owner_id=1, document_id=1, revision_id=1, observation_id=1, position=1,
            disposition="included", concept_id=concept_id, reviewed=json.dumps(reviewed),
        ))
    confirm_revision(engine, owner_id=1, actor_id=1, document_id=1, expected_draft_id=1,
                     expected_active_revision_id=None, reason="Fixture confirmation", key="confirm")
    with engine.connect() as db:
        result = db.execute(select(Interpretation.__table__)).mappings().one()
        normalized = db.scalar(select(RevisionObservation.normalization))
    return (
        result["status"], result["reason"], json.loads(result["applied_interval"] or "null"),
        json.loads(result["collection_context"]), json.loads(normalized),
    )


def test_reported_interval_takes_precedence_and_converts_threshold_and_bounds_once(database):
    with database.begin() as db:
        _add_interval(db, lower="9", upper="10")
    status, reason, applied, context, normalized = _draft(
        database, reported=dict(state="parsed", text="synthetic", unit_id=1, bounds=_DEFAULT_BOUNDS), comparator="<",
    )
    assert (status, reason) == ("indeterminate", "censored_overlap")
    assert applied["origin"] == "reported" and applied["provenance"] is None
    assert applied["context"] == context
    assert applied["original_bounds"] == _DEFAULT_BOUNDS
    assert applied["bounds"] == dict(lower="400", upper="600", lower_inclusive=True, upper_inclusive=True)
    assert applied["rule_snapshot"] == normalized["rule_snapshot"]
    assert normalized["value"] == dict(kind="numeric", decimal="500", comparator="<", text=None)
    assert normalized["reported_bounds"] == applied["bounds"]


def test_distinct_source_units_snapshot_both_rules(database):
    bounds = dict(lower="4", upper="6", lower_inclusive=True, upper_inclusive=True)
    status, reason, applied, _, normalized = _draft(
        database, reported=dict(state="parsed", unit_id=2, bounds=bounds),
    )
    assert (status, reason) == ("within", "classified")
    assert applied["bounds"]["lower"] == "400" and applied["bounds"]["upper"] == "600"
    assert (
        applied["original_ucum_code"], applied["ucum_code"], applied["rule_snapshot"]["key"],
        normalized["rule_snapshot"]["key"], normalized["rule_snapshot"]["source_locator"],
    ) == ("dL", "mL", "fixture-dl-ml", "fixture-l-ml", "Synthetic row 1")


def test_fallback_copies_provenance_and_exact_collection_context(database):
    with database.begin() as db:
        _add_interval(db)
    status, reason, applied, context, normalized = _draft(database, reported=dict(state="absent"))
    assert (status, reason) == ("within", "classified")
    assert applied["origin"] == "catalogue" and applied["reference_interval_id"] == 1
    assert applied["provenance"]["release"]["sha256"] == "a" * 64
    assert applied["provenance"]["applicability"]["effective_from"] == "2025-01-01"
    assert context["collection_day"] == "2025-01-18" and context["age_days"] == 17
    assert context["pregnancy"] is context["physiology"] is context["population"] is None
    assert normalized["reported_bounds"] is None
    with database.begin() as db:
        db.execute(update(ReferenceInterval).values(review_state="retired"))
        db.execute(text("UPDATE subjects SET date_of_birth = '2024-01-01' WHERE id = 1"))
    with database.connect() as db:
        assert json.loads(db.scalar(select(Interpretation.applied_interval))) == applied
        assert json.loads(db.scalar(select(Interpretation.collection_context))) == context


def test_attempt_with_partial_collection_date_refuses_context_dependent_fallback(database):
    with database.begin() as db:
        _add_interval(db)
    status, reason, applied, context, _ = _draft(database, reported=dict(state="absent"), collection="2025-01")
    assert (status, reason, applied) == ("unknown", "missing_context", None)
    assert context["collection_day"] is context["age_days"] is None


@pytest.mark.parametrize("case,expected", [
    ("cleared", ("indeterminate", "cleared_reported_interval")),
    ("qualitative", ("not_applicable", "qualitative_result")),
    ("unknown_unit", ("indeterminate", "unit_unknown")),
    ("unmapped", ("unknown", "unmapped_concept")),
    ("ambiguous_raw_context", ("unknown", "missing_context")),
    ("non_laboratory", ("unknown", "missing_interval")),
    ("ambiguous_fallback", ("unknown", "ambiguous_interval")),
    ("unlicensed", ("unknown", "missing_interval")),
])
def test_interpreter_refuses_unwarranted_classification(database, case, expected):
    reported, extra = dict(state="absent"), {}
    with database.begin() as db:
        if case == "ambiguous_raw_context":
            _add_interval(db, pregnancy="profile pregnancy")
        elif case == "non_laboratory":
            _add_interval(db, kind="wellness_target")
        else:
            _add_interval(db)
        if case == "ambiguous_fallback":
            _add_interval(db, id=2, version=2)
        if case == "unlicensed":
            db.execute(update(SourceRelease).values(license=None))
    if case == "cleared":
        reported = dict(state="cleared")
    elif case == "qualitative":
        extra["qualitative"] = True
    elif case == "unknown_unit":
        reported = dict(state="parsed", unit_id=1, bounds=_DEFAULT_BOUNDS)
        extra["unit_id"] = None
    elif case == "unmapped":
        extra["concept_id"] = None
    status, reason, applied, _, _ = _draft(database, reported=reported, **extra)
    assert (status, reason) == expected
    assert applied is None


def test_canonical_overflow_keeps_comparison_and_normalization_in_original_unit(database):
    with database.begin() as db:
        _add_interval(db, lower=None, lower_inclusive=None, upper="9" * 128)
    status, reason, applied, _, normalized = _draft(database, reported=dict(state="absent"))
    assert (status, reason) == ("within", "classified")
    assert (applied["ucum_code"], applied["rule_snapshot"]) == ("L", None)
    assert normalized["state"] == "exact" and normalized["value"]["decimal"] == "0.5"


def test_approved_fallback_cannot_replace_unresolved_printed_evidence(database):
    with database.begin() as db:
        _add_interval(db)
    with pytest.raises(PublicationError, match="unreviewed_reported_interval"):
        _draft(database, reported=dict(state="absent"), raw_interval="Fictional unparsed range")
    with database.connect() as db:
        assert db.scalar(select(ReportRevision.status)) == "draft"
        assert db.scalar(select(Interpretation.id)) is None
