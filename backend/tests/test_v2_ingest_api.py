from io import BytesIO

from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from PIL import Image

from app.api.v2_mutations import MutationActor
from app.api.v2_router import create_v2_router
from app.db.v2_base import create_v2_engine
from app.db.v2_schema import initialize_database
from app.services.v2_jobs import claim_run, fail_run


def test_staged_upload_status_and_reprocess_are_owner_scoped(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'api.sqlite'}")
    initialize_database(engine)
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'one', 'test', 'user', 1), (2, 'two', 'test', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)")

        def owner(test_owner: int = Header()):
            return MutationActor(actor_id=test_owner, owner_id=test_owner)

        app = FastAPI()
        app.include_router(create_v2_router(
            engine=engine, storage_root=tmp_path / "storage", authenticate=owner,
            parser_version="test", max_bytes=1024, max_pages=1, max_pixels_per_page=8,
        ))
        image = BytesIO()
        Image.new("L", (2, 2)).save(image, "PNG")
        with TestClient(app) as client:
            headers = {"Test-Owner": "1", "Idempotency-Key": "upload"}
            response = client.post("/api/v2/reports", files={"file": ("scan.png", image.getvalue())}, headers=headers)
            assert response.status_code == 201
            report_id = response.json()["id"]
            lease = claim_run(engine)
            assert lease and lease.document_id == report_id
            assert fail_run(engine, lease)

            route = f"/api/v2/reports/{report_id}"
            assert client.get(f"{route}/published", headers=headers).status_code == 404
            assert client.get(f"{route}/download", headers=headers).content == image.getvalue()
            first = client.get(f"{route}/runs/{lease.run_id}", headers=headers)
            assert first.json()["status"] == "failed"
            assert "lease_token" not in first.json() and "storage_key" not in first.json()
            foreign = {**headers, "Test-Owner": "2"}
            assert client.get(f"{route}/runs/{lease.run_id}", headers=foreign).status_code == 404
            assert client.post(f"{route}/reprocess", headers=foreign).status_code == 404

            headers["Idempotency-Key"] = "retry"
            retry = client.post(f"{route}/reprocess", headers=headers)
            assert retry.status_code == 202 and retry.json()["status"] == "queued"
            assert client.post(f"{route}/reprocess", headers=headers).json() == retry.json()
            assert client.post(f"{route}/reprocess", headers={**headers, "Idempotency-Key": "another"}).status_code == 409
    finally:
        engine.dispose()
