from datetime import date, datetime
from typing import List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.auth import get_current_user, get_effective_user_id
from app.db.database import get_db
from app.db.models import Biomarker, Report, ReportResult, User
from app.schemas.schemas import (
    BiomarkerDetail, BiomarkerInfo, BiomarkerListItem, BiomarkerSummary, ResultPoint,
    ChangeDefaultUnitInput,
)
from app.services.unit_converter import legacy_zone, convert_to_default_unit, pick_best_result

router = APIRouter(prefix="/api/biomarkers", tags=["biomarkers"])


def _to_result_point(result: ReportResult, biomarker: Biomarker) -> ResultPoint:
    value, unit = convert_to_default_unit(result.value, result.unit, biomarker)
    zone = "unknown"
    if not result.is_flagged_unknown:
        zone = legacy_zone(value, unit, biomarker)
    return ResultPoint(
        id=result.id,
        report_id=result.report_id,
        report_name=result.report.report_name if result.report else None,
        sample_date=result.report.sample_date if result.report else None,
        value=value,
        unit=unit,
        zone=zone,
    )


@router.get("/list", response_model=List[BiomarkerListItem])
def list_all_biomarkers(
    db: Session = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """All biomarkers alphabetically — for dropdowns. Must be before /{biomarker_id}."""
    biomarkers = db.query(Biomarker).order_by(Biomarker.name.asc()).all()
    return [
        BiomarkerListItem(
            id=b.id,
            name=b.name,
            category=b.category,
            default_unit=b.default_unit,
            alternate_units=b.alternate_units or [],
        )
        for b in biomarkers
    ]


@router.get("/summary", response_model=List[BiomarkerSummary])
def get_dashboard_summary(
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
    search: str = None,
    category: str = None,
):
    """
    Returns one entry per biomarker the user has data for.
    Each entry has the latest result and zone.
    """
    biomarkers_query = db.query(Biomarker)
    if category:
        biomarkers_query = biomarkers_query.filter(Biomarker.category == category)
    if search:
        biomarkers_query = biomarkers_query.filter(Biomarker.name.ilike(f"%{search}%"))
    biomarkers = biomarkers_query.all()
    summaries = []

    for b in biomarkers:
        results = (
            db.query(ReportResult)
            .filter(
                ReportResult.biomarker_id == b.id,
                ReportResult.is_flagged_unknown == False,
            )
            .join(Report)
            .filter(Report.user_id == effective_user_id)
            .order_by(Report.sample_date.desc(), Report.uploaded_at.desc())
            .all()
        )
        if not results:
            continue

        # Deduplicate per report
        by_report = {}
        for r in results:
            by_report.setdefault(r.report_id, []).append(r)

        deduped = []
        for group in by_report.values():
            chosen = pick_best_result(group, b)
            if chosen:
                deduped.append(chosen)

        if not deduped:
            continue

        deduped.sort(
            key=lambda r: (r.report.sample_date or date.min, r.report.uploaded_at or datetime.min),
            reverse=True,
        )

        latest = deduped[0]
        nv, nu = convert_to_default_unit(latest.value, latest.unit, b)
        zone = legacy_zone(nv, nu, b)

        trend_delta = None
        trend_alert = False
        if len(deduped) >= 2:
            prev = deduped[1]
            pv, pu = convert_to_default_unit(prev.value, prev.unit, b)
            prev_zone = legacy_zone(pv, pu, b)
            if pv != 0 and nu and nu == pu:
                trend_delta = round(((nv - pv) / abs(pv)) * 100, 1)
            trend_alert = (
                (trend_delta is not None and abs(trend_delta) >= 20)
                or (prev_zone != zone and "unknown" not in (prev_zone, zone))
            )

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
                latest_value=nv,
                latest_unit=nu,
                latest_date=latest.report.sample_date if latest.report else None,
                latest_zone=zone,
                result_count=len(deduped),
                trend_delta=trend_delta,
                trend_alert=trend_alert,
            )
        )

    return sorted(summaries, key=lambda s: s.biomarker.category or "")


@router.get("/{biomarker_id}", response_model=BiomarkerDetail)
def get_biomarker_detail(
    biomarker_id: int,
    db: Session = Depends(get_db),
    effective_user_id: int = Depends(get_effective_user_id),
):
    b = db.query(Biomarker).filter(Biomarker.id == biomarker_id).first()
    if not b:
        raise HTTPException(status_code=404, detail="Biomarker not found.")

    results = (
        db.query(ReportResult)
        .filter(
            ReportResult.biomarker_id == b.id,
            ReportResult.is_flagged_unknown == False,
        )
        .join(Report)
        .filter(Report.user_id == effective_user_id)
        .order_by(Report.sample_date.asc())
        .all()
    )

    # Deduplicate per report
    by_report = {}
    for r in results:
        by_report.setdefault(r.report_id, []).append(r)

    deduped = []
    for group in by_report.values():
        chosen = pick_best_result(group, b)
        if chosen:
            deduped.append(chosen)

    deduped.sort(
        key=lambda r: (r.report.sample_date or date.min, r.report.uploaded_at or datetime.min)
    )

    return BiomarkerDetail(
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
        results=[_to_result_point(r, b) for r in deduped],
    )


@router.patch("/{biomarker_id}/default-unit", response_model=BiomarkerInfo)
def change_default_unit(
    biomarker_id: int,
    body: ChangeDefaultUnitInput,
    _: User = Depends(get_current_user),
):
    raise HTTPException(status_code=403, detail="Changing the shared default unit is disabled.")
