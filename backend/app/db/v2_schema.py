"""Register and initialize the complete staged v2 schema."""

import argparse
from pathlib import Path

from sqlalchemy import URL

from app.db.v2_base import V2Base, create_v2_engine, initialize_v2_schema


def initialize_database(engine) -> None:
    # Legacy startup does not call this path during the staged rollout.
    from app.db import v2_catalogue, v2_documents, v2_observations  # noqa: F401
    from app.db.models import RefreshToken, SupplementDose, SupplementLog, User

    metadata = V2Base.metadata
    for model in (User, RefreshToken, SupplementLog, SupplementDose):
        table = model.__table__
        if table.key not in metadata.tables:
            table.to_metadata(metadata)
    initialize_v2_schema(engine, metadata)


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize or verify an explicitly selected v2 database.")
    parser.add_argument("--database", required=True, type=Path)
    args = parser.parse_args()
    path = args.database.expanduser().resolve()
    engine = create_v2_engine(URL.create("sqlite", database=str(path)))
    try:
        initialize_database(engine)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        engine.dispose()
    print(f"v2 schema ready at {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
