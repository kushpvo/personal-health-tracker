"""Provenance, identity and interpretation catalogue for the additive v2 schema."""

from datetime import date

from sqlalchemy import (
    Boolean, CheckConstraint, Date, DDL, ForeignKey, ForeignKeyConstraint, Index,
    Text, UniqueConstraint, event, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.v2_base import V2Base


class CatalogueRow(V2Base):
    __abstract__ = True

    id: Mapped[int] = mapped_column(primary_key=True)


class Provenance:
    source_release_id: Mapped[int] = mapped_column(ForeignKey("source_releases.id"), index=True)
    source_locator: Mapped[str] = mapped_column(Text)
    seed_release_id: Mapped[int] = mapped_column(ForeignKey("seed_releases.id"), index=True)
    review_state: Mapped[str] = mapped_column(Text)
    reviewer: Mapped[str | None] = mapped_column(Text)
    reviewed_at: Mapped[str | None] = mapped_column(Text)
    review_notes: Mapped[str | None] = mapped_column(Text)


def row_constraints():
    return (CheckConstraint("id > 0", name="positive_id"),)


def provenance_constraints():
    return (
        *row_constraints(),
        CheckConstraint("length(trim(source_locator)) > 0", name="source_locator_present"),
        CheckConstraint(
            "review_state IN ('candidate', 'approved', 'rejected', 'retired')",
            name="review_state_valid",
        ),
        CheckConstraint(
            "review_state != 'approved' OR "
            "(reviewer IS NOT NULL AND length(trim(reviewer)) > 0 "
            "AND reviewed_at IS NOT NULL AND length(trim(reviewed_at)) > 0)",
            name="approval_has_audit",
        ),
    )


class Source(CatalogueRow):
    __tablename__ = "sources"
    __table_args__ = (
        *row_constraints(),
        CheckConstraint(
            "(url IS NOT NULL AND length(trim(url)) > 0) OR length(trim(citation)) > 0",
            name="inspectable_source",
        ),
    )

    key: Mapped[str] = mapped_column(Text, unique=True)
    url: Mapped[str | None] = mapped_column(Text)
    citation: Mapped[str] = mapped_column(Text)
    publisher: Mapped[str] = mapped_column(Text)
    license: Mapped[str | None] = mapped_column(Text)
    attribution: Mapped[str | None] = mapped_column(Text)
    use_restrictions: Mapped[str | None] = mapped_column(Text)


def sha256_constraint(column: str):
    return CheckConstraint(
        f"length({column}) = 64 AND lower({column}) NOT GLOB '*[^0-9a-f]*'",
        name=f"{column}_hex",
    )


class SourceRelease(CatalogueRow):
    __tablename__ = "source_releases"
    __table_args__ = (
        *row_constraints(),
        UniqueConstraint("source_id", "upstream_version", "sha256"),
        sha256_constraint("sha256"),
    )

    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    upstream_version: Mapped[str] = mapped_column(Text)
    upstream_date: Mapped[str | None] = mapped_column(Text)
    retrieved_at: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(Text)
    license: Mapped[str | None] = mapped_column(Text)
    attribution: Mapped[str | None] = mapped_column(Text)
    use_restrictions: Mapped[str | None] = mapped_column(Text)


class SeedRelease(CatalogueRow):
    __tablename__ = "seed_releases"
    __table_args__ = (*row_constraints(), sha256_constraint("manifest_sha256"))

    key: Mapped[str] = mapped_column(Text, unique=True)
    manifest_sha256: Mapped[str] = mapped_column(Text)
    imported_at: Mapped[str] = mapped_column(Text)
    importer_version: Mapped[str] = mapped_column(Text)
    validator_version: Mapped[str] = mapped_column(Text)
    reviewer: Mapped[str] = mapped_column(Text)
    change_notes: Mapped[str] = mapped_column(Text)


class TestConcept(Provenance, CatalogueRow):
    __tablename__ = "test_concepts"
    __table_args__ = (
        *provenance_constraints(),
        CheckConstraint("value_type IN ('numeric', 'qualitative', 'mixed')", name="value_type_valid"),
    )

    key: Mapped[str] = mapped_column(Text, unique=True)
    display_name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    value_type: Mapped[str] = mapped_column(Text)
    specimen: Mapped[str | None] = mapped_column(Text)
    property: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean(create_constraint=True))


class ConceptCode(Provenance, CatalogueRow):
    __tablename__ = "concept_codes"
    __table_args__ = (
        *provenance_constraints(),
        UniqueConstraint("concept_id", "id"),
        UniqueConstraint("concept_id", "system", "code", "source_release_id"),
        Index("ix_concept_codes_lookup", "system", "code"),
    )

    concept_id: Mapped[int] = mapped_column(ForeignKey("test_concepts.id"))
    system: Mapped[str] = mapped_column(Text)
    code: Mapped[str] = mapped_column(Text)
    mapping_rationale: Mapped[str] = mapped_column(Text)


class CuratedAlias(Provenance, CatalogueRow):
    __tablename__ = "curated_aliases"
    __table_args__ = (
        *provenance_constraints(),
        Index("ix_curated_aliases_lookup", "normalized_label", "lab", "specimen", "property", "method"),
        Index(
            "uq_curated_aliases_mapping",
            "concept_id", "label", "normalized_label", "source_release_id", "source_locator",
            text("lab IS NULL"), text("coalesce(lab, '')"),
            text("specimen IS NULL"), text("coalesce(specimen, '')"),
            text("property IS NULL"), text("coalesce(property, '')"),
            text("method IS NULL"), text("coalesce(method, '')"),
            unique=True,
        ),
    )

    concept_id: Mapped[int] = mapped_column(ForeignKey("test_concepts.id"))
    label: Mapped[str] = mapped_column(Text)
    normalized_label: Mapped[str] = mapped_column(Text)
    lab: Mapped[str | None] = mapped_column(Text)
    specimen: Mapped[str | None] = mapped_column(Text)
    property: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(Text)


class Unit(Provenance, CatalogueRow):
    __tablename__ = "units"
    __table_args__ = provenance_constraints()

    ucum_code: Mapped[str] = mapped_column(Text(collation="BINARY"), unique=True)
    display_label: Mapped[str] = mapped_column(Text)


class UnitSpelling(Provenance, CatalogueRow):
    __tablename__ = "unit_spellings"
    __table_args__ = (
        *provenance_constraints(),
        Index("ix_unit_spellings_lookup", "spelling"),
    )

    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), index=True)
    spelling: Mapped[str] = mapped_column(Text(collation="BINARY"))


class ConceptUnit(Provenance, CatalogueRow):
    __tablename__ = "concept_units"
    __table_args__ = (
        *provenance_constraints(),
        UniqueConstraint("concept_id", "unit_id"),
        UniqueConstraint("concept_id", "id"),
        CheckConstraint("purpose IN ('canonical', 'supported')", name="purpose_valid"),
        Index(
            "uq_concept_units_approved_canonical",
            "concept_id",
            unique=True,
            sqlite_where=text("purpose = 'canonical' AND review_state = 'approved'"),
        ),
    )

    concept_id: Mapped[int] = mapped_column(ForeignKey("test_concepts.id"))
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), index=True)
    purpose: Mapped[str] = mapped_column(Text)


class ConversionRule(Provenance, CatalogueRow):
    __tablename__ = "conversion_rules"
    __table_args__ = (
        *provenance_constraints(),
        UniqueConstraint("key", "version"),
        ForeignKeyConstraint(
            ("concept_id", "from_unit_id"), ("concept_units.concept_id", "concept_units.unit_id"),
        ),
        ForeignKeyConstraint(
            ("concept_id", "to_unit_id"), ("concept_units.concept_id", "concept_units.unit_id"),
        ),
        CheckConstraint(
            "(kind = 'affine' AND factor IS NOT NULL AND offset IS NOT NULL AND formula_id IS NULL "
            "AND decimal_is_canonical(factor) AND decimal_cmp(factor, '0') = 1 "
            "AND decimal_is_canonical(offset)) OR "
            "(kind = 'formula' AND factor IS NULL AND offset IS NULL "
            "AND formula_id IS NOT NULL AND length(trim(formula_id)) > 0)",
            name="conversion_definition_valid",
        ),
        Index("ix_conversion_rules_from", "concept_id", "from_unit_id", "to_unit_id"),
        Index("ix_conversion_rules_to", "concept_id", "to_unit_id"),
    )

    key: Mapped[str] = mapped_column(Text)
    version: Mapped[int]
    concept_id: Mapped[int]
    from_unit_id: Mapped[int]
    to_unit_id: Mapped[int]
    specimen: Mapped[str | None] = mapped_column(Text)
    property: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    factor: Mapped[str | None] = mapped_column(Text)
    offset: Mapped[str | None] = mapped_column(Text)
    formula_id: Mapped[str | None] = mapped_column(Text)


class ComparabilityRule(Provenance, CatalogueRow):
    __tablename__ = "comparability_rules"
    __table_args__ = (
        *provenance_constraints(),
        UniqueConstraint("key", "version"),
        Index("ix_comparability_rules_left", "left_concept_code_id", "right_concept_code_id"),
        Index("ix_comparability_rules_right", "right_concept_code_id"),
    )

    key: Mapped[str] = mapped_column(Text)
    version: Mapped[int]
    left_concept_code_id: Mapped[int] = mapped_column(ForeignKey("concept_codes.id"))
    right_concept_code_id: Mapped[int] = mapped_column(ForeignKey("concept_codes.id"))
    specimen: Mapped[str] = mapped_column(Text)
    method: Mapped[str] = mapped_column(Text)
    property: Mapped[str] = mapped_column(Text)


class ReferenceInterval(Provenance, CatalogueRow):
    __tablename__ = "reference_intervals"
    __table_args__ = (
        *provenance_constraints(),
        UniqueConstraint("key", "version"),
        ForeignKeyConstraint(
            ("concept_id", "unit_id"), ("concept_units.concept_id", "concept_units.unit_id"),
        ),
        CheckConstraint(
            "kind IN ('laboratory_reference', 'clinical_decision', 'therapeutic', 'wellness_target')",
            name="interval_kind_valid",
        ),
        CheckConstraint("lower IS NOT NULL OR upper IS NOT NULL", name="interval_has_bound"),
        CheckConstraint(
            "(lower IS NULL AND lower_inclusive IS NULL) OR "
            "(lower IS NOT NULL AND lower_inclusive IS NOT NULL AND decimal_is_canonical(lower))",
            name="lower_bound_valid",
        ),
        CheckConstraint(
            "(upper IS NULL AND upper_inclusive IS NULL) OR "
            "(upper IS NOT NULL AND upper_inclusive IS NOT NULL AND decimal_is_canonical(upper))",
            name="upper_bound_valid",
        ),
        CheckConstraint(
            "lower IS NULL OR upper IS NULL OR decimal_cmp(lower, upper) = -1 OR "
            "(decimal_cmp(lower, upper) = 0 AND lower_inclusive = 1 AND upper_inclusive = 1)",
            name="interval_bounds_ordered",
        ),
        CheckConstraint(
            "(age_min_days IS NULL OR (typeof(age_min_days) = 'integer' AND age_min_days >= 0)) AND "
            "(age_max_days IS NULL OR (typeof(age_max_days) = 'integer' AND age_max_days >= 0)) AND "
            "(age_min_days IS NULL OR age_max_days IS NULL OR age_min_days <= age_max_days)",
            name="interval_age_valid",
        ),
        CheckConstraint(
            "(effective_from IS NULL OR effective_from IS date(effective_from, '+0 days')) AND "
            "(effective_through IS NULL OR effective_through IS date(effective_through, '+0 days')) AND "
            "(effective_from IS NULL OR effective_through IS NULL OR effective_from <= effective_through)",
            name="interval_effective_dates_ordered",
        ),
        Index("ix_reference_intervals_unit", "concept_id", "unit_id"),
        Index(
            "ix_reference_intervals_lookup",
            "concept_id", "kind", "lab", "specimen", "method", "platform",
        ),
    )

    key: Mapped[str] = mapped_column(Text)
    version: Mapped[int]
    concept_id: Mapped[int]
    kind: Mapped[str] = mapped_column(Text)
    unit_id: Mapped[int]
    lower: Mapped[str | None] = mapped_column(Text)
    upper: Mapped[str | None] = mapped_column(Text)
    lower_inclusive: Mapped[bool | None] = mapped_column(Boolean(create_constraint=True))
    upper_inclusive: Mapped[bool | None] = mapped_column(Boolean(create_constraint=True))
    lab: Mapped[str | None] = mapped_column(Text)
    specimen: Mapped[str | None] = mapped_column(Text)
    method: Mapped[str | None] = mapped_column(Text)
    platform: Mapped[str | None] = mapped_column(Text)
    age_min_days: Mapped[int | None]
    age_max_days: Mapped[int | None]
    physiology: Mapped[str | None] = mapped_column(Text)
    pregnancy: Mapped[str | None] = mapped_column(Text)
    population: Mapped[str | None] = mapped_column(Text)
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_through: Mapped[date | None] = mapped_column(Date)
    evidence_summary: Mapped[str] = mapped_column(Text)


def _protect_fields(table, fields):
    changed = " OR ".join(f'OLD."{field}" IS NOT NEW."{field}"' for field in fields)
    event.listen(
        table,
        "after_create",
        DDL(
            f"CREATE TRIGGER immutable_{table.name} BEFORE UPDATE ON {table.name} "
            f"WHEN {changed} "
            "BEGIN SELECT RAISE(ABORT, 'immutable catalogue fields'); END"
        ).execute_if(dialect="sqlite"),
    )


_protect_fields(TestConcept.__table__, ("id", "key"))

# Retiring and reviewing an existing version may update its review audit.
_REVIEW_FIELDS = {"review_state", "reviewer", "reviewed_at", "review_notes"}
for _model in (ConversionRule, ComparabilityRule, ReferenceInterval):
    _protect_fields(
        _model.__table__,
        (column.name for column in _model.__table__.columns if column.name not in _REVIEW_FIELDS),
    )
