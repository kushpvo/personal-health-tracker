"""Staged HTTP entry points for owner-scoped file ingestion and run status."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import insert, select

from app.db.v2_documents import Document
from app.db.v2_observations import ExtractionPage, ExtractionRun, MutationKey, ReportRevision
from app.services.v2_jobs import JobConflict, queue_run, write_transaction
from app.services.v2_upload import UploadError, store_document


def _failure(status: int, code: str) -> HTTPException:
    return HTTPException(status, detail={"code": code})


def _run_view(db, owner_id: int, report_id: int, run_id: int) -> dict:
    runs = ExtractionRun.__table__
    row = db.execute(select(runs).where(
        runs.c.owner_id == owner_id, runs.c.document_id == report_id, runs.c.id == run_id,
    )).mappings().one_or_none()
    if row is None:
        raise _failure(404, "run_not_found")
    draft_id = db.execute(select(ReportRevision.id).where(
        ReportRevision.owner_id == owner_id, ReportRevision.document_id == report_id,
        ReportRevision.run_id == run_id, ReportRevision.status == "draft",
    )).scalar_one_or_none()
    return {**{field: row[field] for field in (
        "id", "document_id", "base_revision_id", "status", "requested_at", "started_at", "finished_at",
        "parser_version", "ocr_version", "attempt_count", "error_code",
    )}, "draft_revision_id": draft_id}


def create_v2_ingest_router(
    *, engine, storage_root: Path, effective_owner, parser_version: str,
    max_bytes: int, max_pages: int, max_pixels_per_page: int,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2")

    @router.post("/reports")
    def upload(
        file: UploadFile = File(...), key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
        owner_id: int = Depends(effective_owner),
    ):
        try:
            receipt = store_document(engine, owner_id=owner_id, source=file.file, filename=file.filename or "",
                                     storage_dir=storage_root, key=key, parser_version=parser_version,
                                     max_bytes=max_bytes, max_pages=max_pages, max_pixels_per_page=max_pixels_per_page)
        except UploadError as exc:
            status = {"idempotency_key_reused": 409, "subject_not_found": 404, "file_too_large": 413,
                      "pdf_inspection_unavailable": 503}.get(exc.code, 422)
            raise _failure(status, exc.code) from exc
        return JSONResponse({"id": receipt.document_id}, status_code=receipt.status_code)

    @router.post("/reports/{report_id}/reprocess", status_code=202)
    def reprocess(report_id: int, key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
                  owner_id: int = Depends(effective_owner)):
        if not key.strip():
            raise _failure(422, "invalid_idempotency_key")
        digest = sha256(str(report_id).encode()).hexdigest()
        with write_transaction(engine) as db:
            if db.execute(select(Document.id).where(Document.owner_id == owner_id,
                                                    Document.id == report_id)).scalar_one_or_none() is None:
                raise _failure(404, "report_not_found")
            prior = db.execute(select(MutationKey.__table__).where(
                MutationKey.owner_id == owner_id, MutationKey.operation == "reprocess", MutationKey.key == key,
            )).mappings().one_or_none()
            if prior is not None:
                if prior["request_hash"] != digest:
                    raise _failure(409, "idempotency_key_reused")
                return json.loads(prior["response_json"])
            try:
                run_id = queue_run(db, owner_id=owner_id, document_id=report_id, parser_version=parser_version)
            except JobConflict as exc:
                raise _failure(409, exc.code) from exc
            response = _run_view(db, owner_id, report_id, run_id)
            db.execute(insert(MutationKey).values(
                owner_id=owner_id, operation="reprocess", key=key, request_hash=digest,
                document_id=report_id, response_status=202, response_json=json.dumps(response),
                created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            ))
            return response

    @router.get("/reports/{report_id}/runs/{run_id}")
    def run(report_id: int, run_id: int, owner_id: int = Depends(effective_owner)):
        with engine.connect() as db:
            db.exec_driver_sql("BEGIN")
            return _run_view(db, owner_id, report_id, run_id)

    @router.get("/reports/{report_id}/runs/{run_id}/pages/{page_number}")
    def page(report_id: int, run_id: int, page_number: int, owner_id: int = Depends(effective_owner)):
        with engine.connect() as db:
            row = db.execute(select(ExtractionPage.page_number, ExtractionPage.text_strategy, ExtractionPage.page_text)
                             .where(ExtractionPage.owner_id == owner_id, ExtractionPage.document_id == report_id,
                                    ExtractionPage.run_id == run_id, ExtractionPage.page_number == page_number)
                             ).mappings().one_or_none()
            if row is None:
                raise _failure(404, "page_not_found")
            return dict(row)

    return router
