import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.db.v2_base import create_v2_engine
from app.db.v2_schema import initialize_database


def test_fresh_database_has_owner_scoped_documents_and_no_legacy_results(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'fresh.sqlite'}")
    try:
        initialize_database(engine)
        initialize_database(engine)
        tables = set(inspect(engine).get_table_names())
        assert {"users", "refresh_tokens", "supplement_logs", "supplement_doses", "test_concepts",
                "documents", "report_revisions", "interpretations"} <= tables
        assert not {"reports", "report_results", "biomarkers"} & tables
        with engine.begin() as db:
            db.execute(text(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'first', 'test', 'user', 1), (2, 'second', 'test', 'user', 1)"
            ))
            db.execute(text("INSERT INTO subjects (id, owner_id) VALUES (1, 1)"))
            with pytest.raises(IntegrityError):
                db.execute(text(
                    "INSERT INTO documents (owner_id, subject_id, kind, uploaded_at) "
                    "VALUES (2, 1, 'manual', '2026-01-01T00:00:00Z')"
                ))
            db.execute(text(
                "INSERT INTO documents (owner_id, subject_id, kind, uploaded_at) "
                "VALUES (1, 1, 'manual', '2026-01-01T00:00:00Z')"
            ))
            assert db.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()
