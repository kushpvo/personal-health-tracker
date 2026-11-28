import json
from zipfile import ZipFile

import pytest
from sqlalchemy import URL

from app.db.v2_backup_cli import main
from app.db.v2_base import create_v2_engine
from app.db.v2_schema import initialize_database


def test_backup_cli_round_trip_reports_only_summary_and_does_not_copy_settings(tmp_path, capsys):
    database = tmp_path / "synthetic.sqlite3"
    engine = create_v2_engine(URL.create("sqlite", database=str(database)))
    try:
        initialize_database(engine)
    finally:
        engine.dispose()
    storage = tmp_path / "uploads"
    storage.mkdir()
    (storage / ".env").write_text("TEST_TOKEN=synthetic-secret")
    archive = tmp_path / "backup.zip"
    restore = tmp_path / "restore"
    create_args = [
        "create", "--database", str(database), "--storage-root", str(storage), "--archive", str(archive),
    ]

    assert main(create_args) == 0
    created = json.loads(capsys.readouterr().out)
    assert created == {
        "operation": "create", "schema_version": 2, "document_files": 0, "total_bytes": database.stat().st_size,
    }
    with ZipFile(archive) as backup:
        assert set(backup.namelist()) == {"database.sqlite3", "manifest.json"}

    assert main(["verify", "--archive", str(archive)]) == 0
    assert json.loads(capsys.readouterr().out) == {**created, "operation": "verify"}

    restore_args = ["restore", "--archive", str(archive), "--destination", str(restore)]
    assert main(restore_args) == 0
    assert json.loads(capsys.readouterr().out) == {**created, "operation": "restore"}
    assert restore.joinpath("database.sqlite3").is_file()
    assert list(restore.joinpath("storage").iterdir()) == []

    assert main(create_args) == 1
    assert json.loads(capsys.readouterr().err) == {"operation": "create", "error": "destination_exists"}
    assert main(restore_args) == 1
    assert json.loads(capsys.readouterr().err) == {"operation": "restore", "error": "destination_exists"}


def test_cli_returns_safe_error_code_for_missing_archive(tmp_path, capsys):
    assert main(["verify", "--archive", str(tmp_path / "private-filename.zip")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {"operation": "verify", "error": "archive_io_failed"}


def test_restore_help_shows_explicit_destination_and_limits(capsys):
    with pytest.raises(SystemExit) as exit:
        main(["restore", "--help"])
    assert exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "--archive" in help_text and "--destination" in help_text
    assert "--max-files" in help_text and "--max-bytes" in help_text


def test_cli_rejects_nonpositive_limit_before_opening_archive(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit:
        main(["verify", "--archive", str(tmp_path / "missing.zip"), "--max-bytes", "0"])
    assert exit.value.code == 2
    assert "positive integer" in capsys.readouterr().err
