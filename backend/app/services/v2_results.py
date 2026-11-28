"""Shared owner-scoped projection for confirmed reports and result exports."""

import csv
from io import StringIO
import json

from sqlalchemy import and_, select

from app.db.v2_documents import Document
from app.db.v2_observations import Interpretation, Observation, ReportRevision, RevisionObservation


def published_export(db, owner_id: int, *, document_id: int | None = None) -> dict:
    documents = Document.__table__
    revisions = ReportRevision.__table__
    scope = (documents.c.owner_id == owner_id, revisions.c.status == "confirmed")
    if document_id is not None:
        scope += (documents.c.id == document_id,)
    reports = db.execute(select(
        revisions, documents.c.kind, documents.c.original_filename, documents.c.uploaded_at,
    ).join(documents, and_(documents.c.owner_id == revisions.c.owner_id,
                           documents.c.id == revisions.c.document_id)).where(*scope).order_by(
        revisions.c.collection_day.desc().nulls_last(), revisions.c.id,
    )).mappings().all()

    result = []
    for row in reports:
        revision = {field: row[field] for field in (
            "id", "document_id", "revision_number", "run_id", "parent_revision_id", "base_revision_id", "status",
            "created_at", "reason", "confirmed_at", "confirmation_reason", "closed_at", "close_reason", "title", "lab",
        )}
        revision.update({field: json.loads(row[field]) for field in ("report_date", "collection_date", "tags")})
        revision["observations"] = _published_observations(db, owner_id, row["document_id"], row["id"])
        result.append({"report": {
            "id": row["document_id"], "kind": row["kind"], "original_filename": row["original_filename"],
            "uploaded_at": row["uploaded_at"], "active_revision_id": row["id"], "draft_revision_id": None,
            "latest_run": None,
        }, "revision": revision})
    return {"schema_version": 2, "reports": result}


def _published_observations(db, owner_id: int, document_id: int, revision_id: int) -> list[dict]:
    rows = RevisionObservation.__table__
    original = Observation.__table__
    interpretations = Interpretation.__table__
    observations = db.execute(select(
        rows, original.c.raw, original.c.run_id, original.c.page_id,
        interpretations.c.status.label("computed_status"), interpretations.c.reason.label("computed_reason"),
        interpretations.c.engine_version, interpretations.c.applied_interval, interpretations.c.collection_context,
        interpretations.c.interpreted_at,
    ).join(original, and_(original.c.owner_id == rows.c.owner_id, original.c.document_id == rows.c.document_id,
                          original.c.id == rows.c.observation_id)).outerjoin(interpretations, and_(
        interpretations.c.owner_id == rows.c.owner_id, interpretations.c.document_id == rows.c.document_id,
        interpretations.c.revision_id == rows.c.revision_id, interpretations.c.revision_observation_id == rows.c.id,
    )).where(rows.c.owner_id == owner_id, rows.c.document_id == document_id, rows.c.revision_id == revision_id,
             rows.c.disposition == "included").order_by(rows.c.position)).mappings().all()
    result = []
    for row in observations:
        if row["computed_status"] is None:
            raise RuntimeError("A published observation is missing its interpretation.")
        result.append({
            "observation_id": row["observation_id"], "revision_observation_id": row["id"],
            "position": row["position"], "disposition": row["disposition"], "exclusion_reason": row["exclusion_reason"],
            "concept_id": row["concept_id"], "concept_code_id": row["concept_code_id"],
            "run_id": row["run_id"], "page_id": row["page_id"], "raw": _load(row["raw"]),
            "reviewed": json.loads(row["reviewed"]), "normalization": _load(row["normalization"]),
            "interpretation": {"status": row["computed_status"], "reason": row["computed_reason"],
                               "engine_version": row["engine_version"], "interpreted_at": row["interpreted_at"],
                               "applied_interval": _load(row["applied_interval"]),
                               "collection_context": json.loads(row["collection_context"])},
        })
    return result


def _load(value: str | None):
    return json.loads(value) if value is not None else None


def _spreadsheet_text(value: str | None) -> str:
    if not value:
        return ""
    if value[0] in "\t\r\n" or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_csv(projection: dict) -> str:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("schema_version", "report_id", "revision_id", "observation_id", "concept_id",
                     "collection_date", "source_label", "source_value", "source_unit", "reported_flag",
                     "reviewed_value", "comparator", "normalized_value", "status", "reason",
                     "source_evidence_json", "reviewed_json", "normalization_json", "interpretation_json"))
    for document in projection["reports"]:
        revision = document["revision"]
        for observation in revision["observations"]:
            raw = observation["raw"] or {}
            reviewed = observation["reviewed"]
            value = reviewed["value"]
            normalized = observation["normalization"] or {}
            normalized_value = normalized.get("value") or {}
            interpretation = observation["interpretation"]
            writer.writerow((
                projection["schema_version"], document["report"]["id"], revision["id"],
                observation["observation_id"], observation["concept_id"], revision["collection_date"]["value"],
                *(_spreadsheet_text(raw.get(field)) for field in ("label", "value_text", "unit_text", "flag_text")),
                value.get("decimal") if value["kind"] == "numeric" else _spreadsheet_text(value.get("text")),
                value.get("comparator"), normalized_value.get("decimal"),
                interpretation["status"], interpretation["reason"],
                *(json.dumps(observation[field], ensure_ascii=False, sort_keys=True)
                  for field in ("raw", "reviewed", "normalization", "interpretation")),
            ))
    return output.getvalue()
