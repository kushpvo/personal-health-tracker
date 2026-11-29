from copy import deepcopy
import json
from pathlib import Path

import pytest
from sqlalchemy import insert, select, text, update

from app.db.v2_base import create_v2_engine
from app.db.v2_catalogue import ConceptCode, SeedRelease, Source, SourceRelease, TestConcept as CatalogueConcept, Unit
from app.db.v2_observations import ExtractionPage, ExtractionRun, Observation, ReportRevision, RevisionObservation
from app.db.v2_schema import initialize_database
from app.services.v2_jobs import queue_run, write_transaction
from app.services.v2_review import ReviewError, begin_draft, reject_draft, save_draft


_NOW = "2025-01-18T09:00:00Z"
_REVISION = ReportRevision.__table__
_ROW = RevisionObservation.__table__
_SOURCE = Observation.__table__
_FIXTURE = Path(__file__).with_name("fixtures") / "v2_contract.json"


@pytest.fixture
def review(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'review.sqlite'}")
    initialize_database(engine)
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    draft = fixture["extracted_draft_response"]
    with engine.begin() as db:
        db.execute(text(
            "INSERT INTO users (id, username, hashed_password, role, is_active) "
            "VALUES (1, 'owner', 'fixture', 'user', 1), (2, 'other', 'fixture', 'admin', 1)"
        ))
        db.execute(text("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)"))
        db.execute(text(
            "INSERT INTO documents (id, owner_id, subject_id, kind, original_filename, file_sha256, "
            "storage_key, media_type, file_bytes, uploaded_at) VALUES "
            "(11, 1, 1, 'file', 'fixture.pdf', 'synthetic-hash', 'fixture-storage', 'application/pdf', 1, :now), "
            "(12, 2, 2, 'manual', NULL, NULL, NULL, NULL, NULL, :now), "
            "(13, 1, 1, 'manual', NULL, NULL, NULL, NULL, NULL, :now)"
        ), {"now": _NOW})
        db.execute(insert(Source).values(id=1, key="fixture", citation="Fictional evidence", publisher="Test"))
        db.execute(insert(SourceRelease).values(
            id=1, source_id=1, upstream_version="1", retrieved_at=_NOW, sha256="a" * 64,
        ))
        db.execute(insert(SeedRelease).values(
            id=1, key="fixture", manifest_sha256="b" * 64, imported_at=_NOW, importer_version="1",
            validator_version="1", reviewer="Test", change_notes="Fictional seed",
        ))
        provenance = dict(source_release_id=1, source_locator="Fictional row 1", seed_release_id=1,
                          review_state="approved", reviewer="Test", reviewed_at=_NOW)
        for concept_id in (301, 302):
            db.execute(insert(CatalogueConcept).values(
                **provenance, id=concept_id, key=f"fixture-{concept_id}", display_name="Fictional marker",
                category="Fixture", value_type="numeric", active=True,
            ))
        db.execute(insert(Unit).values(**provenance, id=401, ucum_code="1", display_label="1"))
        db.execute(insert(ConceptCode).values(
            **provenance, id=801, concept_id=302, system="fixture", code="1", mapping_rationale="Fixture",
        ))
        db.execute(insert(ExtractionRun.__table__).values(
            id=21, owner_id=1, document_id=11, status="succeeded", requested_at=_NOW, started_at=_NOW,
            finished_at=_NOW, parser_version="fixture", attempt_count=1,
        ))
        db.execute(insert(ExtractionPage.__table__).values(
            id=31, owner_id=1, document_id=11, run_id=21, **fixture["extraction_page_response"],
        ))
        db.execute(insert(_REVISION).values(
            id=201, owner_id=1, document_id=11, run_id=21, revision_number=1, status="draft",
            title=draft["title"], lab=draft["lab"], reason=draft["reason"], created_at=_NOW,
            report_date=json.dumps(draft["report_date"]), tags='["previous"]',
            collection_date=json.dumps(draft["collection_date"]), collection_day=draft["collection_date"]["value"],
        ))
        for obs in draft["observations"]:
            db.execute(insert(_SOURCE).values(
                id=obs["observation_id"], owner_id=1, document_id=11, run_id=21, page_id=31,
                ordinal=obs["position"], raw=json.dumps(obs["raw"]), created_at=_NOW,
            ))
            db.execute(insert(_ROW).values(
                id=obs["revision_observation_id"], owner_id=1, document_id=11, revision_id=201,
                observation_id=obs["observation_id"], position=obs["position"], disposition=obs["disposition"],
                concept_id=obs["concept_id"], reviewed=json.dumps(obs["reviewed"]),
            ))
        db.execute(insert(_SOURCE), [
            dict(id=110, owner_id=2, document_id=12, created_at=_NOW),
            dict(id=111, owner_id=1, document_id=13, created_at=_NOW),
            dict(id=112, owner_id=1, document_id=11, created_at=_NOW),
        ])
    try:
        yield engine, fixture["draft_save_request"]
    finally:
        engine.dispose()


def _save(review, payload=None, key="save", owner=1):
    engine, original = review
    return save_draft(engine, owner_id=owner, actor_id=2, document_id=11, payload=payload or original, key=key)


def test_edit_preserves_raw_history_and_explicitly_clears_fields(review):
    engine, payload = review
    payload.update(lab=None, collection_date=None)
    first, second, third = payload["observations"]
    first.update(concept_id=None, concept_code_id=None)
    first["reviewed"].update(unit_text=None, unit_id=None, reported_interval=dict(state="cleared"))
    third["position"] = 4
    added = deepcopy(third)
    added.update(observation_id=None, position=3)
    added["reviewed"].update(label="Manual fixture", value=dict(kind="qualitative", text="Unread"))
    payload["observations"].append(added)

    draft_id = _save(review)
    assert _save(review) == draft_id
    with engine.connect() as db:
        old, new = db.execute(select(_REVISION).order_by(_REVISION.c.id)).mappings().all()
        assert (old["status"], old["closed_by_user_id"], old["close_reason"]) == ("draft_archived", 2, payload["reason"])
        assert old["lab"] == "Fictional laboratory"
        assert (new["id"], new["parent_revision_id"], new["run_id"], new["revision_number"]) == (draft_id, 201, 21, 2)
        assert (new["lab"], new["collection_day"], new["tags"]) == (None, None, "[]")
        cleared_date = json.loads(new["collection_date"])
        assert cleared_date["value"] is None and cleared_date["precision"] == "unknown"
        assert cleared_date["raw_text"] == json.loads(old["collection_date"])["raw_text"]
        old_row = db.execute(select(_ROW).where(_ROW.c.revision_id == 201, _ROW.c.position == 1)).mappings().one()
        assert json.loads(old_row["reviewed"])["reported_interval"]["state"] == "parsed"
        rows = db.execute(select(_ROW).where(_ROW.c.revision_id == draft_id).order_by(_ROW.c.position)).mappings().all()
        assert rows[0]["observation_id"] == old_row["observation_id"] and rows[0]["concept_id"] is None
        assert json.loads(rows[0]["reviewed"])["reported_interval"] == dict(
            state="cleared", text=None, unit_id=None, bounds=None,
        )
        assert rows[1]["disposition"] == "excluded" and rows[1]["exclusion_reason"] == second["exclusion_reason"]
        manual = db.execute(select(_SOURCE).where(_SOURCE.c.id == rows[2]["observation_id"])).mappings().one()
        assert (manual["document_id"], manual["run_id"], manual["raw"]) == (11, None, None)
        raw = db.scalar(select(_SOURCE.c.raw).where(_SOURCE.c.id == rows[0]["observation_id"]))
        assert json.loads(raw)["interval_text"] == "3–7"
    with pytest.raises(ReviewError, match="stale_draft"):
        _save(review, key="new-key")
    payload["reason"] = "Different edit"
    with pytest.raises(ReviewError, match="idempotency_key_reused"):
        _save(review)


@pytest.mark.parametrize("replacement", [110, 111, 112, 102, None])
def test_observation_membership_prevents_cross_scope_or_silent_drop(review, replacement):
    engine, payload = review
    first = payload["observations"][0]
    first["observation_id"] = replacement
    first["reviewed"]["reported_interval"] = dict(state="parsed", bounds=dict(lower="3", lower_inclusive=True))
    with pytest.raises(ReviewError, match="invalid_observation_membership"):
        _save(review)
    with engine.connect() as db:
        assert db.execute(select(_REVISION.c.status)).scalars().all() == ["draft"]


@pytest.mark.parametrize("scenario,code", [
    ("decimal", "invalid_decimal"),
    ("derived", "invalid_fields"),
    ("range", "invalid_interval_state"),
    ("bounds", "invalid_bounds"),
    ("other_code", "invalid_reference"),
    ("fabricated_date_evidence", "invalid_date_evidence"),
    ("invalid_date", "invalid_date"),
])
def test_draft_rejects_invalid_reviewed_shapes(review, scenario, code):
    _, payload = review
    first = payload["observations"][0]
    edited = first["reviewed"]
    if scenario == "decimal":
        edited["value"]["decimal"] = 5.0
    elif scenario == "derived":
        edited["match"] = {}
    elif scenario == "range":
        edited["reported_interval"] = dict(state="absent")
    elif scenario == "bounds":
        edited["reported_interval"]["bounds"]["upper"] = "2"
    elif scenario == "other_code":
        first["concept_code_id"] = 801
    elif scenario == "fabricated_date_evidence":
        payload["collection_date"]["evidence_id"] = 110
    else:
        payload["collection_date"]["value"] = "2025-02-30"
    with pytest.raises(ReviewError, match=code):
        _save(review)


def test_begin_and_reject_keep_publication_and_idempotency(review):
    engine, _ = review
    with pytest.raises(ReviewError, match="document_not_found"):
        _save(review, owner=2)
    with write_transaction(engine) as db:
        db.execute(update(_REVISION).where(_REVISION.c.id == 201).values(
            status="confirmed", confirmed_at=_NOW, confirmation_reason="Fixture",
        ))
        run_id = queue_run(db, owner_id=1, document_id=11, parser_version="fixture")
    scope = dict(owner_id=1, actor_id=2, document_id=11)
    begin_args = dict(**scope, expected_active_revision_id=201, reason="Correction", key="begin")
    with pytest.raises(ReviewError, match="extraction_in_progress"):
        begin_draft(engine, **begin_args)
    with write_transaction(engine) as db:
        db.execute(update(ExtractionRun.__table__).where(ExtractionRun.id == run_id).values(
            status="failed", started_at=_NOW, finished_at=_NOW, error_code="extraction_failed",
        ))
    draft_id = begin_draft(engine, **begin_args)
    assert begin_draft(engine, **begin_args) == draft_id
    with pytest.raises(ReviewError, match="draft_exists"):
        begin_draft(engine, **dict(begin_args, key="different"))
    reject_args = dict(**scope, expected_draft_id=draft_id, reason="Canceled edit", key="reject")
    assert reject_draft(engine, **reject_args) == draft_id
    assert reject_draft(engine, **reject_args) == draft_id
    assert begin_draft(engine, **begin_args) == draft_id
    with engine.connect() as db:
        published, rejected = db.execute(select(_REVISION).order_by(_REVISION.c.id)).mappings().all()
        assert published["status"] == "confirmed"
        assert (rejected["status"], rejected["base_revision_id"], rejected["closed_by_user_id"]) == ("rejected", 201, 2)
        assert db.execute(select(_ROW.c.observation_id).where(
            _ROW.c.revision_id == draft_id,
        ).order_by(_ROW.c.position)).scalars().all() == [101, 102, 103]
