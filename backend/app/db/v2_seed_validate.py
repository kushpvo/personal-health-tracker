"""Dry-run validation of an approved v2 seed manifest in a temporary SQLite database."""

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
from itertools import combinations
import json
from pathlib import Path

from sqlalchemy import select

from app.db.v2_base import create_v2_engine
from app.db.v2_catalogue import ConceptCode, ConceptUnit, ConversionRule, CuratedAlias, TestConcept, Unit
from app.db.v2_schema import initialize_database
from app.db.v2_seed import SeedImportError, import_seed


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    code: str
    path: str
    message: str


_ERROR_MESSAGES = {
    "approval_required": "The seed release and each source must have approved reviews.",
    "constraint_violation": "The record violates a catalogue constraint.",
    "duplicate_record": "The manifest repeats a catalogue identity.",
    "existing_record_conflict": "This identity already exists with different fields.",
    "expected_canonical_decimal": "Use a canonical decimal string within the supported precision.",
    "expected_date": "Use a complete calendar date in YYYY-MM-DD format.",
    "expected_utc_instant": "Use a UTC timestamp with seconds and a trailing Z.",
    "invalid_unit_code": "Use a unit code without padding or nonprintable characters.",
    "permission_required": "Runtime import requires verified permission to use the source.",
    "release_key_conflict": "This seed release key already identifies different content.",
    "rename_conflict": "The expected previous display name differs from the stored name.",
    "rename_target_missing": "Import the prior release that owns the concept before validating a rename.",
    "required": "Provide the required field.",
    "unexpected_field": "This field is outside the approved runtime manifest contract.",
    "unregistered_formula": "The formula has no registered implementation.",
    "unresolved_approved_reference": "The referenced concept, unit or code is missing or lacks approval.",
    "unresolved_source": "Declare the referenced source in this release's source manifest.",
}
_ALIAS_QUALIFIERS = ("lab", "specimen", "property", "method")
_RULE_QUALIFIERS = ("specimen", "property", "method")


def _can_overlap(left, right, qualifiers):
    return all(left[field] is None or right[field] is None or left[field] == right[field] for field in qualifiers)


def _warnings(db):
    warning = []
    approved_concepts = {
        row.id: row
        for row in db.execute(select(TestConcept.__table__).where(
            TestConcept.review_state == "approved", TestConcept.active.is_(True),
        )).mappings()
    }

    aliases = defaultdict(list)
    alias_rows = db.execute(select(CuratedAlias.__table__).where(
        CuratedAlias.review_state == "approved",
    )).mappings()
    for row in alias_rows:
        if row.concept_id in approved_concepts:
            aliases[row.normalized_label].append(row)
    for label, rows in sorted(aliases.items()):
        concepts = {
            approved_concepts[row.concept_id].key
            for left, right in combinations(rows, 2)
            if left.concept_id != right.concept_id and _can_overlap(left, right, _ALIAS_QUALIFIERS)
            for row in (left, right)
        }
        if concepts:
            warning.append(Diagnostic(
                "warning", "ambiguous_alias", "$.catalogue.curated_aliases",
                f"Alias {label!r} has overlapping mappings to {', '.join(sorted(concepts))}.",
            ))

    codes = defaultdict(set)
    code_rows = db.execute(select(ConceptCode.__table__).where(
        ConceptCode.review_state == "approved",
    )).mappings()
    for row in code_rows:
        if row.concept_id in approved_concepts:
            codes[(row.system, row.code)].add(approved_concepts[row.concept_id].key)
    for (system, code), concepts in sorted(codes.items()):
        if len(concepts) > 1:
            warning.append(Diagnostic(
                "warning", "shared_code", "$.catalogue.concept_codes",
                f"Code {system!r} / {code!r} has mappings to {', '.join(sorted(concepts))}.",
            ))

    canonical = {}
    supported = defaultdict(set)
    memberships = db.execute(select(ConceptUnit.concept_id, Unit.ucum_code, ConceptUnit.purpose).join(
        Unit, Unit.id == ConceptUnit.unit_id,
    ).where(ConceptUnit.review_state == "approved", Unit.review_state == "approved"))
    for concept_id, unit, purpose in memberships:
        if concept_id in approved_concepts:
            if purpose == "canonical":
                canonical[concept_id] = unit
            else:
                supported[concept_id].add(unit)

    units = dict(db.execute(select(Unit.id, Unit.ucum_code)).all())
    directions = defaultdict(list)
    rules = db.execute(select(ConversionRule.__table__).where(
        ConversionRule.review_state == "approved",
    )).mappings()
    for rule in rules:
        concept = approved_concepts.get(rule.concept_id)
        if concept is not None and _can_overlap(rule, concept, _RULE_QUALIFIERS):
            directions[(concept.id, units[rule.from_unit_id], units[rule.to_unit_id])].append(rule)

    for concept_id, alternates in sorted(supported.items(), key=lambda item: approved_concepts[item[0]].key):
        concept = approved_concepts[concept_id]
        target = canonical.get(concept_id)
        if target is None:
            warning.append(Diagnostic(
                "warning", "missing_canonical_unit", "$.catalogue.concept_units",
                f"{concept.key!r} has supported units without an approved canonical unit.",
            ))
            continue
        for unit in sorted(alternates):
            for from_unit, to_unit in ((unit, target), (target, unit)):
                rules = directions[(concept_id, from_unit, to_unit)]
                prefix = f"{concept.key!r} supports {unit!r}."
                if not rules:
                    warning.append(Diagnostic(
                        "warning", "supported_unit_without_conversion", "$.catalogue.conversion_rules",
                        f"{prefix} No compatible direct rule from {from_unit!r} to {to_unit!r}.",
                    ))
                elif all(any(rule[field] is not None and concept[field] is None for field in _RULE_QUALIFIERS)
                         for rule in rules):
                    warning.append(Diagnostic(
                        "warning", "conversion_needs_context", "$.catalogue.conversion_rules",
                        f"{prefix} Rules from {from_unit!r} to {to_unit!r} require additional context.",
                    ))
                if any(_can_overlap(left, right, _RULE_QUALIFIERS) for left, right in combinations(rules, 2)):
                    warning.append(Diagnostic(
                        "warning", "overlapping_conversion_rules", "$.catalogue.conversion_rules",
                        f"{prefix} Rules from {from_unit!r} to {to_unit!r} can apply in the same context.",
                    ))
    return warning


def validate_seed(manifest, *, baselines=(), formula_ids=frozenset()) -> list[Diagnostic]:
    """Use the importer as the authority for errors, then report catalogue review warnings."""
    engine = create_v2_engine("sqlite://")
    path_prefix = ""
    try:
        initialize_database(engine)
        for index, baseline in enumerate(baselines):
            path_prefix = f"baseline[{index}]:"
            import_seed(engine, baseline, formula_ids=formula_ids)
        path_prefix = ""
        import_seed(engine, manifest, formula_ids=formula_ids)
        with engine.connect() as db:
            return _warnings(db)
    except SeedImportError as error:
        return [Diagnostic(
            "error", error.code, path_prefix + error.path,
            error.detail or _ERROR_MESSAGES.get(error.code, "The manifest does not satisfy the import contract."),
        )]
    finally:
        engine.dispose()


def _unique_properties(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("JSON properties must be unique.")
        result[key] = value
    return result


def _read_manifest(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_properties)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Reports the first blocking import error, or review warnings after successful import.",
    )
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--baseline", action="append", type=Path, default=[],
                        help="Apply an earlier approved manifest in memory before checking the new release. Repeat in order.")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    manifests = []
    diagnostics = []
    for path in (*args.baseline, args.manifest):
        try:
            manifests.append(_read_manifest(path))
        except (ValueError, OSError) as error:
            diagnostics.append(Diagnostic("error", "unreadable_manifest", str(path), str(error)))
    if not diagnostics:
        diagnostics = validate_seed(manifests[-1], baselines=manifests[:-1])
    valid = all(item.severity != "error" for item in diagnostics)
    if args.format == "json":
        print(json.dumps({"valid": valid, "diagnostics": [asdict(item) for item in diagnostics]}, ensure_ascii=False))
    else:
        print("Manifest passed the staged import." if valid else "Manifest failed the staged import.")
        for item in diagnostics:
            print(f"{item.severity.upper()} {item.code} at {item.path}. {item.message}")
    return int(not valid)


if __name__ == "__main__":
    raise SystemExit(main())
