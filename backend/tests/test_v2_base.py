import pytest
from sqlalchemy import Column, Integer, MetaData, Table

from app.db.v2_base import create_v2_engine, initialize_v2_schema


def test_sqlite_decimal_functions_preserve_precision_and_reject_invalid_values():
    engine = create_v2_engine("sqlite:///:memory:")
    try:
        with engine.connect() as db:
            assert db.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
            assert db.exec_driver_sql(
                "SELECT decimal_cmp(?, ?)", ("9007199254740992", "9007199254740993")
            ).scalar_one() == -1
            for invalid in ("-0", "01", "1.00", "NaN", "1e2", "1" * 129, None):
                assert db.exec_driver_sql(
                    "SELECT decimal_is_canonical(?)", (invalid,)
                ).scalar_one() == 0
    finally:
        engine.dispose()


def test_schema_initialization_is_idempotent_and_rejects_legacy(tmp_path):
    metadata = MetaData()
    Table("example", metadata, Column("id", Integer, primary_key=True))
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'v2.sqlite'}")
    legacy = create_v2_engine(f"sqlite:///{tmp_path / 'legacy.sqlite'}")
    try:
        initialize_v2_schema(engine, metadata)
        with engine.begin() as db:
            db.exec_driver_sql("INSERT INTO example (id) VALUES (1)")
        initialize_v2_schema(engine, metadata)
        with engine.connect() as db:
            assert db.exec_driver_sql("PRAGMA user_version").scalar_one() == 2
            assert db.exec_driver_sql("SELECT id FROM example").scalar_one() == 1

        with legacy.begin() as db:
            db.exec_driver_sql("CREATE TABLE legacy_table (id INTEGER)")
        with pytest.raises(RuntimeError, match="Unsupported database schema"):
            initialize_v2_schema(legacy, metadata)
        with legacy.connect() as db:
            assert db.exec_driver_sql("PRAGMA user_version").scalar_one() == 0
            assert db.exec_driver_sql("SELECT name FROM sqlite_schema").scalars().all() == ["legacy_table"]
    finally:
        engine.dispose()
        legacy.dispose()
