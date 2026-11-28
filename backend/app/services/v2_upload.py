"""Bounded staging for uploaded reports before a document transaction."""

import hashlib
import json
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Iterator
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from sqlalchemy import insert, select

from app.db.v2_documents import Document, Subject
from app.db.v2_observations import MutationKey
from app.services.v2_jobs import queue_run, write_transaction


class UploadError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class StagedUpload:
    path: Path
    sha256: str
    size: int
    media_type: str
    page_count: int


@dataclass(frozen=True)
class UploadReceipt:
    document_id: int
    status_code: int


_IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "TIFF": "image/tiff", "BMP": "image/bmp"}


def store_document(
    engine, *, owner_id: int, source: BinaryIO, filename: str, storage_dir: Path,
    key: str, parser_version: str, max_bytes: int, max_pages: int, max_pixels_per_page: int,
) -> UploadReceipt:
    """Create a privately stored document and its initial job with owner-local deduplication."""
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not filename or len(filename) > 255 or any(ord(char) < 32 for char in filename):
        raise UploadError("invalid_filename")
    if not key.strip() or len(key) > 128:
        raise UploadError("invalid_idempotency_key")
    operation = "upload_document"
    target = None
    with stage_upload(source, storage_dir / ".staging", max_bytes=max_bytes, max_pages=max_pages,
                      max_pixels_per_page=max_pixels_per_page) as staged:
        payload = json.dumps([filename, staged.sha256], separators=(",", ":"))
        request_hash = hashlib.sha256(payload.encode()).hexdigest()
        try:
            with write_transaction(engine) as db:
                subject_id = db.execute(select(Subject.id).where(Subject.owner_id == owner_id)).scalar_one_or_none()
                if subject_id is None:
                    raise UploadError("subject_not_found")
                replay = db.execute(select(MutationKey.__table__).where(
                    MutationKey.owner_id == owner_id, MutationKey.operation == operation, MutationKey.key == key,
                )).mappings().one_or_none()
                if replay is not None:
                    if replay["request_hash"] != request_hash:
                        raise UploadError("idempotency_key_reused")
                    return UploadReceipt(replay["document_id"], replay["response_status"])

                document_id = db.execute(select(Document.id).where(
                    Document.owner_id == owner_id, Document.file_sha256 == staged.sha256,
                )).scalar_one_or_none()
                status = 200 if document_id is not None else 201
                now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                if document_id is None:
                    storage_key = f"reports/{uuid4().hex}"
                    destination = storage_dir / storage_key
                    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    staged.path.replace(destination)
                    target = destination
                    document_id = db.execute(insert(Document).values(
                        owner_id=owner_id, subject_id=subject_id, kind="file", original_filename=filename,
                        file_sha256=staged.sha256, storage_key=storage_key, media_type=staged.media_type,
                        file_bytes=staged.size, uploaded_at=now,
                    )).inserted_primary_key[0]
                    queue_run(db, owner_id=owner_id, document_id=document_id, parser_version=parser_version)
                db.execute(insert(MutationKey).values(
                    owner_id=owner_id, document_id=document_id, operation=operation, key=key,
                    request_hash=request_hash, response_json=json.dumps({"document_id": document_id}),
                    response_status=status, created_at=now,
                ))
        except Exception:
            if target is not None:
                target.unlink(missing_ok=True)
            raise
    return UploadReceipt(document_id, status)


@contextmanager
def stage_upload(
    source: BinaryIO, staging_dir: Path, *, max_bytes: int, max_pages: int, max_pixels_per_page: int,
) -> Iterator[StagedUpload]:
    """Stream, hash and inspect a file. Move the staged file before leaving to keep it."""
    if min(max_bytes, max_pages, max_pixels_per_page) <= 0:
        raise ValueError("Upload limits must be positive.")
    staging_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest, size = hashlib.sha256(), 0
    path = None
    try:
        with NamedTemporaryFile(dir=staging_dir, prefix="report-", delete=False) as staged:
            path = Path(staged.name)
            while chunk := source.read(min(64 * 1024, max_bytes - size + 1)):
                size += len(chunk)
                if size > max_bytes:
                    raise UploadError("file_too_large")
                staged.write(chunk)
                digest.update(chunk)
        if size == 0:
            raise UploadError("empty_file")
        media_type, pages = _inspect(path, max_pages, max_pixels_per_page)
        yield StagedUpload(path, digest.hexdigest(), size, media_type, pages)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def _inspect(path: Path, max_pages: int, max_pixels: int) -> tuple[str, int]:
    with path.open("rb") as stream:
        pdf = stream.read(5) == b"%PDF-"
    if pdf:
        return "application/pdf", _inspect_pdf(path, max_pages)
    try:
        with Image.open(path, formats=tuple(_IMAGE_TYPES)) as image:
            pages = getattr(image, "n_frames", 1)
            if not 1 <= pages <= max_pages:
                raise UploadError("too_many_pages")
            for page in range(pages):
                image.seek(page)
                if image.width * image.height > max_pixels:
                    raise UploadError("too_many_pixels")
                image.load()
            return _IMAGE_TYPES[image.format], pages
    except (UnidentifiedImageError, OSError, EOFError, Image.DecompressionBombError) as exc:
        raise UploadError("invalid_or_unsupported_file") from exc


def _inspect_pdf(path: Path, max_pages: int) -> int:
    try:
        result = subprocess.run(
            ["pdfinfo", str(path.resolve())], check=False, capture_output=True, timeout=10,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UploadError("pdf_inspection_unavailable") from exc
    if b"Incorrect password" in result.stderr or re.search(rb"(?m)^Encrypted:\s+yes\b", result.stdout):
        raise UploadError("encrypted_pdf")
    count = re.search(rb"(?m)^Pages:\s+([0-9]+)\s*$", result.stdout)
    if result.returncode or not count or len(count[1]) > 9 or int(count[1]) < 1:
        raise UploadError("invalid_pdf")
    pages = int(count[1])
    if pages > max_pages:
        raise UploadError("too_many_pages")
    return pages
