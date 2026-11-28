from typing import List

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.auth import get_effective_user_id
from app.db.database import get_db
from app.db.models import Biomarker, Report, ReportResult, UnknownBiomarker
from app.schemas.schemas import ResolveUnknownInput, UnknownBiomarkerItem

router = APIRouter(prefix="/api/unknowns", tags=["unknowns"])


def _unresolved_results(db: Session, user_id: int):
    return db.query(ReportResult).filter(
        ReportResult.report_id.in_(select(Report.id).where(Report.user_id == user_id)),
        ReportResult.is_flagged_unknown.is_(True),
        ReportResult.biomarker_id.is_(None),
    )


def _unknown_items(db: Session, user_id: int):
    result_count = func.count(ReportResult.id)
    return (
        _unresolved_results(db, user_id)
        .join(UnknownBiomarker, UnknownBiomarker.raw_name == ReportResult.raw_name)
        .join(Report, Report.id == ReportResult.report_id)
        .with_entities(
            UnknownBiomarker.id,
            ReportResult.raw_name,
            case(
                (
                    func.min(ReportResult.unit) == func.max(ReportResult.unit),
                    func.min(ReportResult.unit),
                ),
                else_=None,
            ).label("raw_unit"),
            result_count.label("times_seen"),
            func.min(Report.uploaded_at).label("first_seen_at"),
            func.max(Report.uploaded_at).label("last_seen_at"),
        )
        .group_by(UnknownBiomarker.id, ReportResult.raw_name)
        .order_by(result_count.desc(), ReportResult.raw_name)
    )


@router.get("", response_model=List[UnknownBiomarkerItem])
def list_unknowns(
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    """Return unknown biomarker names still present in the effective user's reports."""
    return [
        UnknownBiomarkerItem(**row._mapping, resolved_biomarker_id=None)
        for row in _unknown_items(db, effective_user_id).all()
    ]


@router.patch("/{unknown_id}/resolve", response_model=UnknownBiomarkerItem)
def resolve_unknown(
    unknown_id: int,
    body: ResolveUnknownInput,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    unknown = (
        _unknown_items(db, effective_user_id)
        .filter(UnknownBiomarker.id == unknown_id)
        .first()
    )
    if unknown is None:
        raise HTTPException(status_code=404, detail="Unknown biomarker not found.")

    if db.get(Biomarker, body.biomarker_id) is None:
        raise HTTPException(status_code=404, detail="Biomarker not found.")

    updated = _unresolved_results(db, effective_user_id).filter(
        ReportResult.raw_name == unknown.raw_name,
    ).update(
        {
            ReportResult.biomarker_id: body.biomarker_id,
            ReportResult.is_flagged_unknown: False,
            ReportResult.human_matched: True,
        },
        synchronize_session=False,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Unknown biomarker not found.")

    db.commit()
    return UnknownBiomarkerItem(**unknown._mapping, resolved_biomarker_id=body.biomarker_id)
