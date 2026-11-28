import os
import uuid
from datetime import date as date_type
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile, File
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.auth import get_effective_user_id
from app.db.database import get_db
from app.db.models import Biomarker, Report, ReportResult
from app.schemas.schemas import (
    BiomarkerInfo,
    BiomarkerSummary,
    ReportListItem,
    ReportResultItem,
    ReportStatus,
    ReportUploadResponse,
    ReviewReportInput,
)
from app.services.pipeline import run_pipeline
from app.services.unit_converter import legacy_zone, convert_to_default_unit

router = APIRouter(prefix="/api/reports", tags=["reports"])

DATA_DIR = os.getenv("DATA_DIR", "./data")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "50"))
ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp"}


def _uploads_dir() -> str:
    os.makedirs(UPLOADS_DIR, exist_ok=True)
    return UPLOADS_DIR


@router.post("", response_model=ReportUploadResponse, status_code=201)
async def upload_report(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported file type '{suffix}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}",
        )

    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"File exceeds {MAX_UPLOAD_MB} MB limit."
        )

    stored_name = f"{uuid.uuid4()}{suffix}"
    file_path = os.path.join(_uploads_dir(), stored_name)
    with open(file_path, "wb") as f:
        f.write(content)

    report = Report(
        filename=stored_name,
        original_filename=file.filename or stored_name,
        file_path=file_path,
        status="pending",
        user_id=effective_user_id,
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    background_tasks.add_task(run_pipeline, report.id, db)

    return ReportUploadResponse(id=report.id, status=report.status)


@router.post("/manual", response_model=ReportUploadResponse, status_code=201)
def create_manual_report(
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = Report(
        filename="",
        original_filename="Manual Entry",
        file_path="",
        status="done",
        user_id=effective_user_id,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return ReportUploadResponse(id=report.id, status=report.status)


@router.get("", response_model=list[ReportListItem])
def list_reports(
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
    from_date: Optional[date_type] = None,
    to_date: Optional[date_type] = None,
):
    q = db.query(Report).filter(Report.user_id == effective_user_id)
    if from_date:
        q = q.filter(Report.sample_date >= from_date)
    if to_date:
        q = q.filter(Report.sample_date <= to_date)
    reports = q.order_by(Report.uploaded_at.desc()).all()
    items = []
    for r in reports:
        count = db.query(ReportResult).filter(ReportResult.report_id == r.id).count()
        items.append(
            ReportListItem(
                id=r.id,
                report_name=r.report_name,
                original_filename=r.original_filename,
                sample_date=r.sample_date,
                uploaded_at=r.uploaded_at,
                status=r.status,
                result_count=count,
                tags=r.tags,
            )
        )
    return items


@router.get("/{report_id}/status", response_model=ReportStatus)
def get_report_status(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    return ReportStatus(
        id=report.id, status=report.status, error_message=report.error_message
    )


@router.get("/{report_id}/download")
def download_report(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    if not os.path.exists(report.file_path):
        raise HTTPException(status_code=404, detail="File not found on disk.")
    return FileResponse(
        path=report.file_path,
        filename=report.original_filename,
        media_type="application/octet-stream",
    )


@router.delete("/{report_id}", status_code=204)
def delete_report(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    if os.path.exists(report.file_path):
        os.remove(report.file_path)
    db.delete(report)
    db.commit()


@router.get("/{report_id}/results", response_model=list[ReportResultItem])
def get_report_results(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    results = (
        db.query(ReportResult)
        .filter(ReportResult.report_id == report_id)
        .order_by(ReportResult.sort_order.asc().nullslast())
        .all()
    )
    return [
        ReportResultItem(
            id=r.id,
            raw_name=r.raw_name,
            value=r.value,
            unit=r.unit,
            is_flagged_unknown=r.is_flagged_unknown,
            human_matched=r.human_matched or False,
            sort_order=r.sort_order,
            biomarker_id=r.biomarker_id,
            biomarker_name=r.biomarker.name if r.biomarker else None,
            notes=r.notes,
        )
        for r in results
    ]


@router.get("/{report_id}/summary", response_model=list[BiomarkerSummary])
def get_report_summary(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    results = (
        db.query(ReportResult)
        .filter(
            ReportResult.report_id == report_id,
            ReportResult.biomarker_id.isnot(None),
            ReportResult.is_flagged_unknown == False,
        )
        .order_by(ReportResult.sort_order.asc().nullslast())
        .all()
    )

    seen = set()
    summaries = []
    for r in results:
        if r.biomarker_id in seen:
            continue
        seen.add(r.biomarker_id)
        b = r.biomarker
        if not b:
            continue
        value, unit = convert_to_default_unit(r.value, r.unit, b)
        zone = legacy_zone(value, unit, b)
        summaries.append(
            BiomarkerSummary(
                biomarker=BiomarkerInfo(
                    id=b.id,
                    name=b.name,
                    category=b.category,
                    default_unit=b.default_unit,
                    optimal_min=b.optimal_min,
                    optimal_max=b.optimal_max,
                    sufficient_min=b.sufficient_min,
                    sufficient_max=b.sufficient_max,
                    alternate_units=b.alternate_units or [],
                ),
                latest_value=value,
                latest_unit=unit,
                latest_date=report.sample_date,
                latest_zone=zone,
                result_count=1,
            )
        )
    return summaries


@router.post("/{report_id}/reprocess", status_code=409)
def reprocess_report(
    report_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")
    raise HTTPException(
        status_code=409,
        detail="OCR reprocessing is temporarily unavailable to protect saved results.",
    )


@router.put("/{report_id}/review", response_model=ReportStatus)
def submit_review(
    report_id: int,
    body: ReviewReportInput,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    report = db.query(Report).filter(Report.id == report_id).first()
    if not report or report.user_id != effective_user_id:
        raise HTTPException(status_code=404, detail="Report not found.")

    deleted_ids = set(body.deleted_result_ids)
    result_ids = deleted_ids | body.result_notes.keys() | {item.id for item in body.results}
    results_by_id = {result.id: result for result in report.results if result.id in result_ids}
    if result_ids != results_by_id.keys():
        raise HTTPException(status_code=422, detail="Review contains an invalid report result ID.")

    biomarker_ids = {
        item.biomarker_id for item in body.results if item.biomarker_id is not None
    } | {item.biomarker_id for item in body.new_results}
    biomarkers_by_id = {
        biomarker.id: biomarker
        for biomarker in db.query(Biomarker).filter(Biomarker.id.in_(biomarker_ids))
    }
    if biomarker_ids != biomarkers_by_id.keys():
        raise HTTPException(status_code=422, detail="Review contains an invalid biomarker ID.")

    report.report_name = body.report_name
    if body.sample_date:
        report.sample_date = body.sample_date

    if body.tags is not None:
        report.tags = body.tags

    # Delete removed rows
    for result_id in deleted_ids:
        db.delete(results_by_id[result_id])

    # Update existing rows
    for item in body.results:
        if item.id in deleted_ids:
            continue
        result = results_by_id[item.id]

        result.value = item.value
        result.unit = item.unit

        biomarker = None
        if item.biomarker_id is not None and result.biomarker_id != item.biomarker_id:
            biomarker = biomarkers_by_id[item.biomarker_id]
            result.biomarker_id = biomarker.id
            result.is_flagged_unknown = False
            result.human_matched = True
        elif result.biomarker_id is not None:
            biomarker = db.get(Biomarker, result.biomarker_id)

        if biomarker:
            converted_value, used_unit = convert_to_default_unit(
                result.value, result.unit, biomarker
            )
            result.value = converted_value
            result.unit = used_unit

    # Insert user-added rows
    for new_item in body.new_results:
        biomarker = biomarkers_by_id[new_item.biomarker_id]
        converted_value, used_unit = convert_to_default_unit(
            new_item.value, new_item.unit, biomarker
        )
        db.add(
            ReportResult(
                report_id=report_id,
                biomarker_id=biomarker.id,
                raw_name=biomarker.name,
                value=converted_value,
                unit=used_unit,
                is_flagged_unknown=False,
                human_matched=True,
            )
        )

    for result_id, note_text in body.result_notes.items():
        if result_id not in deleted_ids:
            results_by_id[result_id].notes = note_text

    db.commit()
    return ReportStatus(
        id=report.id, status=report.status, error_message=report.error_message
    )
