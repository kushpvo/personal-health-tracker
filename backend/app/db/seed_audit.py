"""Inventory the frozen legacy catalogue and report outstanding review findings."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path

SEED_DIR = Path(__file__).with_name("seed")
LEGACY_ROW_COUNT = 104


def row_digest(row: dict) -> str:
    """Fingerprint the complete row independently of JSON formatting or key order."""
    data = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(data.encode("utf-8")).hexdigest()


def audit_legacy_seed(rows: list[dict], ledger: dict) -> dict:
    findings = []

    def add(severity: str, code: str, message: str, *legacy_keys: str) -> None:
        findings.append({
            "severity": severity,
            "code": code,
            "legacy_keys": list(legacy_keys),
            "message": message,
        })

    entries = ledger["entries"]
    keys = [entry["legacy_key"] for entry in entries]
    expected_keys = {f"legacy-{ordinal:03}" for ordinal in range(1, LEGACY_ROW_COUNT + 1)}
    if len(keys) != LEGACY_ROW_COUNT or set(keys) != expected_keys:
        add("error", "invalid_legacy_keys", "The ledger must contain each frozen legacy key exactly once.")

    rows_by_digest = defaultdict(list)
    for row in rows:
        rows_by_digest[row_digest(row)].append(row)
    row_counts = {digest: len(group) for digest, group in rows_by_digest.items()}
    ledger_counts = Counter(entry["row_sha256"] for entry in entries)
    if row_counts != ledger_counts:
        add("error", "coverage_mismatch", "The ledger fingerprints do not account for all legacy source rows.")

    code_keys = defaultdict(list)
    accounted_rows = 0
    pending_rows = 0
    for entry in sorted(entries, key=lambda item: item["legacy_key"]):
        key = entry["legacy_key"]
        status = entry.get("status")
        pending_rows += status == "pending"
        has_concept = _has_text(entry.get("concept_key"))
        has_retirement = _has_text(entry.get("retirement_reason"))
        has_disposition = {
            "pending": not has_concept and not has_retirement,
            "mapped": has_concept and not has_retirement,
            "retired": has_retirement and not has_concept,
        }
        if not (
            _has_text(entry.get("owner"))
            and _has_text(entry.get("reason"))
            and has_disposition.get(status)
        ):
            add("error", "invalid_disposition", "The ledger entry lacks a consistent review disposition.", key)

        matching_rows = rows_by_digest[entry["row_sha256"]]
        if not matching_rows:
            add("error", "missing_legacy_row", "No remaining source row matches the ledger fingerprint.", key)
            continue
        row = matching_rows.pop()
        accounted_rows += 1
        name = row["name"]
        if entry["legacy_name"] != name:
            add("error", "legacy_name_mismatch", "The ledger name differs from the frozen source row.", key)
        if row.get("loinc_code"):
            code_keys[row["loinc_code"]].append(key)
        if not row.get("source"):
            add("review", "missing_provenance", f"{name} lacks per-record source evidence.", key)

        conversions = row.get("unit_conversions") or {}
        if not any(conversions.values()):
            add("review", "empty_conversions", f"{name} has no conversion rules.", key)
        default_unit = _normalize_unit(row.get("default_unit") or "")
        for alternate in sorted(set(row.get("alternate_units") or [])):
            unit = _normalize_unit(alternate)
            if unit == default_unit:
                continue
            # Legacy normalization looks up the normalized unit in the original table.
            missing_directions = [
                f"{source} -> {target}"
                for source, target in ((unit, default_unit), (default_unit, unit))
                if not _has_legacy_rule(conversions, source, target)
            ]
            if missing_directions:
                missing = ", ".join(missing_directions)
                add(
                    "review",
                    "unsupported_alternate_unit",
                    f"{name} lists {alternate} without usable conversion rules for {missing}.",
                    key,
                )

    for code, legacy_keys in sorted(code_keys.items()):
        if len(legacy_keys) > 1:
            add("review", "duplicate_code", f"LOINC {code} is shared by {len(legacy_keys)} legacy rows.", *legacy_keys)

    return {
        "mode": "legacy_audit",
        "source_rows": len(rows),
        "accounted_rows": accounted_rows,
        "pending_rows": pending_rows,
        "findings": findings,
    }


def _has_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _normalize_unit(unit: str) -> str:
    return unit.strip().replace("µ", "u").replace("μ", "u")


def _has_legacy_rule(conversions: dict, source: str, target: str) -> bool:
    targets = conversions.get(source)
    if not isinstance(targets, dict):
        return False
    rule = targets.get(target)
    factor = rule.get("factor") if isinstance(rule, dict) else rule
    offset = rule.get("offset", 0) if isinstance(rule, dict) else 0
    return _is_finite_number(factor) and factor > 0 and _is_finite_number(offset)


def _is_finite_number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _print_report(report: dict, output_format: str) -> None:
    if output_format == "json":
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    print(
        f"Legacy seed audit — {report['accounted_rows']}/{report['source_rows']} rows accounted for, "
        f"{report['pending_rows']} pending curation. Approved-seed validation is separate."
    )
    for finding in report["findings"]:
        keys = ", ".join(finding["legacy_keys"])
        location = f" ({keys})" if keys else ""
        print(f"{finding['severity'].upper()} {finding['code']}{location}: {finding['message']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)

    rows = json.loads((SEED_DIR / "biomarkers.json").read_text(encoding="utf-8"))
    ledger = json.loads((SEED_DIR / "audit-ledger.json").read_text(encoding="utf-8"))
    report = audit_legacy_seed(rows, ledger)
    _print_report(report, args.format)
    return int(any(finding["severity"] == "error" for finding in report["findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
