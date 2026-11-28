"""SQLite primitives for the additive v2 schema."""

import re
from decimal import Decimal

from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import DeclarativeBase


_CANONICAL_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]{0,127})(?:\.[0-9]{0,127}[1-9])?")
SCHEMA_VERSION = 2


class V2Base(DeclarativeBase):
    pass


def decimal_is_canonical(value: object) -> bool:
    return isinstance(value, str) and value != "-0" and _CANONICAL_DECIMAL.fullmatch(value) is not None


def decimal_cmp(left: str, right: str) -> int | None:
    if not decimal_is_canonical(left) or not decimal_is_canonical(right):
        return None
    a, b = Decimal(left), Decimal(right)
    return (a > b) - (a < b)


def create_v2_engine(url: str | URL):
    engine = create_engine(url)
    if engine.dialect.name != "sqlite":
        raise ValueError("The v2 schema requires SQLite.")

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")
        connection.create_function("decimal_is_canonical", 1, decimal_is_canonical, deterministic=True)
        connection.create_function("decimal_cmp", 2, decimal_cmp, deterministic=True)

    return engine


def initialize_v2_schema(engine, metadata) -> None:
    """Initialize an empty database or validate the supported schema version."""
    if not metadata.tables:
        raise ValueError("Register v2 tables before initialization.")
    with engine.begin() as db:
        db.exec_driver_sql("BEGIN IMMEDIATE")
        version = db.exec_driver_sql("PRAGMA user_version").scalar_one()
        objects = set(db.exec_driver_sql(
            "SELECT name FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*'"
        ).scalars())
        if version == SCHEMA_VERSION:
            tables = set(db.exec_driver_sql(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            ).scalars())
            if not metadata.tables.keys() <= tables:
                raise RuntimeError("The v2 database is missing required tables.")
            return
        if version != 0 or objects:
            raise RuntimeError("Unsupported database schema. Select a fresh v2 database.")
        metadata.create_all(db)
        db.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
