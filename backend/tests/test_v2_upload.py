from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select

from app.db.v2_base import create_v2_engine
from app.db.v2_observations import ExtractionRun
from app.db.v2_schema import initialize_database
from app.services.v2_upload import UploadError, stage_upload, store_document


def test_uses_file_content_and_cleans_up_when_database_write_fails(tmp_path):
    stream = BytesIO()
    Image.new("RGB", (3, 2)).save(stream, format="PNG")
    content = stream.getvalue()
    stream.seek(0)
    with pytest.raises(RuntimeError, match="write failed"):
        with stage_upload(stream, tmp_path, max_bytes=4096, max_pages=1, max_pixels_per_page=10) as file:
            assert file.path.read_bytes() == content
            assert (file.media_type, file.page_count, file.sha256) == (
                "image/png", 1, sha256(content).hexdigest(),
            )
            raise RuntimeError("write failed")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("data", "limit", "code"), [
    (b"12345", 4, "file_too_large"),
    (b"", 4, "empty_file"),
    (b"unknown", 8, "invalid_or_unsupported_file"),
])
def test_bad_upload_leaves_no_staged_file(tmp_path, data, limit, code):
    with pytest.raises(UploadError, match=code):
        with stage_upload(BytesIO(data), tmp_path, max_bytes=limit, max_pages=1, max_pixels_per_page=10):
            pytest.fail("Bad upload reached the caller")
    assert list(tmp_path.iterdir()) == []


def test_duplicate_upload_is_scoped_and_creates_one_job_per_document(tmp_path):
    engine = create_v2_engine(f"sqlite:///{tmp_path / 'upload.sqlite'}")
    initialize_database(engine)
    try:
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO users (id, username, hashed_password, role, is_active) VALUES "
                "(1, 'first', 'test', 'user', 1), (2, 'second', 'test', 'user', 1)"
            )
            db.exec_driver_sql("INSERT INTO subjects (id, owner_id) VALUES (1, 1), (2, 2)")
        stream = BytesIO()
        Image.new("RGB", (3, 2)).save(stream, format="PNG")
        image = stream.getvalue()

        def upload(owner, key, name="source.png"):
            return store_document(engine, owner_id=owner, source=BytesIO(image), filename=name,
                                  storage_dir=tmp_path / "storage", key=key, parser_version="test",
                                  max_bytes=4096, max_pages=1, max_pixels_per_page=10)

        first = upload(1, "first")
        assert first.status_code == 201
        assert upload(1, "first") == first
        duplicate = upload(1, "second")
        assert (duplicate.document_id, duplicate.status_code) == (first.document_id, 200)
        with pytest.raises(UploadError, match="idempotency_key_reused"):
            upload(1, "first", "different.png")
        other = upload(2, "first")
        assert other.status_code == 201 and other.document_id != first.document_id
        with engine.connect() as db:
            assert db.execute(select(ExtractionRun.owner_id).order_by(ExtractionRun.id)).scalars().all() == [1, 2]
        assert len(list((tmp_path / "storage" / "reports").iterdir())) == 2
    finally:
        engine.dispose()
