from copy import deepcopy
import json

import pytest
from sqlalchemy import func, select, text, update

from app.db.v2_base import create_v2_engine
from app.db.v2_catalogue import (
    ConceptCode, ConversionRule, CuratedAlias, ReferenceInterval, SeedRelease, Source, TestConcept as CatalogueConcept,
)
from app.db.v2_seed import SeedImportError, import_seed
from app.db.v2_seed_validate import main as validate_cli, validate_seed
from app.db.v2_schema import initialize_database


@pytest.fixture
def engine():
    engine = create_v2_engine("sqlite://")
    try:
        initialize_database(engine)
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def manifest():
    review = dict(status="approved", reviewer="Fixture reviewer", reviewed_on="2025-01-02", change_notes="Synthetic")
    provenance = dict(source="fixture", source_locator="Fixture row 1", reviewer="Fixture reviewer",
                      reviewed_at="2025-01-02T00:00:00Z")
    source = dict(
        url="https://example.invalid/fixture", citation="Synthetic terms fixture", publisher="Fixture",
        upstream_release="1", upstream_release_date=None, retrieved_on="2025-01-01", imported_on="2025-01-02",
        sha256="a" * 64, license=dict(state="verified_permitted", terms="Test only", attribution="Fixture",
                                     use_restrictions=["Synthetic test data"]), review=review.copy(),
    )
    concept = dict(provenance, key="fictional-marker", display_name="Fictional marker",
                   category="Synthetic", value_type="numeric", active=True)
    code = dict(provenance, concept=concept["key"], system="fixture", code="1", mapping_rationale="Synthetic")
    unit = dict(provenance, ucum_code="mL", display_label="mL")
    conversion = dict(provenance, key="fictional-rule", version=1, concept=concept["key"], from_unit="mL", to_unit="L",
                      kind="affine", factor="0.001", offset="0")
    interval = dict(provenance, key="fictional-interval", version=1, concept=concept["key"], unit="mL",
                    kind="laboratory_reference", upper="0.00000000000000000001", upper_inclusive=True,
                    effective_from="2025-01-01", evidence_summary="Fictional bounds")
    return dict(
        source_manifest=dict(
            schema_version=1, seed_release="fixture-v1", importer_version="1", validator_version="1",
            review=review, sources={"fixture": source},
        ),
        catalogue=dict(
            test_concepts=[concept],
            concept_codes=[code, dict(code, code="2")],
            curated_aliases=[dict(provenance, concept=concept["key"], label="  Ｆictional   marker (one) ")],
            units=[unit, dict(unit, ucum_code="L", display_label="L")],
            unit_spellings=[dict(provenance, unit="mL", spelling="ml")],
            concept_units=[dict(provenance, concept=concept["key"], unit="mL", purpose="canonical"),
                           dict(provenance, concept=concept["key"], unit="L", purpose="supported")],
            conversion_rules=[conversion],
            comparability_rules=[dict(
                provenance, key="fictional-comparison", version=1, specimen="synthetic",
                method="synthetic", property="synthetic",
                left_code={field: code[field] for field in ("source", "concept", "system", "code")},
                right_code={field: ("2" if field == "code" else code[field])
                            for field in ("source", "concept", "system", "code")},
            )],
            reference_intervals=[interval],
        ),
    )


def test_seed_round_trip_and_replay(engine, manifest):
    first = import_seed(engine, manifest)
    reordered = {key: manifest[key] for key in reversed(manifest)}
    replay = import_seed(engine, reordered)
    assert first.imported
    assert not replay.imported
    assert first.seed_release_id == replay.seed_release_id
    with engine.connect() as db:
        assert db.scalar(select(func.count()).select_from(SeedRelease)) == 1
        assert db.scalar(select(func.count()).select_from(ConceptCode)) == 2
        assert db.scalar(select(CuratedAlias.normalized_label)) == "fictional marker (one)"
        assert db.scalar(select(ReferenceInterval.upper)) == "0.00000000000000000001"
    manifest["catalogue"]["test_concepts"][0]["display_name"] = "Changed"
    with pytest.raises(SeedImportError, match="release_key_conflict"):
        import_seed(engine, manifest)


def test_reviewed_rename_keeps_stable_id_and_detects_local_edit(engine, manifest):
    import_seed(engine, manifest)
    with engine.connect() as db:
        concept_id = db.scalar(select(CatalogueConcept.id))
    renamed = deepcopy(manifest)
    renamed["source_manifest"]["seed_release"] = "fixture-v2"
    renamed["catalogue"]["test_concepts"][0].update(
        previous_display_name="Fictional marker", display_name="New synthetic display name",
    )
    import_seed(engine, renamed)
    with engine.begin() as db:
        assert db.execute(select(CatalogueConcept.id, CatalogueConcept.display_name)).one() == (
            concept_id, "New synthetic display name",
        )
        assert db.scalar(select(CuratedAlias.concept_id)) == concept_id
        db.execute(update(CatalogueConcept).values(display_name="Local edit"))
    renamed["source_manifest"]["seed_release"] = "fixture-v3"
    renamed["catalogue"]["test_concepts"][0].update(
        previous_display_name="New synthetic display name", display_name="Third name",
    )
    with pytest.raises(SeedImportError, match="rename_conflict"):
        import_seed(engine, renamed)
    with engine.connect() as db:
        assert db.scalar(select(CatalogueConcept.display_name)) == "Local edit"
        assert db.scalar(select(func.count()).select_from(SeedRelease)) == 2


@pytest.mark.parametrize("value,code", [
    ("0.0", "expected_canonical_decimal"),
    (1.0, "expected_canonical_decimal"),
    ("0", "constraint_violation"),
])
def test_invalid_late_row_rolls_back_the_entire_release(engine, manifest, value, code):
    manifest["catalogue"]["reference_intervals"][0].update(
        lower="1", lower_inclusive=True, upper=value,
    )
    with pytest.raises(SeedImportError) as error:
        import_seed(engine, manifest)
    assert error.value.path.startswith("$.catalogue.reference_intervals[0]")
    assert error.value.code == code
    with engine.connect() as db:
        for model in (SeedRelease, Source, CatalogueConcept, ConversionRule, ReferenceInterval):
            assert db.scalar(select(func.count()).select_from(model)) == 0


def test_unapproved_source_and_unregistered_formula_are_rejected(engine, manifest):
    license_record = manifest["source_manifest"]["sources"]["fixture"]["license"]
    license_record["state"] = "restricted"
    with pytest.raises(SeedImportError, match="permission_required"):
        import_seed(engine, manifest)
    license_record["state"] = "verified_permitted"
    manifest["catalogue"]["conversion_rules"][0].update(
        kind="formula", factor=None, offset=None, formula_id="fictional@1",
    )
    with pytest.raises(SeedImportError, match="unregistered_formula"):
        import_seed(engine, manifest)


def test_existing_version_cannot_be_overwritten(engine, manifest):
    import_seed(engine, manifest)
    manifest["source_manifest"]["seed_release"] = "fixture-v2"
    rule = manifest["catalogue"]["conversion_rules"][0]
    rule["factor"] = "0.01"
    with pytest.raises(SeedImportError, match="existing_record_conflict"):
        import_seed(engine, manifest)
    rule["version"] = 2
    import_seed(engine, manifest)
    with engine.connect() as db:
        assert db.scalars(select(ConversionRule.factor).order_by(ConversionRule.version)).all() == ["0.001", "0.01"]


def test_import_preserves_owned_alias_and_display_preference(manifest):
    engine = create_v2_engine("sqlite://")
    try:
        initialize_database(engine)
        import_seed(engine, manifest)
        with engine.begin() as db:
            db.execute(text(
                "INSERT INTO users (id, username, hashed_password, role, is_active) "
                "VALUES (1, 'local', 'fixture', 'user', 1)"
            ))
            db.execute(text(
                "INSERT INTO user_aliases (owner_id, concept_id, label, normalized_label, created_at, reason) "
                "SELECT 1, id, 'Local marker', 'local marker', '2025-01-02T00:00:00Z', 'Fixture' "
                "FROM test_concepts WHERE key = 'fictional-marker'"
            ))
            db.execute(text(
                "INSERT INTO display_preferences (owner_id, concept_id, unit_id, updated_at) "
                "SELECT 1, concept_id, unit_id, '2025-01-02T00:00:00Z' "
                "FROM concept_units WHERE purpose = 'supported'"
            ))

        manifest["source_manifest"]["seed_release"] = "fixture-v2"
        manifest["catalogue"]["test_concepts"][0].update(
            previous_display_name="Fictional marker", display_name="New synthetic display name",
        )
        import_seed(engine, manifest)
        with engine.connect() as db:
            assert db.execute(text(
                "SELECT a.label, c.display_name FROM user_aliases a JOIN test_concepts c ON c.id = a.concept_id"
            )).one() == ("Local marker", "New synthetic display name")
            assert db.execute(text(
                "SELECT u.ucum_code FROM display_preferences p JOIN units u ON u.id = p.unit_id"
            )).scalar_one() == "L"
    finally:
        engine.dispose()


def test_validator_distinguishes_ambiguous_evidence_from_duplicate_identity(manifest):
    rows = manifest["catalogue"]
    rows["test_concepts"].append(dict(rows["test_concepts"][0], key="other-marker"))
    rows["concept_codes"].append(dict(rows["concept_codes"][0], concept="other-marker"))
    rows["curated_aliases"].append(dict(rows["curated_aliases"][0], concept="other-marker"))
    assert {item.code for item in validate_seed(manifest)} == {
        "ambiguous_alias", "shared_code", "supported_unit_without_conversion",
    }
    rows["curated_aliases"][0]["specimen"] = "fixture-a"
    rows["curated_aliases"][1]["specimen"] = "fixture-b"
    assert "ambiguous_alias" not in {item.code for item in validate_seed(manifest)}
    rows["concept_codes"].append(dict(rows["concept_codes"][0], mapping_rationale="Changed rationale"))
    error, = validate_seed(manifest)
    assert (error.severity, error.code, error.path) == ("error", "duplicate_record", "$.catalogue.concept_codes[3]")


@pytest.mark.parametrize("scenario,code,field", [
    ("unapproved", "approval_required", ".review.status"),
    ("unlicensed", "permission_required", ".license.state"),
    ("unattributed", "required", ".source_locator"),
    ("unregistered_unit", "unresolved_approved_reference", ".unit"),
    ("invalid_unit", "invalid_unit_code", ".ucum_code"),
    ("reversed_bound", "constraint_violation", ".reference_intervals[0]"),
])
def test_validator_reports_authoritative_error_path(manifest, scenario, code, field):
    rows = manifest["catalogue"]
    source = manifest["source_manifest"]["sources"]["fixture"]
    if scenario == "unapproved":
        source["review"]["status"] = "pending"
    elif scenario == "unlicensed":
        source["license"]["state"] = "restricted"
    elif scenario == "unattributed":
        del rows["test_concepts"][0]["source_locator"]
    elif scenario == "unregistered_unit":
        rows["concept_units"][1]["unit"] = "undeclared"
    elif scenario == "invalid_unit":
        rows["units"][0]["ucum_code"] = " mL"
    else:
        rows["reference_intervals"][0].update(lower="1", lower_inclusive=True)
    error, = validate_seed(manifest)
    assert (error.severity, error.code) == ("error", code)
    assert error.path.endswith(field)
    if scenario == "reversed_bound":
        assert "must be ordered" in error.message


def test_seed_validator_cli_json_text_and_incremental_baseline(manifest, tmp_path, capsys):
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps(manifest), encoding="utf-8")
    manifest["source_manifest"]["seed_release"] = "fixture-v2"
    manifest["catalogue"]["test_concepts"][0].update(previous_display_name="Fictional marker", display_name="Renamed")
    update_manifest = tmp_path / "update.json"
    update_manifest.write_text(json.dumps(manifest), encoding="utf-8")

    assert validate_cli([str(update_manifest), "--format", "json"]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert not failure["valid"]
    assert failure["diagnostics"][0]["code"] == "rename_target_missing"

    assert validate_cli([str(update_manifest), "--baseline", str(baseline)]) == 0
    result = capsys.readouterr().out
    assert "WARNING supported_unit_without_conversion" in result
    assert "'L' to 'mL'" in result

    update_manifest.write_text('{"catalogue": {}, "catalogue": {}}', encoding="utf-8")
    assert validate_cli([str(update_manifest), "--format", "json"]) == 1
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == "unreadable_manifest"
