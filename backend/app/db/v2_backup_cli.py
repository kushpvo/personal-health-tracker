"""Create, verify or restore an explicitly selected staged v2 backup."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from app.services.v2_backup import BackupError, BackupLimits, create_backup, restore_backup, verify_backup


def _positive_integer(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use a positive integer.") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("Use a positive integer.")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Outputs counts as JSON. Backup contents include the database and referenced uploads.",
    )
    operations = parser.add_subparsers(dest="operation", required=True)
    create = operations.add_parser("create", help="Create a backup at a new archive path.")
    create.add_argument("--database", type=Path, required=True, help="Existing v2 SQLite database.")
    create.add_argument("--storage-root", type=Path, required=True, help="Root containing original uploads.")

    verify = operations.add_parser("verify", help="Check an existing archive in temporary storage.")
    restore = operations.add_parser("restore", help="Restore an archive into a new directory.")
    restore.add_argument(
        "--destination", type=Path, required=True,
        help="New directory for database.sqlite3 and storage/. Existing paths are refused.",
    )

    defaults = BackupLimits()
    for command in (create, verify, restore):
        command.add_argument("--archive", type=Path, required=True, help="Backup ZIP path.")
        command.add_argument(
            "--max-files", type=_positive_integer, default=defaults.max_files,
            help=f"Maximum database and document file count (default: {defaults.max_files}).",
        )
        command.add_argument(
            "--max-bytes", type=_positive_integer, default=defaults.max_bytes,
            help=f"Maximum total uncompressed database and document bytes (default: {defaults.max_bytes}).",
        )

    args = parser.parse_args(argv)
    limits = BackupLimits(max_files=args.max_files, max_bytes=args.max_bytes)
    try:
        if args.operation == "create":
            summary = create_backup(args.database, args.storage_root, args.archive, limits=limits)
        elif args.operation == "verify":
            summary = verify_backup(args.archive, limits=limits)
        else:
            summary = restore_backup(args.archive, args.destination, limits=limits)
    except BackupError as exc:
        print(json.dumps({"operation": args.operation, "error": exc.code}), file=sys.stderr)
        return 1
    except OSError:
        print(json.dumps({"operation": args.operation, "error": "backup_io_failed"}), file=sys.stderr)
        return 1

    print(json.dumps({"operation": args.operation, **asdict(summary)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
