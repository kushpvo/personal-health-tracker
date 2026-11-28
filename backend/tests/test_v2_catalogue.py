from datetime import date

import pytest
from sqlalchemy import insert, select, update
from sqlalchemy.exc import IntegrityError

from app.db.v2_base import create_v2_engine
from app.db.v2_catalogue import (
    ConceptCode, ConceptUnit, ConversionRule, CuratedAlias, ReferenceInterval,
    SeedRelease, Source, SourceRelease, TestConcept as CatalogueConcept, Unit,
)
from app.db.v2_schema import initialize_database


_NOW = "2025-01-01T00:00:00Z"
_PROVENANCE = {
    "source_release_id": 1,
    "source_locator": "Synthetic evidence, row 1",
    "seed_release_id": 1,
    "review_state": "approved",
    "reviewer": "Synthetic reviewer",
    "reviewed_at": _NOW,
}


@pytest.fixture
def catalogue():
    engine = create_v2_engine("sqlite://")
    initialize_database(engine)
    with engine.begin() as db:
        db.execute(insert(Source).values(id=1, key="synthetic", citation="Synthetic evidence", publisher="Test"))
        db.execute(insert(SourceRelease).values(
            id=1, source_id=1, upstream_version="1", retrieved_at=_NOW, sha256="0" * 64,
            license="Test fixture only",
        ))
        db.execute(insert(SeedRelease).values(
            id=1, key="synthetic", manifest_sha256="1" * 64, imported_at=_NOW,
            importer_version="1", validator_version="1", reviewer="Test", change_notes="Synthetic",
        ))
        for concept_id in (1, 2):
            db.execute(insert(CatalogueConcept).values(
                **_PROVENANCE, id=concept_id, key=f"synthetic-{concept_id}", display_name="Synthetic marker",
                category="Test", value_type="numeric", specimen=f"synthetic-{concept_id}", active=True,
            ))
        for unit_id, code in enumerate(("mL", "L", "ML"), start=1):
            db.execute(insert(Unit).values(**_PROVENANCE, id=unit_id, ucum_code=code, display_label=code))
        for concept_id, unit_id, purpose in ((1, 1, "canonical"), (1, 2, "supported"), (2, 3, "canonical")):
            db.execute(insert(ConceptUnit).values(
                **_PROVENANCE, concept_id=concept_id, unit_id=unit_id, purpose=purpose,
            ))
        yield db
    engine.dispose()


def test_contextual_aliases_and_codes_preserve_distinct_candidates(catalogue):
    alias = dict(**_PROVENANCE, label="Synthetic marker", normalized_label="synthetic marker")
    code = dict(**_PROVENANCE, system="fixture", code="1", mapping_rationale="Synthetic")
    for concept_id in (1, 2):
        catalogue.execute(insert(CuratedAlias).values(**alias, concept_id=concept_id))
        catalogue.execute(insert(ConceptCode).values(**code, concept_id=concept_id))
    catalogue.execute(insert(CuratedAlias).values(**alias, concept_id=1, specimen="synthetic-1"))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        catalogue.execute(insert(CuratedAlias).values(**alias, concept_id=1))
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        catalogue.execute(insert(ConceptCode).values(**code, concept_id=1))
    assert catalogue.scalars(select(Unit.ucum_code).order_by(Unit.id)).all() == ["mL", "L", "ML"]


def test_catalogue_membership_and_canonical_uniqueness(catalogue):
    row = dict(**_PROVENANCE, concept_id=1, unit_id=3, purpose="canonical")
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        catalogue.execute(insert(ConceptUnit).values(**row))
    catalogue.execute(insert(ConceptUnit).values(**dict(row, review_state="candidate")))
    with pytest.raises(IntegrityError, match="FOREIGN KEY constraint failed"):
        catalogue.execute(insert(ConceptUnit).values(**dict(row, concept_id=999)))
    with pytest.raises(IntegrityError, match="approval_has_audit"):
        catalogue.execute(insert(ConceptUnit).values(**dict(row, concept_id=2, unit_id=1, reviewer=None)))


def interval_values(**changes):
    values = dict(
        _PROVENANCE, key="synthetic", version=1, concept_id=1, unit_id=1, kind="laboratory_reference",
        lower="1.0000000000000000000001", upper="1.0000000000000000000002",
        lower_inclusive=True, upper_inclusive=True, evidence_summary="Fictional bounds",
    )
    return dict(values, **changes)


@pytest.mark.parametrize("changes", [
    {"lower": "1.0000000000000000000003"}, {"lower": "1.0000000000000000000002", "upper_inclusive": False},
    {"lower": "01"}, {"lower": "-0"}, {"lower": "1.0"}, {"lower": "NaN"}, {"upper": "Infinity"},
    {"lower": None}, {"lower_inclusive": None},
    {"lower": None, "lower_inclusive": None, "upper": None, "upper_inclusive": None},
    {"age_min_days": 11, "age_max_days": 10}, {"effective_from": date(2025, 1, 2), "effective_through": date(2025, 1, 1)},
    {"unit_id": 3},
])
def test_invalid_intervals_are_rejected(catalogue, changes):
    with pytest.raises(IntegrityError):
        catalogue.execute(insert(ReferenceInterval).values(**interval_values(**changes)))


def test_valid_bounds_round_trip_and_interval_versions_stay_immutable(catalogue):
    row = interval_values()
    catalogue.execute(insert(ReferenceInterval).values(**row))
    catalogue.execute(insert(ReferenceInterval).values(**interval_values(
        version=2, lower=None, lower_inclusive=None, upper="9" * 128,
    )))
    assert catalogue.execute(select(ReferenceInterval.lower, ReferenceInterval.upper).order_by(
        ReferenceInterval.version,
    )).all() == [(row["lower"], row["upper"]), (None, "9" * 128)]
    with pytest.raises(IntegrityError, match="immutable catalogue fields"):
        catalogue.execute(update(ReferenceInterval).values(lower="1"))
    catalogue.execute(update(ReferenceInterval).where(ReferenceInterval.version == 1).values(review_state="retired"))
    with pytest.raises(IntegrityError, match="immutable catalogue fields"):
        catalogue.execute(update(CatalogueConcept).where(CatalogueConcept.id == 1).values(key="changed"))


def test_affine_rule_has_exact_coefficients_and_concept_scoped_endpoints(catalogue):
    row = dict(**_PROVENANCE, key="synthetic", version=1, concept_id=1, from_unit_id=1, to_unit_id=2,
               kind="affine", factor="0.00000000000000000001", offset="0")
    for changes in (
        {"factor": "-1"}, {"factor": "0"}, {"factor": "1e-3"}, {"offset": None}, {"formula_id": "example@1"},
        {"to_unit_id": 3}, {"kind": "formula", "factor": None, "offset": None},
    ):
        with pytest.raises(IntegrityError):
            catalogue.execute(insert(ConversionRule).values(**dict(row, **changes)))
    catalogue.execute(insert(ConversionRule).values(**row))
    assert catalogue.scalars(select(ConversionRule.factor)).one() == row["factor"]
