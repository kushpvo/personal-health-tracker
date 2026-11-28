from hashlib import sha256
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import stat
from zipfile import ZipFile, ZipInfo

from PIL import Image
import pytest
from sqlalchemy import URL, insert, select

from app.db.v2_base import create_v2_engine
from app.db.v2_documents import Document
from app.db.v2_observations import Observation, PendingFileDeletion, ReportRevision, RevisionObservation
from app.db.v2_schema import initialize_database
from app.services.v2_backup import BackupError, BackupLimits, create_backup, restore_backup, verify_backup
from app.services.v2_publication import InterpretationDraft, confirm_revision
from app.services.v2_results import published_export


NOW = "2025-04-01T00:00:00Z"
DATE = json.dumps({
    "value": None, "precision": "unknown", "origin": "unknown", "raw_text": None, "evidence_id": None,
})
DOCUMENT_MEMBER = "storage/reports/synthetic"
DB_MEMBER = "database.sqlite3"


@pytest.fixture
def synthetic_backup(tmp_path):
    database = tmp_path / "source.sqlite3"
    storage = tmp_path / "uploads"
    storage.joinpath("reports").mkdir(parents=True)
    buffer = BytesIO()
    with Image.new("RGB", (10, 20), color="white") as image:
        image.save(buffer, format="PNG")
    original = buffer.getvalue()
    storage.joinpath("reports", "synthetic").write_bytes(original)
    storage.joinpath("reports", "stale").write_bytes(b"stale file outside the live document inventory")

    engine = create_v2_engine(URL.create("sqlite", database=str(database)))
    try:
        initialize_database(engine)
        with engine.begin() as db:
            assert db.exec_driver_sql("PRAGMA journal_mode = WAL").scalar_one() == "wal"
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'synthetic', 'unused', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1)")
            db.execute(insert(Document).values(
                id=11, owner_id=1, subject_id=1, kind="file", uploaded_at=NOW,
                original_filename="synthetic.png", file_sha256=sha256(original).hexdigest(),
                storage_key="reports/synthetic", media_type="image/png", file_bytes=len(original),
            ))
            db.execute(insert(PendingFileDeletion).values(storage_key="reports/stale", queued_at=NOW))
            db.execute(insert(Observation).values(
                id=51, owner_id=1, document_id=11, created_at=NOW,
            ))
            db.execute(insert(ReportRevision).values(
                id=71, owner_id=1, document_id=11, revision_number=1, status="draft",
                title="Synthetic laboratory", report_date=DATE, collection_date=DATE, tags="[]",
                created_at=NOW, reason="synthetic",
            ))
            reviewed = {
                "label": "Fictional marker",
                "value": {
                    "kind": "numeric", "decimal": "5.00000000000000000001", "comparator": "<", "text": None,
                },
                "reported_interval": {"state": "absent", "text": None, "unit_id": None, "bounds": None},
            }
            db.execute(insert(RevisionObservation).values(
                owner_id=1, document_id=11, revision_id=71, observation_id=51,
                position=1, disposition="included", reviewed=json.dumps(reviewed),
            ))

        confirm_revision(
            engine, owner_id=1, actor_id=1, document_id=11, expected_draft_id=71,
            expected_active_revision_id=None, reason="synthetic", key="confirmed",
            interpret=lambda *_: InterpretationDraft("unknown", "unmapped_concept", "test", {}),
        )
        with engine.begin() as db:
            db.execute(insert(ReportRevision).values(
                id=72, owner_id=1, document_id=11, revision_number=2, status="draft", base_revision_id=71,
                parent_revision_id=71, title="Synthetic edit draft", report_date=DATE, collection_date=DATE,
                tags="[]", created_at=NOW, reason="synthetic edit",
            ))
        archive = tmp_path / "backup.zip"
        yield engine, database, storage, archive, original
    finally:
        engine.dispose()


def test_backup_restore_preserves_revisions_exact_values_and_document_bytes(synthetic_backup, tmp_path):
    engine, database, storage, archive, original = synthetic_backup
    assert Path(str(database) + "-wal").exists()
    summary = create_backup(database, storage, archive)
    assert summary.document_files == 1
    assert summary.schema_version == 2
    assert archive.stat().st_mode & 0o077 == 0
    assert verify_backup(archive) == summary
    with ZipFile(archive) as result:
        assert set(result.namelist()) == {"manifest.json", DB_MEMBER, DOCUMENT_MEMBER}
        assert result.read(DOCUMENT_MEMBER) == original

    restored = tmp_path / "restore"
    assert restore_backup(archive, restored) == summary
    assert restored.joinpath(DOCUMENT_MEMBER).read_bytes() == original
    assert not restored.joinpath("storage", "reports", "stale").exists()
    assert storage.joinpath("reports", "stale").exists()
    restored_engine = create_v2_engine(URL.create("sqlite", database=str(restored / DB_MEMBER)))
    try:
        initialize_database(restored_engine)
        with restored_engine.connect() as copy, engine.connect() as source:
            assert published_export(copy, 1) == published_export(source, 1)
            raw_value = published_export(copy, 1)["reports"][0]["revision"]["observations"][0]["reviewed"]["value"]
            assert raw_value["decimal"] == "5.00000000000000000001"
            assert raw_value["comparator"] == "<"
            historical = copy.execute(select(ReportRevision.status).order_by(ReportRevision.id)).scalars().all()
            assert historical == ["confirmed", "draft"]
            assert copy.execute(select(PendingFileDeletion.storage_key)).scalar_one() == "reports/stale"
    finally:
        restored_engine.dispose()


def test_backup_and_restore_refuse_existing_paths_without_replacing_contents(synthetic_backup, tmp_path):
    _, database, storage, archive, _ = synthetic_backup
    create_backup(database, storage, archive)
    original_archive = archive.read_bytes()
    with pytest.raises(BackupError, match="destination_exists"):
        create_backup(database, storage, archive)
    assert archive.read_bytes() == original_archive

    target = tmp_path / "existing"
    target.mkdir()
    marker = target / "preserve.txt"
    marker.write_text("keep me")
    with pytest.raises(BackupError, match="destination_exists"):
        restore_backup(archive, target)
    assert marker.read_text() == "keep me"

    broken_link = tmp_path / "broken"
    broken_link.symlink_to(tmp_path / "absent")
    with pytest.raises(BackupError, match="destination_exists"):
        restore_backup(archive, broken_link)
    assert broken_link.is_symlink()


def test_backup_rejects_changed_or_missing_file_without_creating_final_archive(synthetic_backup):
    _, database, storage, archive, original = synthetic_backup
    document = storage / "reports/synthetic"
    document.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    with pytest.raises(BackupError, match="content_hash_mismatch"):
        create_backup(database, storage, archive)
    assert not archive.exists()
    document.unlink()
    with pytest.raises(BackupError, match="backup_input_missing"):
        create_backup(database, storage, archive)
    assert not archive.exists()


def _read_archive(archive):
    with ZipFile(archive) as source:
        return {name: source.read(name) for name in source.namelist()}


def _write_archive(path, data):
    with ZipFile(path, "w") as destination:
        for name, value in data.items():
            destination.writestr(name, value)


def test_restore_checks_content_hash_and_configured_limits(synthetic_backup, tmp_path):
    _, database, storage, archive, _ = synthetic_backup
    create_backup(database, storage, archive)
    with pytest.raises(BackupError, match="archive_limits_exceeded"):
        verify_backup(archive, limits=BackupLimits(max_files=1))
    entries = _read_archive(archive)
    entries[DOCUMENT_MEMBER] = bytes(len(entries[DOCUMENT_MEMBER]))
    _write_archive(archive, entries)
    destination = tmp_path / "failed-restore"
    with pytest.raises(BackupError, match="content_hash_mismatch"):
        restore_backup(archive, destination)
    assert not destination.exists()


@pytest.mark.parametrize("kind", ["traversal", "case_collision", "symbolic_link"])
def test_restore_rejects_unsafe_archive_members(synthetic_backup, tmp_path, kind):
    _, database, storage, archive, _ = synthetic_backup
    create_backup(database, storage, archive)
    entries = _read_archive(archive)
    if kind == "symbolic_link":
        link = ZipInfo(DOCUMENT_MEMBER)
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        entries[link] = entries.pop(DOCUMENT_MEMBER)
        error = "invalid_archive"
    else:
        name = "storage/../../outside" if kind == "traversal" else DOCUMENT_MEMBER.upper().replace("STORAGE/", "storage/")
        entries[name] = b"untrusted"
        manifest = json.loads(entries["manifest.json"])
        manifest["files"].append({"path": name, "size": len(entries[name]), "sha256": sha256(entries[name]).hexdigest()})
        entries["manifest.json"] = json.dumps(manifest).encode()
        error = "unsafe_archive_path"
    _write_archive(archive, entries)
    with pytest.raises(BackupError, match=error):
        restore_backup(archive, tmp_path / "unsafe")
    assert not (tmp_path / "unsafe").exists()
    assert not (tmp_path / "outside").exists()


@pytest.mark.parametrize(("alteration", "code"), [
    ("PRAGMA user_version = 3", "unsupported_schema"),
    ("DROP TRIGGER keep_v2_observations", "unsupported_schema"),
    ("INSERT INTO subjects (owner_id) VALUES (999)", "database_integrity_failed"),
])
def test_restore_validates_database_even_with_updated_archive_hash(synthetic_backup, tmp_path, alteration, code):
    _, database, storage, archive, _ = synthetic_backup
    create_backup(database, storage, archive)
    entries = _read_archive(archive)
    foreign = tmp_path / "modified.db"
    foreign.write_bytes(entries[DB_MEMBER])
    with closing(sqlite3.connect(foreign)) as db:
        db.execute(alteration)
        db.commit()
    entries[DB_MEMBER] = foreign.read_bytes()
    manifest = json.loads(entries["manifest.json"])
    manifest_db = next(record for record in manifest["files"] if record["path"] == DB_MEMBER)
    manifest_db.update(size=len(entries[DB_MEMBER]), sha256=sha256(entries[DB_MEMBER]).hexdigest())
    entries["manifest.json"] = json.dumps(manifest).encode()
    _write_archive(archive, entries)

    with pytest.raises(BackupError, match=code):
        restore_backup(archive, tmp_path / "unsupported")
    assert not (tmp_path / "unsupported").exists()


def test_restore_cross_checks_document_inventory_against_database(synthetic_backup, tmp_path):
    _, database, storage, archive, _ = synthetic_backup
    create_backup(database, storage, archive)
    entries = _read_archive(archive)
    entries.pop(DOCUMENT_MEMBER)
    manifest = json.loads(entries["manifest.json"])
    manifest["files"] = [record for record in manifest["files"] if record["path"] != DOCUMENT_MEMBER]
    entries["manifest.json"] = json.dumps(manifest).encode()
    _write_archive(archive, entries)

    with pytest.raises(BackupError, match="archive_inventory_mismatch"):
        restore_backup(archive, tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
