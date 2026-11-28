import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Settings and the default engine are initialized during import.
_collection_data_dir = TemporaryDirectory(prefix="health-tracker-tests-")
TEST_SECRET_KEY = "test-only-signing-key-for-health-tracker-000000000000000000"
with patch.dict(os.environ, DATA_DIR=_collection_data_dir.name, SECRET_KEY=TEST_SECRET_KEY):
    from app import main
    from app.api import reports
    from app.core.auth import create_access_token, hash_password
    from app.db.database import Base, get_db
    from app.db.models import User

app = main.app


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET_KEY)
    monkeypatch.setattr(reports, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(reports, "UPLOADS_DIR", str(tmp_path / "uploads"))


@pytest.fixture(scope="function")
def test_db(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    testing_session = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        with testing_session() as db:
            yield db

    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "SessionLocal", testing_session)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
    try:
        with testing_session() as db:
            yield db
    finally:
        engine.dispose()


@pytest.fixture(scope="function")
def client(test_db):
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="function")
def create_user(test_db):
    def _create_user(username="user", password="password123", role="user", is_active=True):
        user = User(
            username=username,
            hashed_password=hash_password(password),
            role=role,
            is_active=is_active,
        )
        test_db.add(user)
        test_db.commit()
        test_db.refresh(user)
        return user

    return _create_user


@pytest.fixture(scope="function")
def auth_headers():
    def _auth_headers(user, acting_as=None):
        token = create_access_token(user.id, user.role, acting_as=acting_as)
        return {"Authorization": f"Bearer {token}"}

    return _auth_headers
