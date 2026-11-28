from datetime import datetime, timedelta, timezone

import pytest
from jose import jwt

from app.core.auth import ALGORITHM, SECRET_KEY, _load_secret


@pytest.mark.parametrize("value", [None, "", "short", "dev-secret-key-change-in-production",
                                  "change-me-in-production", "replace-with-your-generated-key"])
def test_secret_rejects_missing_and_placeholder_values(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("SECRET_KEY", value)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        _load_secret()


def test_nonadmin_cannot_use_impersonation_claim(client, create_user, auth_headers):
    actor = create_user(username="actor")
    target = create_user(username="target")
    response = client.get("/api/reports", headers=auth_headers(actor, acting_as=target.id))
    assert response.status_code == 403


def test_impersonation_checks_current_role_and_target(client, test_db, create_user, auth_headers):
    actor = create_user(username="admin", role="admin")
    target = create_user(username="target")
    headers = auth_headers(actor, acting_as=target.id)
    assert client.get("/api/reports", headers=headers).status_code == 200
    target.is_active = False
    test_db.commit()
    assert client.get("/api/reports", headers=headers).status_code == 401
    assert client.post(f"/api/admin/impersonate/{target.id}", headers=auth_headers(actor)).status_code == 400
    target.is_active = True
    actor.role = "user"
    test_db.commit()
    assert client.get("/api/reports", headers=headers).status_code == 403


@pytest.mark.parametrize("subject", [None, "not-an-id", "0", "-1"])
def test_malformed_subject_is_unauthorized_not_server_error(client, subject):
    token = jwt.encode({"sub": subject, "exp": datetime.now(timezone.utc) + timedelta(minutes=1)},
                       SECRET_KEY, algorithm=ALGORITHM)
    assert client.get("/api/reports", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_refresh_rotation_rejects_reuse(client, create_user):
    create_user()
    login = client.post("/api/auth/login", json={"username": "user", "password": "password123"})
    old = login.cookies["refresh_token"]
    first = client.post("/api/auth/refresh", headers={"Cookie": f"refresh_token={old}"})
    assert first.status_code == 200
    assert first.cookies["refresh_token"] != old
    second = client.post("/api/auth/refresh", headers={"Cookie": f"refresh_token={old}"})
    assert second.status_code == 401
