"""Explicit, transactional import of approved seed data into a staged v2 database."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import re
import unicodedata

from sqlalchemy import Boolean, Date, Integer, Text, insert, select, update
from sqlalchemy.exc import IntegrityError

from app.db.v2_base import SCHEMA_VERSION, decimal_is_canonical
from app.db.v2_catalogue import (
    ComparabilityRule, ConceptCode, ConceptUnit, ConversionRule, CuratedAlias, ReferenceInterval,
    SeedRelease, Source, SourceRelease, TestConcept, Unit, UnitSpelling,
)


class SeedImportError(ValueError):
    def __init__(self, path, code, detail=None):
        self.path = path
        self.code = code
        self.detail = detail
        super().__init__(f"{path}: {code}")


@dataclass(frozen=True)
class SeedImportResult:
    seed_release_id: int
    imported: bool


@dataclass(frozen=True)
class Section:
    model: type
    identity: tuple[str, ...]
    references: tuple[tuple[str, str, str], ...] = ()


_CONCEPT = ("concept", "concept_id", "test_concepts")
_UNIT = ("unit", "unit_id", "units")
_SECTIONS = (
    Section(TestConcept, ("key",)),
    Section(ConceptCode, ("concept_id", "system", "code", "source_release_id"), (_CONCEPT,)),
    Section(CuratedAlias, (
        "concept_id", "label", "normalized_label", "lab", "specimen", "property", "method",
        "source_release_id", "source_locator",
    ), (_CONCEPT,)),
    Section(Unit, ("ucum_code",)),
    Section(UnitSpelling, ("unit_id", "spelling", "source_release_id", "source_locator"), (_UNIT,)),
    Section(ConceptUnit, ("concept_id", "unit_id"), (_CONCEPT, _UNIT)),
    Section(ConversionRule, ("key", "version"), (
        _CONCEPT, ("from_unit", "from_unit_id", "units"), ("to_unit", "to_unit_id", "units"),
    )),
    Section(ComparabilityRule, ("key", "version")),
    Section(ReferenceInterval, ("key", "version"), (_CONCEPT, _UNIT)),
)
_SOURCE_KEY = re.compile(r"[a-z][a-z0-9._-]*")
_SHA256 = re.compile(r"[a-f0-9]{64}")
_AUDIT_COLUMNS = {"id", "seed_release_id", "source_release_id", "review_state"}
_CONSTRAINT_DETAILS = {
    "approval_has_audit": "Approved records require a reviewer and reviewed timestamp.",
    "conversion_definition_valid": "A rule needs a positive affine factor and an offset, or a registered formula.",
    "interval_age_valid": "Age bounds must be ordered, nonnegative whole days.",
    "interval_bounds_ordered": "Interval bounds must be ordered. Equal bounds must both be inclusive.",
    "interval_effective_dates_ordered": "Effective dates must be valid calendar dates in ascending order.",
    "interval_has_bound": "An interval needs at least one bound.",
    "interval_kind_valid": "Use a supported interval kind.",
    "lower_bound_valid": "Supply an inclusivity flag if and only if a lower bound is present.",
    "upper_bound_valid": "Supply an inclusivity flag if and only if an upper bound is present.",
    "purpose_valid": "Concept units must be canonical or supported.",
    "uq_concept_units_approved_canonical": "A concept may have only one approved canonical unit.",
    "value_type_valid": "Concept result type must be numeric, qualitative or mixed.",
}


def _constraint_error(error, path):
    message = str(error.orig)
    detail = _CONSTRAINT_DETAILS.get(message.partition(": ")[2])
    if message == "UNIQUE constraint failed: concept_units.concept_id":
        detail = _CONSTRAINT_DETAILS["uq_concept_units_approved_canonical"]
    elif message == "FOREIGN KEY constraint failed":
        detail = "A referenced record or concept-scoped unit is missing."
    return SeedImportError(path, "constraint_violation", detail)


def _mapping(value, path, required, optional=()):
    if not isinstance(value, dict):
        raise SeedImportError(path, "expected_object")
    if any(not isinstance(key, str) for key in value):
        raise SeedImportError(path, "expected_string_keys")
    if missing := sorted(set(required) - value.keys()):
        raise SeedImportError(f"{path}.{missing[0]}", "required")
    if extra := sorted(value.keys() - set(required) - set(optional)):
        raise SeedImportError(f"{path}.{extra[0]}", "unexpected_field")
    return value


def _text(value, path):
    if not isinstance(value, str) or not value.strip():
        raise SeedImportError(path, "expected_text")
    return value


def _date(value, path):
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        raise SeedImportError(path, "expected_date") from None
    if parsed.isoformat() != value:
        raise SeedImportError(path, "expected_date")
    return parsed


def _utc(value, path):
    try:
        if isinstance(value, str) and value.endswith("Z"):
            parsed = datetime.fromisoformat(value)
            if parsed.isoformat(timespec="seconds").replace("+00:00", "Z") == value:
                return value
    except ValueError:
        pass
    raise SeedImportError(path, "expected_utc_instant")


def _approved_review(value, path):
    review = _mapping(value, path, ("status", "reviewer", "reviewed_on", "change_notes"))
    if review["status"] != "approved":
        raise SeedImportError(f"{path}.status", "approval_required")
    _text(review["reviewer"], f"{path}.reviewer")
    _text(review["change_notes"], f"{path}.change_notes")
    _date(review["reviewed_on"], f"{path}.reviewed_on")
    return review


def _source_fields(source, path):
    _mapping(source, path, (
        "url", "citation", "publisher", "upstream_release", "upstream_release_date",
        "retrieved_on", "imported_on", "sha256", "license", "review",
    ))
    _approved_review(source["review"], f"{path}.review")
    license_path = f"{path}.license"
    license_record = _mapping(source["license"], license_path, ("state", "terms", "attribution", "use_restrictions"))
    if license_record["state"] != "verified_permitted":
        raise SeedImportError(f"{license_path}.state", "permission_required")
    restrictions = license_record["use_restrictions"]
    if not isinstance(restrictions, list):
        raise SeedImportError(f"{license_path}.use_restrictions", "expected_array")
    for index, restriction in enumerate(restrictions):
        _text(restriction, f"{license_path}.use_restrictions[{index}]")
    if len(set(restrictions)) != len(restrictions):
        raise SeedImportError(f"{license_path}.use_restrictions", "duplicate_value")
    url = _text(source["url"], f"{path}.url")
    if not re.fullmatch(r"https?://[^/\s]+[^\s]*", url):
        raise SeedImportError(f"{path}.url", "expected_source_url")
    checksum = _text(source["sha256"], f"{path}.sha256")
    if not _SHA256.fullmatch(checksum):
        raise SeedImportError(f"{path}.sha256", "expected_sha256")
    if source["upstream_release_date"] is not None:
        _date(source["upstream_release_date"], f"{path}.upstream_release_date")
    _date(source["retrieved_on"], f"{path}.retrieved_on")
    _date(source["imported_on"], f"{path}.imported_on")
    terms = {
        "license": _text(license_record["terms"], f"{license_path}.terms"),
        "attribution": _text(license_record["attribution"], f"{license_path}.attribution"),
        "use_restrictions": json.dumps(restrictions, ensure_ascii=False),
    }
    return (
        dict(url=url, citation=_text(source["citation"], f"{path}.citation"),
             publisher=_text(source["publisher"], f"{path}.publisher"), **terms),
        dict(upstream_version=_text(source["upstream_release"], f"{path}.upstream_release"),
             upstream_date=source["upstream_release_date"],
             retrieved_at=f"{source['retrieved_on']}T00:00:00Z", sha256=checksum, **terms),
    )


def _lookup(db, table, **identity):
    return db.execute(select(table).where(
        *(table.c[field] == value for field, value in identity.items())
    )).mappings().one_or_none()


def _insert(db, table, fields):
    return db.execute(insert(table).values(**fields)).inserted_primary_key[0]


def _store(db, table, fields, identity, path, *, previous_name=None, ignore_on_reuse=()):
    existing = _lookup(db, table, **{field: fields[field] for field in identity})
    if existing is None:
        if previous_name is not None:
            raise SeedImportError(path, "rename_target_missing")
        return _insert(db, table, fields)
    ignored = {"seed_release_id", *ignore_on_reuse}
    if previous_name is not None:
        if existing["display_name"] != previous_name:
            raise SeedImportError(path, "rename_conflict")
        ignored.add("display_name")
    if any(existing[field] != value for field, value in fields.items() if field not in ignored):
        raise SeedImportError(path, "existing_record_conflict")
    if previous_name is not None:
        db.execute(update(table).where(table.c.id == existing["id"]).values(display_name=fields["display_name"]))
    return existing["id"]


def _value(column, value, path):
    if value is None and column.nullable:
        return None
    if isinstance(column.type, Boolean) and type(value) is bool:
        return value
    if isinstance(column.type, Integer) and type(value) is int:
        if -(2 ** 63) <= value < 2 ** 63 and (column.name != "version" or value > 0):
            return value
    if isinstance(column.type, Date):
        return _date(value, path)
    if isinstance(column.type, Text):
        if column.name == "reviewed_at":
            return _utc(value, path)
        if column.name in {"lower", "upper", "factor", "offset"}:
            if not decimal_is_canonical(value):
                raise SeedImportError(path, "expected_canonical_decimal")
            return value
        value = _text(value, path)
        if column.name == "ucum_code" and (value != value.strip() or not value.isprintable()):
            raise SeedImportError(path, "invalid_unit_code")
        return value
    raise SeedImportError(path, "invalid_type_or_value")


def _reference(db, table_name, value, path):
    model, identity = {
        "test_concepts": (TestConcept, "key"),
        "units": (Unit, "ucum_code"),
    }[table_name]
    row = _lookup(db, model.__table__, **{identity: _text(value, path)})
    if row is None or row["review_state"] != "approved":
        raise SeedImportError(path, "unresolved_approved_reference")
    return row["id"]


def _source_id(releases, key, path):
    source_id = releases.get(_text(key, path))
    if source_id is None:
        raise SeedImportError(path, "unresolved_source")
    return source_id


def _code_reference(db, value, releases, path):
    _mapping(value, path, ("concept", "system", "code", "source"))
    row = _lookup(
        db, ConceptCode.__table__,
        concept_id=_reference(db, "test_concepts", value["concept"], f"{path}.concept"),
        system=_text(value["system"], f"{path}.system"), code=_text(value["code"], f"{path}.code"),
        source_release_id=_source_id(releases, value["source"], f"{path}.source"),
    )
    if row is None or row["review_state"] != "approved":
        raise SeedImportError(path, "unresolved_approved_reference")
    return row["id"]


def _import_row(db, section, raw, releases, seed_release_id, path, formula_ids, seen):
    model = section.model
    table = model.__table__
    generated = _AUDIT_COLUMNS | {field for _, field, _ in section.references}
    extra_required = {"source", *(field for field, _, _ in section.references)}
    extra_optional = set()
    if model is CuratedAlias:
        generated = generated | {"normalized_label"}
    if model is TestConcept:
        extra_optional.add("previous_display_name")
    if model is ComparabilityRule:
        generated |= {"left_concept_code_id", "right_concept_code_id"}
        extra_required |= {"left_code", "right_code"}
    columns = [column for column in table.columns if column.name not in generated]
    required = extra_required | {column.name for column in columns if not column.nullable}
    required |= {"reviewer", "reviewed_at"}
    _mapping(raw, path, required, extra_optional | {column.name for column in columns if column.nullable})
    fields = {column.name: _value(column, raw.get(column.name), f"{path}.{column.name}") for column in columns}
    for field in ("reviewer", "reviewed_at"):
        _text(fields[field], f"{path}.{field}")
    fields.update(
        source_release_id=_source_id(releases, raw["source"], f"{path}.source"),
        seed_release_id=seed_release_id,
        review_state="approved",
    )
    for field, target, table_name in section.references:
        fields[target] = _reference(db, table_name, raw[field], f"{path}.{field}")
    if model is CuratedAlias:
        fields["normalized_label"] = " ".join(unicodedata.normalize("NFKC", fields["label"]).casefold().split())
        _text(fields["normalized_label"], f"{path}.label")
    if model is ComparabilityRule:
        for side in ("left", "right"):
            fields[f"{side}_concept_code_id"] = _code_reference(db, raw[f"{side}_code"], releases, f"{path}.{side}_code")
    if model is ConversionRule and fields["kind"] == "formula" and fields["formula_id"] not in formula_ids:
        raise SeedImportError(f"{path}.formula_id", "unregistered_formula")
    previous_name = None
    if "previous_display_name" in raw:
        previous_name = _text(raw["previous_display_name"], f"{path}.previous_display_name")
    identity = tuple(fields[field] for field in section.identity)
    if identity in seen:
        raise SeedImportError(path, "duplicate_record")
    seen.add(identity)
    _store(db, table, fields, section.identity, path, previous_name=previous_name)


def import_seed(engine, manifest, *, formula_ids=frozenset()):
    """Import an approved source manifest alongside catalogue rows.

    The top-level source_manifest object follows seed/source-manifest.schema.json.
    The catalogue object maps table names to row arrays. Each row uses its
    catalogue fields (including source_locator, reviewer and reviewed_at),
    plus a source key from the source manifest. Leave out database IDs,
    review_state and normalized_label. References are concept keys in concept,
    UCUM codes in unit/from_unit/to_unit, and concept/system/code/source objects
    in left_code/right_code. Missing nullable catalogue fields default to null.

    An existing concept may change only its display_name and must supply its
    previous_display_name. Preserve all other fields, provenance and owned data.
    The caller supplies registered monotone formula IDs after formula validation.
    An identical release key and canonical manifest hash replay without writes.
    """
    _mapping(manifest, "$", ("source_manifest", "catalogue"))
    header_path = "$.source_manifest"
    header = _mapping(manifest["source_manifest"], header_path, (
        "schema_version", "seed_release", "importer_version", "validator_version", "review", "sources",
    ))
    if type(header["schema_version"]) is not int or header["schema_version"] != 1:
        raise SeedImportError(f"{header_path}.schema_version", "unsupported_version")
    key = _text(header["seed_release"], f"{header_path}.seed_release")
    review = _approved_review(header["review"], f"{header_path}.review")
    sources = header["sources"]
    if not isinstance(sources, dict) or not sources:
        raise SeedImportError(f"{header_path}.sources", "sources_required")
    if any(not isinstance(source_key, str) for source_key in sources):
        raise SeedImportError(f"{header_path}.sources", "expected_string_keys")
    catalogue = _mapping(manifest["catalogue"], "$.catalogue", (), (
        section.model.__tablename__ for section in _SECTIONS
    ))
    try:
        digest = sha256(json.dumps(manifest, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                   separators=(",", ":")).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        raise SeedImportError("$", "invalid_json") from None
    seed_table, source_table, release_table = (model.__table__ for model in (SeedRelease, Source, SourceRelease))
    path = "$"
    try:
        with engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            if db.exec_driver_sql("PRAGMA user_version").scalar_one() != SCHEMA_VERSION:
                raise SeedImportError("$", "v2_schema_required")
            existing = _lookup(db, seed_table, key=key)
            if existing is not None:
                if existing["manifest_sha256"] != digest:
                    raise SeedImportError(f"{header_path}.seed_release", "release_key_conflict")
                return SeedImportResult(existing["id"], imported=False)
            seed_release_id = _insert(db, seed_table, dict(
                key=key, manifest_sha256=digest, imported_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                importer_version=_text(header["importer_version"], f"{header_path}.importer_version"),
                validator_version=_text(header["validator_version"], f"{header_path}.validator_version"),
                reviewer=review["reviewer"], change_notes=review["change_notes"],
            ))
            releases = {}
            for source_key, record in sources.items():
                path = f"{header_path}.sources.{source_key}"
                if not _SOURCE_KEY.fullmatch(source_key):
                    raise SeedImportError(path, "invalid_source_key")
                source, release = _source_fields(record, path)
                existing_source = _lookup(db, source_table, key=source_key)
                if existing_source is None:
                    source_id = _insert(db, source_table, dict(source, key=source_key))
                else:
                    source_id = existing_source["id"]
                releases[source_key] = _store(
                    db, release_table, dict(release, source_id=source_id),
                    ("source_id", "upstream_version", "sha256"), path, ignore_on_reuse=("retrieved_at",),
                )
            for section in _SECTIONS:
                path = f"$.catalogue.{section.model.__tablename__}"
                rows = catalogue.get(section.model.__tablename__, [])
                if not isinstance(rows, list):
                    raise SeedImportError(path, "expected_array")
                seen = set()
                for index, row in enumerate(rows):
                    row_path = f"{path}[{index}]"
                    try:
                        _import_row(db, section, row, releases, seed_release_id, row_path, formula_ids, seen)
                    except IntegrityError as error:
                        raise _constraint_error(error, row_path) from None
            return SeedImportResult(seed_release_id, imported=True)
    except IntegrityError as error:
        raise _constraint_error(error, path) from None
