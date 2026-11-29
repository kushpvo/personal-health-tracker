"""Staged owner-scoped v2 report reads. The legacy app does not register this router."""

import os
from pathlib import Path
import re
import stat
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.engine import Engine
from starlette.background import BackgroundTask

from app.db.v2_documents import Document
from app.services.v2_results import export_csv, published_export


_COMPONENT = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,127}")
_PRIVATE = {"Cache-Control": "private, no-store"}
_CHUNK_BYTES = 128 * 1024


def _error(status_code, code, message, fields=()):
    return JSONResponse(
        {"error": {"code": code, "message": message, "fields": list(fields)}},
        status_code=status_code,
        headers=_PRIVATE,
    )


def _not_found():
    return _error(404, "report_not_found", "Report not found.")


def _open_stored_file(root: Path, key: str, expected_size: int):
    if not isinstance(key, str) or len(key) > 400:
        raise FileNotFoundError
    components = key.split("/")
    if any(not _COMPONENT.fullmatch(part) or part.endswith(".") for part in components):
        raise FileNotFoundError

    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(root, directory_flags)
    try:
        for part in components[:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        file = os.open(components[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(file)
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected_size:
            raise FileNotFoundError
        return os.fdopen(file, "rb")
    except BaseException:
        os.close(file)
        raise


def _chunks(source):
    with source:
        while chunk := source.read(_CHUNK_BYTES):
            yield chunk


def _attachment(filename):
    name = filename.replace("\\", "/").rsplit("/", 1)[-1] or "report"
    encoded = quote(name, safe="")
    if encoded == name:
        return f'attachment; filename="{name}"'
    return f"attachment; filename*=UTF-8''{encoded}"


def create_v2_reads_router(*, engine: Engine, storage_root: Path, effective_owner) -> APIRouter:
    """Create the staged v2 router using the caller's effective owner dependency."""
    router = APIRouter(prefix="/api/v2")
    storage_root = storage_root.resolve()

    def projection(owner_id, document_id=None):
        with engine.connect() as db:
            db.exec_driver_sql("BEGIN")
            return published_export(db, owner_id, document_id=document_id)

    @router.get("/reports/{report_id}/published")
    def get_published_report(report_id: int, owner_id: int = Depends(effective_owner)):
        if not 1 <= report_id < 2 ** 63:
            return _not_found()
        reports = projection(owner_id, report_id)["reports"]
        if not reports:
            return _not_found()
        return JSONResponse(reports[0]["revision"], headers=_PRIVATE)

    @router.get("/reports/{report_id}/download")
    def download_report(report_id: int, owner_id: int = Depends(effective_owner)):
        if not 1 <= report_id < 2 ** 63:
            return _not_found()
        with engine.connect() as db:
            row = db.execute(select(Document.storage_key, Document.original_filename, Document.file_bytes).where(
                Document.owner_id == owner_id, Document.id == report_id, Document.kind == "file",
            )).one_or_none()
        if row is None:
            return _not_found()

        disposition = _attachment(row.original_filename)
        try:
            source = _open_stored_file(storage_root, row.storage_key, row.file_bytes)
        except OSError:
            return _not_found()
        return StreamingResponse(
            _chunks(source), media_type="application/octet-stream", background=BackgroundTask(source.close),
            headers={
                **_PRIVATE, "Content-Disposition": disposition, "Content-Length": str(row.file_bytes),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/exports/observations")
    def get_observation_export(format: str = "json", owner_id: int = Depends(effective_owner)):
        if format not in ("json", "csv"):
            return _error(422, "invalid_format", "Use json or csv.", ({"path": "format", "code": "invalid_value"},))
        data = projection(owner_id)
        if format == "csv":
            return Response(export_csv(data), media_type="text/csv", headers={
                **_PRIVATE, "Content-Disposition": _attachment("observations.csv"),
            })
        return JSONResponse(data, headers=_PRIVATE)

    return router
