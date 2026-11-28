import json

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import URL, insert, select

from app.api.v2_mutations import MutationActor, create_mutation_router
from app.db.v2_base import create_v2_engine
from app.db.v2_observations import MutationKey, Observation, ReportRevision
from app.db.v2_schema import initialize_database


_DRAFT = "/api/v2/reports/11/draft"
_NOW = "2025-04-01T00:00:00Z"
_DATE = json.dumps({
    "value": None, "precision": "unknown", "origin": "unknown", "raw_text": None, "evidence_id": None,
})


@pytest.fixture
def api(tmp_path):
    engine = create_v2_engine(URL.create("sqlite", database=str(tmp_path / "v2.sqlite3")))
    try:
        initialize_database(engine)
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'owner', 'fixture', 'user', 1), (2, 'actor', 'fixture', 'admin', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)")
            db.exec_driver_sql(
                "INSERT INTO documents (id, owner_id, subject_id, kind, uploaded_at) VALUES "
                "(11, 1, 1, 'manual', ?), (12, 2, 2, 'manual', ?)", (_NOW, _NOW),
            )
            db.execute(insert(ReportRevision).values(
                id=201, owner_id=1, document_id=11, revision_number=1, status="draft",
                title="Fictional draft", report_date=_DATE, collection_date=_DATE, tags="[]",
                created_at=_NOW, reason="synthetic fixture",
            ))
            db.execute(insert(Observation).values(id=302, owner_id=2, document_id=12, created_at=_NOW))

        def authenticate(request: Request):
            identity = request.headers.get("Authorization")
            if identity == "Bearer acting-as-owner":
                return MutationActor(actor_id=2, owner_id=1)
            if identity == "Bearer acting-as-self":
                return MutationActor(actor_id=2, owner_id=2)
            raise HTTPException(status_code=401, detail="Authentication required.")

        app = FastAPI()
        app.include_router(create_mutation_router(engine, authenticate))
        with TestClient(app) as client:
            yield engine, client
    finally:
        engine.dispose()


def _headers(key=None, *, effective_owner=True):
    headers = {"Authorization": "Bearer acting-as-owner" if effective_owner else "Bearer acting-as-self"}
    if key is not None:
        headers["Idempotency-Key"] = key
    return headers


def _save_payload():
    return {
        "expected_draft_id": 201, "title": "Review of fictional marker", "reason": "synthetic edit",
        "lab": None, "report_date": None, "collection_date": None, "tags": [],
        "observations": [{
            "observation_id": None, "position": 1, "disposition": "included", "exclusion_reason": None,
            "concept_id": None, "concept_code_id": None, "reviewed": {
                "label": "Synthetic marker",
                "value": {"kind": "numeric", "decimal": "5.00000000000000000001", "comparator": "<"},
                "reported_interval": {"state": "absent"},
            },
        }],
    }


def test_save_confirm_begin_reject_each_replay_revision_id_and_audit_real_actor(api):
    engine, client = api
    save = client.put(_DRAFT, json=_save_payload(), headers=_headers("save"))
    assert save.status_code == 200, save.text
    draft_id = save.json()["revision_id"]
    assert client.put(_DRAFT, json=_save_payload(), headers=_headers("save")).json() == save.json()
    conflict = client.put(_DRAFT, json=_save_payload(), headers=_headers("save-new-key"))
    assert conflict.status_code == 409
    assert conflict.json() == {"error": {"code": "stale_draft", "message": "The draft has changed.", "fields": []}}

    confirm_body = {"expected_draft_id": draft_id, "expected_active_revision_id": None, "reason": "reviewed"}
    confirm = client.post(f"{_DRAFT}/confirm", json=confirm_body, headers=_headers("confirm"))
    assert confirm.status_code == 200, confirm.text
    assert confirm.json() == {"revision_id": draft_id}
    assert client.post(f"{_DRAFT}/confirm", json=confirm_body, headers=_headers("confirm")).json() == confirm.json()

    begin_body = {"expected_active_revision_id": draft_id, "reason": "synthetic correction"}
    begin = client.post(_DRAFT, json=begin_body, headers=_headers("begin"))
    assert begin.status_code == 201, begin.text
    new_id = begin.json()["revision_id"]
    assert new_id != draft_id
    replay = client.post(_DRAFT, json=begin_body, headers=_headers("begin"))
    assert replay.status_code == 201
    assert replay.json() == begin.json()
    reused = client.post(_DRAFT, json={**begin_body, "reason": "changed"}, headers=_headers("begin"))
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "idempotency_key_reused"

    reject_body = {"expected_draft_id": new_id, "reason": "discard synthetic correction"}
    reject = client.post(f"{_DRAFT}/reject", json=reject_body, headers=_headers("reject"))
    assert reject.status_code == 200
    assert reject.json() == {"revision_id": new_id}
    assert client.post(f"{_DRAFT}/reject", json=reject_body, headers=_headers("reject")).json() == reject.json()
    with engine.connect() as db:
        revisions = db.execute(select(ReportRevision.__table__).order_by(ReportRevision.id)).mappings().all()
        assert [revision["status"] for revision in revisions] == ["draft_archived", "confirmed", "rejected"]
        assert all(revision["owner_id"] == 1 for revision in revisions)
        assert revisions[0]["closed_by_user_id"] == 2
        assert revisions[1]["confirmed_by_user_id"] == revisions[1]["actor_user_id"] == 2
        assert revisions[2]["closed_by_user_id"] == revisions[2]["actor_user_id"] == 2
        assert len(db.execute(select(MutationKey.id)).all()) == 4


def test_owner_scope_hides_foreign_report_even_with_existing_key_and_foreign_rows_fail_safely(api):
    engine, client = api
    attack = _save_payload()
    attack["observations"][0]["observation_id"] = 302
    invalid = client.put(_DRAFT, json=attack, headers=_headers("attack"))
    assert invalid.status_code == 422
    assert invalid.json()["error"] == {
        "code": "invalid_observation_membership", "message": "The draft request could not be applied.",
        "fields": [{"path": "observations[0].observation_id", "code": "invalid_observation_membership"}],
    }
    assert "302" not in invalid.text
    with engine.connect() as db:
        assert db.execute(select(ReportRevision.status)).scalars().all() == ["draft"]
        assert db.execute(select(MutationKey.id)).all() == []

    assert client.put(_DRAFT, json=_save_payload(), headers=_headers("save")).status_code == 200
    foreign = client.put(_DRAFT, json=_save_payload(), headers=_headers("save", effective_owner=False))
    absent = client.put("/api/v2/reports/13/draft", json=_save_payload(), headers=_headers("save", effective_owner=False))
    assert foreign.status_code == absent.status_code == 404
    assert foreign.json() == absent.json()


def test_missing_auth_key_and_invalid_body_are_rejected_without_echoing_input(api):
    engine, client = api
    assert client.put(_DRAFT, json=_save_payload()).status_code == 401
    missing = client.put(_DRAFT, json=_save_payload(), headers=_headers())
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "invalid_idempotency_key"
    duplicate = client.put(_DRAFT, json=_save_payload(), headers=[
        *_headers("first").items(), ("Idempotency-Key", "second"),
    ])
    assert duplicate.status_code == 422
    assert duplicate.json()["error"]["code"] == "invalid_idempotency_key"

    confirm = client.post(f"{_DRAFT}/confirm", json={
        "expected_draft_id": True, "reason": "private note", "owner_id": 1, "private field": "private value",
    }, headers=_headers("confirm"))
    assert confirm.status_code == 422
    assert confirm.json()["error"]["code"] == "invalid_request"
    assert "expected_active_revision_id" in confirm.text
    assert "private" not in confirm.text and "owner_id" not in confirm.text

    bad_json = client.put(_DRAFT, content='{"reason": "private note"', headers={
        **_headers("save"), "Content-Type": "application/json",
    })
    assert bad_json.status_code == 422 and "private note" not in bad_json.text
    with engine.connect() as db:
        assert db.execute(select(ReportRevision.status)).scalars().all() == ["draft"]


def test_client_cannot_supply_actor_or_owner_in_save_body(api):
    _, client = api
    response = client.put(_DRAFT, json={**_save_payload(), "actor_id": 1}, headers=_headers("save"))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_fields"


def test_storage_failure_is_rolled_back_and_does_not_disclose_details(api):
    engine, client = api
    with engine.begin() as db:
        db.exec_driver_sql(
            "CREATE TRIGGER deny_synthetic_write BEFORE INSERT ON revision_observations "
            "BEGIN SELECT RAISE(ABORT, 'private storage details'); END"
        )
    response = client.put(_DRAFT, json=_save_payload(), headers=_headers("save"))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "mutation_failed"
    assert "private" not in response.text
    with engine.connect() as db:
        assert db.execute(select(ReportRevision.status)).scalars().all() == ["draft"]
        assert db.execute(select(MutationKey.id)).all() == []


def test_openapi_declares_idempotency_and_staged_receipt(api):
    _, client = api
    contract = client.get("/openapi.json").json()
    route = contract["paths"]["/api/v2/reports/{report_id}/draft/confirm"]["post"]
    assert any(
        parameter["name"] == "Idempotency-Key" and parameter["required"]
        for parameter in route["parameters"]
    )
    assert route["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/RevisionReceipt")
    assert route["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith("/_MutationError")
