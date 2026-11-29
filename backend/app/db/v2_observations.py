"""Extraction evidence and publication snapshots for the staged v2 database."""

from sqlalchemy import (
    CheckConstraint, Column, DDL, ForeignKey, ForeignKeyConstraint, Index, Integer,
    String, Text, UniqueConstraint, event, text,
)

from app.db.v2_base import V2Base
from app.db.v2_documents import Document


def _document_fk():
    return ForeignKeyConstraint(
        ("owner_id", "document_id"), ("documents.owner_id", "documents.id"),
        ondelete="CASCADE",
    )


def _owned_fk(table, local_id, *, local_scope=(), remote_scope=()):
    return ForeignKeyConstraint(
        ("owner_id", "document_id", *local_scope, local_id),
        (f"{table}.owner_id", f"{table}.document_id", *[f"{table}.{name}" for name in remote_scope], f"{table}.id"),
        deferrable=True, initially="DEFERRED",
    )


def _json_check(column, kind="object", *, optional=False):
    valid = f"CASE WHEN json_valid({column}) THEN json_type({column}) = '{kind}' ELSE 0 END"
    return CheckConstraint(f"{column} IS NULL OR ({valid})" if optional else valid)


class ExtractionRun(V2Base):
    __tablename__ = "extraction_runs"
    __table_args__ = (
        UniqueConstraint("owner_id", "document_id", "id"),
        _document_fk(),
        _owned_fk("report_revisions", "base_revision_id"),
        Index("uq_v2_live_run", "document_id", unique=True, sqlite_where=text("status IN ('queued', 'running')")),
        Index("ix_v2_run_status_lease", "status", "lease_expires_at"),
        Index("ix_v2_run_document_requested", "owner_id", "document_id", "requested_at"),
        Index("ix_v2_run_base_revision", "owner_id", "document_id", "base_revision_id"),
        CheckConstraint("attempt_count >= 0"),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL AND finished_at IS NULL "
            "AND lease_token IS NULL AND lease_expires_at IS NULL AND error_code IS NULL) OR "
            "(status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL "
            "AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL AND error_code IS NULL) OR "
            "(status IN ('succeeded', 'failed') AND started_at IS NOT NULL AND finished_at IS NOT NULL "
            "AND lease_token IS NULL AND lease_expires_at IS NULL AND "
            "((status = 'succeeded' AND error_code IS NULL) OR "
            "(status = 'failed' AND error_code IS NOT NULL AND length(trim(error_code)) > 0)))",
            name="ck_v2_run_status_fields",
        ),
        _json_check("metadata", optional=True),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    base_revision_id = Column(Integer)
    status = Column(String, nullable=False)
    requested_at = Column(String, nullable=False)
    started_at = Column(String)
    finished_at = Column(String)
    parser_version = Column(String, nullable=False)
    ocr_version = Column(String)
    attempt_count = Column(Integer, nullable=False)
    lease_token = Column(String)
    lease_expires_at = Column(String)
    error_code = Column(String)
    extraction_metadata = Column("metadata", Text)


class ExtractionPage(V2Base):
    __tablename__ = "extraction_pages"
    __table_args__ = (
        UniqueConstraint("owner_id", "document_id", "run_id", "id"),
        UniqueConstraint("run_id", "page_number"),
        _document_fk(),
        _owned_fk("extraction_runs", "run_id"),
        Index("ix_v2_page_run", "owner_id", "document_id", "run_id"),
        CheckConstraint("page_number >= 1"),
        CheckConstraint("text_strategy IN ('embedded', 'ocr')"),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    run_id = Column(Integer, nullable=False)
    page_number = Column(Integer, nullable=False)
    text_strategy = Column(String, nullable=False)
    page_text = Column(Text, nullable=False)


class Observation(V2Base):
    __tablename__ = "observations"
    __table_args__ = (
        UniqueConstraint("owner_id", "document_id", "id"),
        UniqueConstraint("run_id", "ordinal"),
        _document_fk(),
        _owned_fk("extraction_runs", "run_id"),
        _owned_fk("extraction_pages", "page_id", local_scope=("run_id",), remote_scope=("run_id",)),
        Index("ix_v2_observation_page", "owner_id", "document_id", "run_id", "page_id"),
        CheckConstraint(
            "(run_id IS NULL AND page_id IS NULL AND ordinal IS NULL AND raw IS NULL) OR "
            "(run_id IS NOT NULL AND page_id IS NOT NULL AND ordinal IS NOT NULL AND ordinal >= 1 AND raw IS NOT NULL)",
            name="ck_v2_observation_extraction_fields",
        ),
        _json_check("raw", optional=True),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    run_id = Column(Integer)
    page_id = Column(Integer)
    ordinal = Column(Integer)
    raw = Column(Text)
    created_at = Column(String, nullable=False)


class ReportRevision(V2Base):
    __tablename__ = "report_revisions"
    __table_args__ = (
        UniqueConstraint("owner_id", "document_id", "id"),
        UniqueConstraint("document_id", "revision_number"),
        _document_fk(),
        _owned_fk("extraction_runs", "run_id"),
        _owned_fk("report_revisions", "parent_revision_id"),
        _owned_fk("report_revisions", "base_revision_id"),
        Index("uq_v2_open_draft", "document_id", unique=True, sqlite_where=text("status = 'draft'")),
        Index("uq_v2_active_revision", "document_id", unique=True, sqlite_where=text("status = 'confirmed'")),
        Index("ix_v2_revision_document_status", "owner_id", "document_id", "status"),
        Index("ix_v2_revision_run", "owner_id", "document_id", "run_id"),
        Index("ix_v2_revision_parent", "owner_id", "document_id", "parent_revision_id"),
        Index("ix_v2_revision_base", "owner_id", "document_id", "base_revision_id"),
        Index("ix_v2_revision_confirmed_day", "owner_id", "collection_day", "id", sqlite_where=text("status = 'confirmed'")),
        CheckConstraint("revision_number >= 1"),
        CheckConstraint("parent_revision_id IS NULL OR parent_revision_id <> id"),
        CheckConstraint("base_revision_id IS NULL OR base_revision_id <> id"),
        CheckConstraint(
            "status IN ('draft', 'draft_archived', 'confirmed', 'superseded', 'rejected')",
            name="ck_v2_revision_status",
        ),
        CheckConstraint(
            "(status IN ('confirmed', 'superseded') AND confirmed_at IS NOT NULL AND confirmation_reason IS NOT NULL) OR "
            "(status IN ('draft', 'draft_archived', 'rejected') AND confirmed_at IS NULL "
            "AND confirmed_by_user_id IS NULL AND confirmation_reason IS NULL)",
            name="ck_v2_revision_confirmation",
        ),
        CheckConstraint(
            "(status IN ('draft_archived', 'superseded', 'rejected') AND closed_at IS NOT NULL AND close_reason IS NOT NULL) OR "
            "(status IN ('draft', 'confirmed') AND closed_at IS NULL AND closed_by_user_id IS NULL AND close_reason IS NULL)",
            name="ck_v2_revision_closure",
        ),
        _json_check("report_date"),
        _json_check("collection_date"),
        _json_check("tags", "array"),
        CheckConstraint(
            "CASE WHEN json_valid(collection_date) THEN collection_day IS "
            "(CASE WHEN json_extract(collection_date, '$.precision') = 'day' "
            "THEN json_extract(collection_date, '$.value') END) ELSE 0 END",
            name="ck_v2_revision_collection_day",
        ),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    run_id = Column(Integer)
    revision_number = Column(Integer, nullable=False)
    parent_revision_id = Column(Integer)
    base_revision_id = Column(Integer)
    status = Column(String, nullable=False)
    title = Column(String, nullable=False)
    lab = Column(String)
    report_date = Column(Text, nullable=False)
    collection_date = Column(Text, nullable=False)
    collection_day = Column(String)
    tags = Column(Text, nullable=False)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    created_at = Column(String, nullable=False)
    reason = Column(Text, nullable=False)
    confirmed_at = Column(String)
    confirmed_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    confirmation_reason = Column(Text)
    closed_at = Column(String)
    closed_by_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    close_reason = Column(Text)


class RevisionObservation(V2Base):
    __tablename__ = "revision_observations"
    __table_args__ = (
        UniqueConstraint("owner_id", "document_id", "revision_id", "id"),
        UniqueConstraint("revision_id", "observation_id"),
        UniqueConstraint("revision_id", "position"),
        _document_fk(),
        _owned_fk("report_revisions", "revision_id"),
        _owned_fk("observations", "observation_id"),
        ForeignKeyConstraint(("concept_id", "concept_code_id"), ("concept_codes.concept_id", "concept_codes.id")),
        Index("ix_v2_revision_observation_source", "owner_id", "document_id", "observation_id"),
        Index(
            "ix_v2_revision_observation_trend", "owner_id", "concept_id", "revision_id",
            sqlite_where=text("disposition = 'included' AND concept_id IS NOT NULL"),
        ),
        CheckConstraint("position >= 1"),
        CheckConstraint("concept_code_id IS NULL OR concept_id IS NOT NULL"),
        CheckConstraint(
            "(disposition = 'included' AND exclusion_reason IS NULL) OR "
            "(disposition = 'excluded' AND exclusion_reason IS NOT NULL AND length(trim(exclusion_reason)) > 0)",
            name="ck_v2_observation_exclusion",
        ),
        _json_check("reviewed"),
        _json_check("normalization", optional=True),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    revision_id = Column(Integer, nullable=False)
    observation_id = Column(Integer, nullable=False)
    position = Column(Integer, nullable=False)
    disposition = Column(String, nullable=False)
    exclusion_reason = Column(Text)
    concept_id = Column(Integer, ForeignKey("test_concepts.id"))
    concept_code_id = Column(Integer)
    reviewed = Column(Text, nullable=False)
    normalization = Column(Text)


class Interpretation(V2Base):
    __tablename__ = "interpretations"
    __table_args__ = (
        _document_fk(),
        _owned_fk("report_revisions", "revision_id"),
        _owned_fk(
            "revision_observations", "revision_observation_id",
            local_scope=("revision_id",), remote_scope=("revision_id",),
        ),
        Index("ix_v2_interpretation_revision", "owner_id", "document_id", "revision_id"),
        CheckConstraint(
            "(status IN ('below', 'within', 'above') AND reason = 'classified' AND applied_interval IS NOT NULL) OR "
            "(status = 'unknown' AND reason IN ('missing_interval', 'unmapped_concept', 'missing_context', 'ambiguous_interval') "
            "AND applied_interval IS NULL) OR "
            "(status = 'indeterminate' AND reason IN ('unparsed_reported_interval', 'cleared_reported_interval', "
            "'unit_unknown', 'conversion_unsupported', 'conversion_ambiguous', 'censored_overlap')) OR "
            "(status = 'not_applicable' AND reason = 'qualitative_result' AND applied_interval IS NULL)",
            name="ck_v2_interpretation_status_reason",
        ),
        _json_check("applied_interval", optional=True),
        _json_check("collection_context"),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    revision_id = Column(Integer, nullable=False)
    revision_observation_id = Column(Integer, nullable=False, unique=True)
    status = Column(String, nullable=False)
    reason = Column(String, nullable=False)
    engine_version = Column(String, nullable=False)
    applied_interval = Column(Text)
    collection_context = Column(Text, nullable=False)
    interpreted_at = Column(String, nullable=False)


class MutationKey(V2Base):
    __tablename__ = "mutation_keys"
    __table_args__ = (
        UniqueConstraint("owner_id", "operation", "key"),
        _document_fk(),
        Index("ix_v2_mutation_document", "owner_id", "document_id"),
        CheckConstraint("response_status >= 200 AND response_status < 300"),
        _json_check("response_json"),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    operation = Column(String, nullable=False)
    key = Column(String, nullable=False)
    request_hash = Column(String, nullable=False)
    document_id = Column(Integer, nullable=False)
    response_json = Column(Text, nullable=False)
    response_status = Column(Integer, nullable=False)
    created_at = Column(String, nullable=False)


class PendingFileDeletion(V2Base):
    __tablename__ = "pending_file_deletions"

    id = Column(Integer, primary_key=True)
    storage_key = Column(String, nullable=False, unique=True)
    queued_at = Column(String, nullable=False)


def _register_trigger(model, name, timing, condition, action):
    table = model.__table__
    when = f" WHEN {condition}" if condition else ""
    ddl = DDL(f"CREATE TRIGGER {name} {timing} ON {table.name}{when} BEGIN {action}; END")
    event.listen(table, "after_create", ddl.execute_if(dialect="sqlite"))


for model in (ExtractionRun, ExtractionPage, Observation, ReportRevision, RevisionObservation, Interpretation):
    _register_trigger(
        model, f"keep_v2_{model.__tablename__}", "BEFORE DELETE",
        "EXISTS (SELECT 1 FROM documents WHERE owner_id = OLD.owner_id AND id = OLD.document_id)",
        "SELECT RAISE(ABORT, 'Delete the enclosing document to remove report history')",
    )

for model in (ExtractionPage, Observation, Interpretation):
    _register_trigger(
        model, f"freeze_v2_{model.__tablename__}", "BEFORE UPDATE", None,
        "SELECT RAISE(ABORT, 'Report evidence is immutable')",
    )

_register_trigger(
    ExtractionRun, "freeze_v2_run_identity",
    "BEFORE UPDATE OF id, owner_id, document_id, base_revision_id, requested_at, parser_version, ocr_version",
    None, "SELECT RAISE(ABORT, 'Extraction run identity is immutable')",
)
_register_trigger(
    ReportRevision, "freeze_v2_revision_content",
    "BEFORE UPDATE OF id, owner_id, document_id, run_id, revision_number, parent_revision_id, "
    "base_revision_id, title, lab, report_date, collection_date, collection_day, tags, created_at, reason",
    None, "SELECT RAISE(ABORT, 'Report snapshot content is immutable')",
)
_register_trigger(
    ReportRevision, "require_v2_revision_transition", "BEFORE UPDATE OF status",
    "NEW.status <> OLD.status AND NOT ((OLD.status = 'draft' "
    "AND NEW.status IN ('draft_archived', 'confirmed', 'rejected')) "
    "OR (OLD.status = 'confirmed' AND NEW.status = 'superseded'))",
    "SELECT RAISE(ABORT, 'Unsupported report revision transition')",
)
_register_trigger(
    RevisionObservation, "freeze_v2_revision_observation_content",
    "BEFORE UPDATE OF id, owner_id, document_id, revision_id, observation_id, position, disposition, "
    "exclusion_reason, concept_id, concept_code_id, reviewed",
    None, "SELECT RAISE(ABORT, 'Reviewed observation content is immutable')",
)
_register_trigger(
    RevisionObservation, "match_v2_revision_observation_run", "BEFORE INSERT",
    "NOT EXISTS (SELECT 1 FROM observations AS observation JOIN report_revisions AS revision "
    "ON revision.owner_id = observation.owner_id AND revision.document_id = observation.document_id "
    "WHERE observation.id = NEW.observation_id AND revision.id = NEW.revision_id "
    "AND observation.owner_id = NEW.owner_id AND observation.document_id = NEW.document_id "
    "AND revision.status = 'draft' "
    "AND (observation.run_id IS NULL OR observation.run_id IS revision.run_id))",
    "SELECT RAISE(ABORT, 'Draft revision and observation must share scope and extraction run')",
)
_register_trigger(
    RevisionObservation, "freeze_v2_revision_observation_normalization", "BEFORE UPDATE OF normalization",
    "OLD.normalization IS NOT NULL OR NOT EXISTS (SELECT 1 FROM report_revisions "
    "WHERE id = OLD.revision_id AND status = 'draft')",
    "SELECT RAISE(ABORT, 'Normalization is written once during draft confirmation')",
)
_register_trigger(
    Interpretation, "require_v2_interpretation_inclusion", "BEFORE INSERT",
    "NOT EXISTS (SELECT 1 FROM revision_observations AS row "
    "JOIN report_revisions AS revision ON revision.id = row.revision_id "
    "WHERE row.id = NEW.revision_observation_id AND row.owner_id = NEW.owner_id "
    "AND row.document_id = NEW.document_id AND row.revision_id = NEW.revision_id "
    "AND row.disposition = 'included' AND revision.status = 'draft')",
    "SELECT RAISE(ABORT, 'Interpretation requires an included draft observation')",
)
_register_trigger(
    Document, "queue_v2_document_file_deletion", "AFTER DELETE", "OLD.storage_key IS NOT NULL",
    "INSERT INTO pending_file_deletions (storage_key, queued_at) "
    "VALUES (OLD.storage_key, strftime('%%Y-%%m-%%dT%%H:%%M:%%fZ', 'now')) "
    "ON CONFLICT (storage_key) DO NOTHING",
)
