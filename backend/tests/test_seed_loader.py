import json

from app.db.models import Biomarker
from app.db.seed_loader import load_biomarkers
from app.services.unit_converter import convert_to_default_unit, legacy_zone


def test_seed_loads_biomarkers(test_db):
    load_biomarkers(test_db)
    count = test_db.query(Biomarker).count()
    assert count > 20


def test_seed_is_idempotent(test_db):
    load_biomarkers(test_db)
    first_count = test_db.query(Biomarker).count()
    load_biomarkers(test_db)
    assert test_db.query(Biomarker).count() == first_count


def test_seed_adds_new_entries_to_existing_db(test_db, tmp_path, monkeypatch):
    test_db.add(Biomarker(name="Existing Marker", default_unit="mg/dL"))
    test_db.commit()

    seed = [
        {"name": "Existing Marker", "default_unit": "mg/dL"},
        {"name": "Brand New Marker", "default_unit": "g/L"},
    ]
    seed_file = tmp_path / "biomarkers.json"
    seed_file.write_text(json.dumps(seed))
    monkeypatch.setattr("app.db.seed_loader.SEED_PATH", str(seed_file))

    load_biomarkers(test_db)

    assert test_db.query(Biomarker).count() == 2
    assert (
        test_db.query(Biomarker)
        .filter(Biomarker.name == "Brand New Marker")
        .first()
        is not None
    )
    assert (
        test_db.query(Biomarker)
        .filter(Biomarker.name == "Existing Marker")
        .count()
        == 1
    )


def test_aliases_are_lowercase(test_db):
    load_biomarkers(test_db)
    chol = test_db.query(Biomarker).filter(Biomarker.name == "Total Cholesterol").first()
    assert all(a == a.lower() for a in chol.aliases)


def test_legacy_lpa_quarantines_wrong_code_unsafe_conversion_and_bands(test_db):
    load_biomarkers(test_db)
    marker = test_db.query(Biomarker).filter_by(name="Lp(a)").one()
    assert marker.loinc_code is None
    assert convert_to_default_unit(20, "mg/dL", marker) == (20, "mg/dL")
    assert legacy_zone(20, "mg/dL", marker) == "unknown"
    assert legacy_zone(50, "nmol/L", marker) == "unknown"

    glucose = test_db.query(Biomarker).filter_by(name="Glucose").one()
    assert legacy_zone(5, "nonconvertible", glucose) == "unknown"
