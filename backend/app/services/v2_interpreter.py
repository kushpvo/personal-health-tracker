"""Interpret an included v2 observation against catalogue state in its confirmation transaction."""

from dataclasses import asdict
from datetime import date
import json

from sqlalchemy import and_, func, select
from sqlalchemy.engine import Connection

from app.db.v2_catalogue import (
    ConceptUnit, ConversionRule, ReferenceInterval, Source, SourceRelease, TestConcept, Unit,
)
from app.db.v2_documents import Document, Subject
from app.db.v2_observations import Observation
from app.services.v2_classification import Bounds, classify_numeric
from app.services.v2_fallback import CollectionContext, IntervalCandidate, select_fallback
from app.services.v2_publication import InterpretationDraft, PublicationError
from app.services.v2_units import Conversion, UnitRule, convert_measurement


ENGINE_VERSION = "v2.1"
_CONTEXT_FIELDS = ("lab", "specimen", "method", "platform", "physiology", "pregnancy", "population")
_INTERVAL_LIMITS = ("age_min_days", "age_max_days", "effective_from", "effective_through")
_RULE_FIELDS = ("kind", "factor", "offset", "formula_id", "specimen", "property", "method",
                "source_release_id", "source_locator")
_BOUNDS_FIELDS = ("lower", "upper", "lower_inclusive", "upper_inclusive")
_SUCCESS = ("exact", "converted")


def _day(value):
    if not isinstance(value, str):
        return None
    try:
        result = date.fromisoformat(value)
    except ValueError:
        return None
    return result if result.isoformat() == value else None


def _context(db, revision, observation):
    owner_id, document_id, revision_id = (revision[field] for field in ("owner_id", "document_id", "id"))
    if (owner_id, document_id, revision_id) != (
        observation["owner_id"], observation["document_id"], observation["revision_id"],
    ):
        raise PublicationError("invalid_observation_scope")
    subject = Subject.__table__
    document = Document.__table__
    profile = db.execute(select(subject.c.date_of_birth).join(document, and_(
        document.c.owner_id == subject.c.owner_id, document.c.subject_id == subject.c.id,
    )).where(document.c.owner_id == owner_id, document.c.id == document_id)).one_or_none()
    if profile is None:
        raise PublicationError("document_not_found")
    collection_day = _day(revision["collection_day"])
    birth_day = _day(profile.date_of_birth)
    # The stored DOB supports age on a known day. A current profile's other
    # attributes lack collection-effective dates, so they stay unresolved.
    days = (collection_day - birth_day).days if collection_day and birth_day and collection_day >= birth_day else None
    reviewed = observation["reviewed"]
    return CollectionContext(
        collection_day=collection_day, age_days=days, lab=revision["lab"],
        specimen=reviewed.get("specimen"), method=reviewed.get("method"), platform=reviewed.get("platform"),
    )


def _licensed(query, table):
    release = SourceRelease.__table__
    return query.join(release, release.c.id == table.c.source_release_id).where(
        table.c.review_state == "approved", func.length(func.trim(release.c.license)) > 0,
    )


def _units(db, concept_id, reported_unit_ids):
    """Return verified code/id mappings and the usable concept-unit memberships."""
    unit = Unit.__table__
    concept_unit = ConceptUnit.__table__
    all_units = _licensed(select(unit.c.id, unit.c.ucum_code), unit)
    requested = {id_ for id_ in reported_unit_ids if id_ is not None}
    known = dict(db.execute(all_units.where(unit.c.id.in_(requested))).all())
    if concept_id is None:
        return known, set(), None
    concept = TestConcept.__table__
    eligible = db.scalar(_licensed(select(concept.c.id), concept).where(
        concept.c.id == concept_id, concept.c.active.is_(True),
    ))
    if eligible is None:
        return known, set(), None
    memberships = db.execute(_licensed(select(concept_unit.c.unit_id, concept_unit.c.purpose), concept_unit)
                             .where(concept_unit.c.concept_id == concept_id)).all()
    member_ids = {row.unit_id for row in memberships}
    members = dict(db.execute(all_units.where(unit.c.id.in_(member_ids))).all())
    canonical = next((members[row.unit_id] for row in memberships
                      if row.purpose == "canonical" and row.unit_id in members), None)
    return {**known, **members}, set(members), canonical


def _rules(db, concept_id, known_units, members):
    if concept_id is None or not members:
        return [], {}
    table = ConversionRule.__table__
    rows = db.execute(_licensed(select(table), table).where(
        table.c.concept_id == concept_id, table.c.from_unit_id.in_(members), table.c.to_unit_id.in_(members),
    )).mappings()
    rules, snapshots = [], {}
    for row in rows:
        from_unit = known_units[row["from_unit_id"]]
        to_unit = known_units[row["to_unit_id"]]
        rule = UnitRule(
            key=row["key"], version=row["version"], concept_id=concept_id, from_unit=from_unit, to_unit=to_unit,
            **{field: row[field] for field in _RULE_FIELDS[1:7]},
        )
        rules.append(rule)
        snapshots[rule] = {
            "id": row["id"], "key": row["key"], "version": row["version"],
            "from_ucum_code": from_unit, "to_ucum_code": to_unit,
            **{field: row[field] for field in _RULE_FIELDS},
        }
    return rules, snapshots


def _bounds(content):
    if not isinstance(content, dict):
        raise PublicationError("invalid_reported_bounds")
    return Bounds(*(content.get(field) for field in _BOUNDS_FIELDS))


def _source_printed_interval(db, observation):
    raw = db.execute(select(Observation.raw).where(
        Observation.owner_id == observation["owner_id"], Observation.document_id == observation["document_id"],
        Observation.id == observation["observation_id"],
    )).one_or_none()
    if raw is None:
        raise PublicationError("invalid_observation_scope")
    return raw[0] is not None and json.loads(raw[0]).get("interval_text") is not None


def _catalogue_interval(db, concept_id, context, known_units, members):
    rows, candidates = {}, []
    table = ReferenceInterval.__table__
    if concept_id is not None and members:
        for row in db.execute(_licensed(select(table), table).where(
            table.c.concept_id == concept_id, table.c.kind == "laboratory_reference",
            table.c.unit_id.in_(members),
        )).mappings():
            candidate = IntervalCandidate(
                key=row["key"], version=row["version"], concept_id=concept_id, unit=known_units[row["unit_id"]],
                bounds=_bounds(dict(row)), kind=row["kind"], review_state=row["review_state"],
                **{field: row[field] for field in (*_CONTEXT_FIELDS, *_INTERVAL_LIMITS)},
            )
            rows[candidate] = dict(row)
            candidates.append(candidate)
    interval, reason = select_fallback(concept_id, context, candidates)
    return (rows[interval], interval.unit, interval.bounds, None) if interval else (None, None, None, reason)


def _provenance(db, interval):
    release = SourceRelease.__table__
    source = Source.__table__
    upstream = db.execute(select(release, source.c.key.label("source_key"), source.c.url,
                                 source.c.citation, source.c.publisher).join(
        source, source.c.id == release.c.source_id,
    ).where(release.c.id == interval["source_release_id"])).mappings().one()
    provenance = {key: interval[key] for key in (
        "source_release_id", "source_locator", "seed_release_id", "review_state",
        "reviewer", "reviewed_at", "review_notes", "evidence_summary",
    )}
    return {
        **provenance, "release": dict(upstream),
        "applicability": {field: _serial_date(interval[field]) for field in (*_CONTEXT_FIELDS, *_INTERVAL_LIMITS)},
    }


def _serial_date(value):
    return value.isoformat() if isinstance(value, date) else value


def _normalization(conversion: Conversion, comparator, unit_ids, rules, reported_bounds=None):
    if conversion.state not in _SUCCESS:
        return dict(
            state=conversion.state, reason=conversion.reason, value=None, unit_id=None,
            reported_bounds=None, rule_snapshot=None,
        )
    return dict(
        state=conversion.state, reason=None,
        value={"kind": "numeric", "decimal": conversion.value, "comparator": comparator, "text": None},
        unit_id=unit_ids[conversion.unit], reported_bounds=asdict(reported_bounds) if reported_bounds else None,
        rule_snapshot=rules.get(conversion.rule),
    )


def _applied(db, interval, context, original_text, original_unit, original_bounds,
             unit_id, unit, bounds, rule):
    return dict(
        origin="catalogue" if interval else "reported", kind="laboratory_reference",
        unit_id=unit_id, ucum_code=unit, bounds=asdict(bounds),
        original_text=original_text, original_bounds=asdict(original_bounds), original_ucum_code=original_unit,
        reference_interval_id=interval["id"] if interval else None,
        key=interval["key"] if interval else None, version=interval["version"] if interval else None,
        provenance=_provenance(db, interval) if interval else None,
        context=context, rule_snapshot=rule,
    )


def _align(convert, value, result_unit, interval_unit, bounds, destination, baseline):
    if result_unit is None or interval_unit is None:
        return None, None, "unit_unknown"
    targets = dict.fromkeys((destination, result_unit, interval_unit))
    reason = "conversion_unsupported"
    for target in targets:
        if result_unit == interval_unit:
            # The comparator threshold and same-unit bounds travel together.
            measured = convert(value, result_unit, target, bounds=bounds)
            if measured.state in _SUCCESS:
                # When canonical conversion fails, classification can still
                # use the unchanged, verified original units.
                normalized = baseline if target != destination and baseline.state not in _SUCCESS else measured
                return normalized, measured, None
            failure = measured.state
        else:
            measured = baseline if target == destination else convert(value, result_unit, target)
            if measured.state in _SUCCESS:
                endpoint = bounds.lower if bounds.lower is not None else bounds.upper
                applied = convert(endpoint, interval_unit, target, bounds=bounds)
                if applied.state in _SUCCESS:
                    return measured, applied, None
                failure = applied.state
            else:
                failure = measured.state
        if failure == "ambiguous":
            reason = "conversion_ambiguous"
    return None, None, reason


def interpret_observation(
    db: Connection, revision: dict, observation: dict, *, formulas=None,
) -> InterpretationDraft:
    """Resolve, normalize and snapshot one reviewed observation before confirmation."""
    context = _context(db, revision, observation)
    reviewed = observation["reviewed"]
    snapshot = {
        **asdict(context), "collection_day": _serial_date(context.collection_day), "property": reviewed.get("property"),
    }
    value = reviewed["value"]
    if value["kind"] == "qualitative":
        return InterpretationDraft(
            "not_applicable", "qualitative_result", ENGINE_VERSION, snapshot,
            normalization=dict(state="not_applicable", reason=None, value=None, unit_id=None,
                               reported_bounds=None, rule_snapshot=None),
        )

    if value["kind"] != "numeric":
        raise PublicationError("unparsed_reviewed_value")
    result_decimal, comparator = value["decimal"], value["comparator"]
    printed = reviewed["reported_interval"]
    concept_id = observation["concept_id"]
    result_unit_id, interval_unit_id = reviewed.get("unit_id"), printed.get("unit_id")
    for unit_id in (result_unit_id, interval_unit_id):
        if unit_id is not None and (type(unit_id) is not int or not 1 <= unit_id < 2 ** 63):
            raise PublicationError("invalid_reviewed_unit")
    known_units, members, canonical = _units(db, concept_id, (result_unit_id, interval_unit_id))
    unit_ids = {code: id_ for id_, code in known_units.items()}
    rules, rule_snapshots = _rules(db, concept_id, known_units, members)
    result_unit = known_units.get(result_unit_id)
    destination = canonical or result_unit

    def convert(decimal, source, target, bounds=None):
        return convert_measurement(
            decimal, source, target, concept_id=concept_id, rules=rules, bounds=bounds,
            context=snapshot, formulas=formulas,
        )

    state = printed["state"]
    if state == "absent":
        if _source_printed_interval(db, observation):
            raise PublicationError("unreviewed_reported_interval")
        interval, interval_unit, bounds, refusal = _catalogue_interval(db, concept_id, context, known_units, members)
    elif state == "parsed":
        bounds = _bounds(printed.get("bounds"))
        interval, interval_unit, refusal = None, known_units.get(interval_unit_id), None
    elif state in ("cleared", "unparsed"):
        interval, interval_unit, bounds, refusal = None, None, None, f"{state}_reported_interval"
    else:
        raise PublicationError("invalid_reported_interval")
    if bounds is not None:
        try:
            classify_numeric(result_decimal, comparator, interval_unit, bounds, interval_unit)
        except ValueError as error:
            raise PublicationError("invalid_reported_bounds") from error

    shared_reported_bounds = bounds if state == "parsed" and result_unit == interval_unit else None
    baseline = convert(result_decimal, result_unit, destination, bounds=shared_reported_bounds)
    normalization = _normalization(baseline, comparator, unit_ids, rule_snapshots, baseline.bounds)
    if refusal is not None:
        status = "unknown" if state == "absent" else "indeterminate"
        return InterpretationDraft(status, refusal, ENGINE_VERSION, snapshot, normalization=normalization)
    if bounds is None:
        raise PublicationError("invalid_reported_bounds")

    normalized, applied, refusal = _align(
        convert, result_decimal, result_unit, interval_unit, bounds, destination, baseline,
    )
    if refusal is not None:
        return InterpretationDraft("indeterminate", refusal, ENGINE_VERSION, snapshot, normalization=normalization)
    comparison_value = normalized.value if normalized.state in _SUCCESS else result_decimal
    status, reason = classify_numeric(comparison_value, comparator, applied.unit, applied.bounds, applied.unit)
    normalization = _normalization(
        normalized, comparator, unit_ids, rule_snapshots, applied.bounds if state == "parsed" else None,
    )
    return InterpretationDraft(
        status, reason, ENGINE_VERSION, snapshot,
        applied_interval=_applied(
            db, interval, snapshot, printed.get("text") if state == "parsed" else None, interval_unit, bounds,
            unit_ids[applied.unit], applied.unit, applied.bounds, rule_snapshots.get(applied.rule),
        ),
        normalization=normalization,
    )
