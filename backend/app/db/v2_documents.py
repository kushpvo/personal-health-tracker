"""Owner-scoped document and preference tables for the staged v2 database."""

from sqlalchemy import (
    CheckConstraint, Column, ForeignKey, ForeignKeyConstraint, Index, Integer,
    String, Text, UniqueConstraint, text,
)

from app.db.v2_base import V2Base


class Subject(V2Base):
    __tablename__ = "subjects"
    __table_args__ = (UniqueConstraint("owner_id", "id"),)

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    date_of_birth = Column(String)
    physiology = Column(String)
    pregnancy = Column(String)
    population = Column(String)


class UserAlias(V2Base):
    __tablename__ = "user_aliases"
    __table_args__ = (
        Index("uq_v2_user_alias_scope", "owner_id", "concept_id", "normalized_label",
              text("coalesce(lab, '')"), text("coalesce(specimen, '')"),
              text("coalesce(property, '')"), text("coalesce(method, '')"), unique=True),
        Index("ix_v2_user_alias_lookup", "owner_id", "normalized_label"),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    concept_id = Column(Integer, ForeignKey("test_concepts.id"), nullable=False)
    label = Column(String, nullable=False)
    normalized_label = Column(String, nullable=False)
    lab = Column(String)
    specimen = Column(String)
    property = Column(String)
    method = Column(String)
    created_at = Column(String, nullable=False)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"))
    reason = Column(Text, nullable=False)


class DisplayPreference(V2Base):
    __tablename__ = "display_preferences"
    __table_args__ = (
        UniqueConstraint("owner_id", "concept_id"),
        ForeignKeyConstraint(("concept_id", "unit_id"), ("concept_units.concept_id", "concept_units.unit_id")),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    concept_id = Column(Integer, nullable=False)
    unit_id = Column(Integer, nullable=False)
    updated_at = Column(String, nullable=False)


class Document(V2Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("owner_id", "id"),
        ForeignKeyConstraint(("owner_id", "subject_id"), ("subjects.owner_id", "subjects.id"), ondelete="CASCADE"),
        Index("uq_v2_file_owner_hash", "owner_id", "file_sha256", unique=True, sqlite_where=text("kind = 'file'")),
        Index("ix_v2_document_owner_uploaded", "owner_id", "uploaded_at"),
        CheckConstraint(
            "(kind = 'manual' AND original_filename IS NULL AND file_sha256 IS NULL "
            "AND storage_key IS NULL AND media_type IS NULL AND file_bytes IS NULL) OR "
            "(kind = 'file' AND original_filename IS NOT NULL AND file_sha256 IS NOT NULL "
            "AND storage_key IS NOT NULL AND media_type IS NOT NULL AND file_bytes IS NOT NULL AND file_bytes > 0)",
            name="ck_v2_document_file_fields",
        ),
    )

    id = Column(Integer, primary_key=True)
    owner_id = Column(Integer, nullable=False)
    subject_id = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    original_filename = Column(String)
    file_sha256 = Column(String)
    storage_key = Column(String, unique=True)
    media_type = Column(String)
    file_bytes = Column(Integer)
    uploaded_at = Column(String, nullable=False)
