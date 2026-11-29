"""Create and restore verified local archives for the staged v2 data directory."""

from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from tempfile import TemporaryDirectory
from typing import BinaryIO
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as CompressionError

from app.db.v2_base import SCHEMA_VERSION, create_v2_engine, decimal_cmp, decimal_is_canonical
from app.db.v2_schema import initialize_database


class BackupError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class BackupLimits:
    max_files: int = 10_000
    max_bytes: int = 10 * 1024**3

    def __post_init__(self):
        if self.max_files < 1 or self.max_bytes < 1:
            raise ValueError("Backup limits must be positive.")


@dataclass(frozen=True)
class BackupSummary:
    schema_version: int
    document_files: int
    total_bytes: int


@dataclass(frozen=True)
class _File:
    path: str
    size: int
    sha256: str


_DATABASE = "database.sqlite3"
_MANIFEST = "manifest.json"
_STORAGE = "storage"
_FORMAT_VERSION = 1
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_CHUNK_BYTES = 256 * 1024
_COMPONENT = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,127}")
_SHA = re.compile(r"[0-9a-f]{64}")
_SCHEMA_QUERY = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"


def _safe_storage_key(key: object) -> bool:
    return (
        isinstance(key, str) and len(key) <= 400
        and all(_COMPONENT.fullmatch(piece) and not piece.endswith(".") for piece in key.split("/"))
    )


def _check_paths(paths: Iterator[str]) -> None:
    # Fold names to reject collisions when restoring on case-insensitive filesystems.
    nodes = {}
    for path in paths:
        parts = path.split("/")
        for length in range(1, len(parts) + 1):
            node = "/".join(parts[:length])
            identity = (node, length == len(parts))
            previous = nodes.setdefault(node.casefold(), identity)
            if previous != identity:
                raise BackupError("unsafe_archive_path")


def _connect(path: Path, mode: str) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve(strict=True).as_uri()}?mode={mode}", uri=True)


def _expected_schema() -> list[tuple]:
    engine = create_v2_engine("sqlite://")
    try:
        initialize_database(engine)
        with engine.connect() as db:
            return [tuple(row) for row in db.exec_driver_sql(_SCHEMA_QUERY)]
    finally:
        engine.dispose()


def _document_index(database: Path) -> dict[str, _File]:
    with closing(_connect(database, "ro")) as db:
        if db.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
            raise BackupError("unsupported_schema")
        if db.execute(_SCHEMA_QUERY).fetchall() != _expected_schema():
            raise BackupError("unsupported_schema")
        db.create_function("decimal_is_canonical", 1, decimal_is_canonical, deterministic=True)
        db.create_function("decimal_cmp", 2, decimal_cmp, deterministic=True)
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise BackupError("database_integrity_failed")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise BackupError("database_integrity_failed")

        files = {}
        for key, length, digest in db.execute(
            "SELECT storage_key, file_bytes, file_sha256 FROM documents WHERE kind = 'file' ORDER BY storage_key"
        ):
            if not _safe_storage_key(key):
                raise BackupError("unsafe_archive_path")
            if type(length) is not int or length < 1 or not isinstance(digest, str) or not _SHA.fullmatch(digest):
                raise BackupError("invalid_document_index")
            name = f"{_STORAGE}/{key}"
            files[name] = _File(name, length, digest)
        pending = []
        for (key,) in db.execute("SELECT storage_key FROM pending_file_deletions"):
            if not _safe_storage_key(key) or f"{_STORAGE}/{key}" in files:
                raise BackupError("unsafe_archive_path")
            pending.append(f"{_STORAGE}/{key}")
        _check_paths(iter([*files, *pending]))
        return files


def _digest_copy(source: BinaryIO, destination: BinaryIO | None, maximum: int) -> tuple[int, str]:
    length = 0
    hasher = sha256()
    while chunk := source.read(min(_CHUNK_BYTES, maximum - length + 1)):
        length += len(chunk)
        if length > maximum:
            raise BackupError("content_size_mismatch")
        hasher.update(chunk)
        if destination is not None:
            destination.write(chunk)
    return length, hasher.hexdigest()


def _copy_verified(source: BinaryIO, destination: BinaryIO, expected: _File) -> None:
    length, digest = _digest_copy(source, destination, expected.size)
    if length != expected.size or digest != expected.sha256:
        raise BackupError("content_hash_mismatch")


def _summary(files: dict[str, _File], limits: BackupLimits) -> BackupSummary:
    total = sum(entry.size for entry in files.values())
    file_count = len(files) - 1
    if len(files) > limits.max_files or total > limits.max_bytes:
        raise BackupError("archive_limits_exceeded")
    return BackupSummary(SCHEMA_VERSION, file_count, total)


def _copy_database(database: Path, snapshot: Path) -> None:
    with closing(_connect(database, "ro")) as source, closing(sqlite3.connect(snapshot)) as target:
        source.backup(target)
        # The snapshot is self-contained even if the source uses WAL.
        target.execute("PRAGMA journal_mode = DELETE")


def _source_document(storage_root: Path, entry: _File) -> Path:
    root = storage_root.resolve(strict=True)
    name = entry.path.removeprefix(f"{_STORAGE}/")
    candidate = root / name
    path = candidate.resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file() or path != candidate:
        raise BackupError("unsafe_document_path")
    return path


def create_backup(
    database: Path, storage_root: Path, archive: Path, *, limits: BackupLimits = BackupLimits(),
) -> BackupSummary:
    """Create a ZIP snapshot without replacing an existing archive.

    Application writers are serialized while the snapshot and referenced immutable
    uploads are read, so a committed deletion cannot unlink an active backup input.
    """
    if os.path.lexists(archive):
        raise BackupError("destination_exists")
    try:
        with TemporaryDirectory(prefix=".backup-", dir=archive.parent) as work:
            root = Path(work)
            snapshot = root / _DATABASE
            zip_path = root / "archive.zip"
            with closing(_connect(database, "rw")) as lock:
                lock.execute("BEGIN IMMEDIATE")
                if lock.execute("PRAGMA user_version").fetchone() != (SCHEMA_VERSION,):
                    raise BackupError("unsupported_schema")
                _copy_database(database, snapshot)
                files = _document_index(snapshot)
                snapshot_size = snapshot.stat().st_size
                if snapshot_size + sum(entry.size for entry in files.values()) > limits.max_bytes:
                    raise BackupError("archive_limits_exceeded")
                with snapshot.open("rb") as source:
                    length, digest = _digest_copy(source, None, snapshot_size)
                files[_DATABASE] = _File(_DATABASE, length, digest)
                summary = _summary(files, limits)
                entries = [asdict(entry) for _, entry in sorted(files.items())]
                manifest = json.dumps({
                    "format_version": _FORMAT_VERSION,
                    "schema_version": SCHEMA_VERSION,
                    "files": entries,
                }, separators=(",", ":")).encode("utf-8")
                if len(manifest) > _MAX_MANIFEST_BYTES:
                    raise BackupError("archive_limits_exceeded")
                with open(zip_path, "xb", opener=_private_opener) as destination, ZipFile(destination, "w", ZIP_STORED) as output:
                    for name, entry in sorted(files.items()):
                        path = snapshot if name == _DATABASE else _source_document(storage_root, entry)
                        with path.open("rb") as source, output.open(name, "w", force_zip64=True) as member:
                            _copy_verified(source, member, entry)
                    output.writestr(_MANIFEST, manifest)
                lock.rollback()
            os.link(zip_path, archive)
            return summary
    except FileExistsError as exc:
        raise BackupError("destination_exists") from exc
    except FileNotFoundError as exc:
        raise BackupError("backup_input_missing") from exc
    except (OSError, sqlite3.Error) as exc:
        raise BackupError("backup_failed") from exc


def _private_opener(path, flags):
    return os.open(path, flags, 0o600)


def _manifest_files(value: object) -> dict[str, _File]:
    if (
        not isinstance(value, dict) or set(value) != {"format_version", "schema_version", "files"}
        or type(value["format_version"]) is not int or value["format_version"] != _FORMAT_VERSION
        or type(value["schema_version"]) is not int or value["schema_version"] != SCHEMA_VERSION
        or not isinstance(value["files"], list)
    ):
        raise BackupError("invalid_manifest")
    files = {}
    for item in value["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            raise BackupError("invalid_manifest")
        name, size, digest = item["path"], item["size"], item["sha256"]
        if not isinstance(name, str) or not (
            name == _DATABASE or (name.startswith(f"{_STORAGE}/") and _safe_storage_key(name[len(_STORAGE) + 1:]))
        ):
            raise BackupError("unsafe_archive_path")
        if name in files or type(size) is not int or size < 1 or not isinstance(digest, str) or not _SHA.fullmatch(digest):
            raise BackupError("invalid_manifest")
        files[name] = _File(name, size, digest)
    if _DATABASE not in files:
        raise BackupError("invalid_manifest")
    _check_paths(iter(files))
    return files


def _unique_object(pairs: list[tuple]) -> dict:
    entries = dict(pairs)
    if len(entries) != len(pairs):
        raise BackupError("invalid_manifest")
    return entries


def _unpack_verified(archive: Path, target: Path, limits: BackupLimits) -> BackupSummary:
    try:
        with ZipFile(archive, "r") as source:
            members = source.infolist()
            if len(members) > limits.max_files + 1:
                raise BackupError("archive_limits_exceeded")
            names = {member.filename for member in members}
            if len(names) != len(members) or _MANIFEST not in names:
                raise BackupError("invalid_archive")
            for member in members:
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (
                    mode not in (0, stat.S_IFREG) or member.is_dir() or member.flag_bits & 1
                    or member.filename != member.orig_filename
                    or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                ):
                    raise BackupError("invalid_archive")
            if source.getinfo(_MANIFEST).file_size > _MAX_MANIFEST_BYTES:
                raise BackupError("archive_limits_exceeded")
            with source.open(_MANIFEST) as manifest:
                raw_manifest = manifest.read(_MAX_MANIFEST_BYTES + 1)
                if len(raw_manifest) > _MAX_MANIFEST_BYTES:
                    raise BackupError("archive_limits_exceeded")
                files = _manifest_files(json.loads(raw_manifest, object_pairs_hook=_unique_object))
            if names != {_MANIFEST, *files}:
                raise BackupError("archive_inventory_mismatch")
            summary = _summary(files, limits)
            (target / _STORAGE).mkdir(mode=0o700)
            for name, entry in sorted(files.items()):
                if source.getinfo(name).file_size != entry.size:
                    raise BackupError("content_size_mismatch")
                path = target / name
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with source.open(name) as data, open(path, "xb", opener=_private_opener) as output:
                    _copy_verified(data, output, entry)
        documents = _document_index(target / _DATABASE)
        if documents != {name: entry for name, entry in files.items() if name != _DATABASE}:
            raise BackupError("archive_inventory_mismatch")
    except (BadZipFile, CompressionError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, EOFError, RuntimeError) as exc:
        raise BackupError("invalid_archive") from exc
    except sqlite3.Error as exc:
        raise BackupError("database_integrity_failed") from exc
    except OSError as exc:
        raise BackupError("archive_io_failed") from exc
    return summary


def verify_backup(archive: Path, *, limits: BackupLimits = BackupLimits()) -> BackupSummary:
    """Verify archive paths, database contents, document inventory, and hashes."""
    with TemporaryDirectory(prefix="verify-report-backup-") as work:
        return _unpack_verified(archive, Path(work), limits)


def restore_backup(archive: Path, destination: Path, *, limits: BackupLimits = BackupLimits()) -> BackupSummary:
    """Verify and restore a backup into a newly created database/storage directory."""
    if os.path.lexists(destination):
        raise BackupError("destination_exists")
    try:
        with TemporaryDirectory(prefix=".restore-", dir=destination.parent) as work:
            root = Path(work)
            summary = _unpack_verified(archive, root, limits)
            destination.mkdir(mode=0o700)
            try:
                # Publish the database last so a ready database never points to missing files.
                (root / _STORAGE).rename(destination / _STORAGE)
                (root / _DATABASE).rename(destination / _DATABASE)
            except OSError:
                if (destination / _STORAGE).is_dir():
                    shutil.rmtree(destination / _STORAGE)
                destination.rmdir()
                raise
            return summary
    except FileExistsError as exc:
        raise BackupError("destination_exists") from exc
    except OSError as exc:
        raise BackupError("restore_failed") from exc
