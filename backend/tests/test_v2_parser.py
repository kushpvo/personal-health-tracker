from dataclasses import asdict
import json
from pathlib import Path

from app.services.v2_parser import extract_observations


def test_page_contract_preserves_repeats_and_exact_source_evidence():
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "v2_contract.json").read_text(encoding="utf-8")
    )
    page = fixture["extraction_page_response"]["page_text"]
    expected = [item["raw"] for item in fixture["extracted_draft_response"]["observations"]]

    actual = [asdict(row) for row in extract_observations(page)]

    assert actual == expected
    assert actual[0]["source_line"] == actual[1]["source_line"]
    assert (actual[0]["line_start"], actual[1]["line_start"]) == (3, 4)


def test_preserves_original_spellings_and_flag_positions():
    source = (
        "  Fictional haemoglobin\t≤ 5.00000\tH\tB/L\t( < 7,0 )  \n"
        "Neutral marker  1.250E−4 μg/L −2.3e-4 – 7.00e-4 ng/L  LL\n"
        "Differential  5.00%  > 2,0 %\n"
        "Fictional platelet count 4.38 10^3/uL 3.30 - 7.00\n"
        "Marker 142 (130-170) g/L\n"
    )
    rows = extract_observations(source)

    assert [(r.label, r.value_text, r.comparator_text, r.unit_text, r.interval_text, r.flag_text) for r in rows] == [
        ("Fictional haemoglobin", "5.00000", "≤", "B/L", "( < 7,0 )", "H"),
        ("Neutral marker", "1.250E−4", None, "μg/L", "−2.3e-4 – 7.00e-4 ng/L", "LL"),
        ("Differential", "5.00", None, "%", "> 2,0 %", None),
        ("Fictional platelet count", "4.38", None, "10^3/uL", "3.30 - 7.00", None),
        ("Marker", "142", None, "g/L", "(130-170)", None),
    ]
    assert rows[0].source_line == source.splitlines()[0]


def test_retains_qualitative_and_uncertain_cells_without_guessing():
    source = (
        "Specimen marker | Not  Detected | (Negative)\n"
        "Fictional result  Trace\n"
        "Fictional screen | POSITIVE | A\n"
        "Fictional band 1+ (Negative)\n"
        "Uncertain marker | < 1.O | £L | (see note) | HH\n"
        "Ambiguous punctuation  1,234.50  custom\n"
        "Unfinished exponent  2e-  g/L\n"
        "Ratio  4.2    1    See note\n"
    )
    rows = extract_observations(source)

    assert [(r.value_text, r.comparator_text, r.unit_text, r.interval_text, r.flag_text) for r in rows] == [
        ("Not  Detected", None, None, "(Negative)", None),
        ("Trace", None, None, None, None),
        ("POSITIVE", None, None, None, "A"),
        ("1+", None, None, "(Negative)", None),
        ("1.O", "<", "£L", "(see note)", "HH"),
        ("1,234.50", None, "custom", None, None),
        ("2e-", None, "g/L", None, None),
        ("4.2", None, "1", "See note", None),
    ]


def test_decorated_rows_keep_source_text_and_ignore_clear_headers():
    source = (
        "PATIENT: Fictional Person  25  years\n"
        "Collection date: 15/03/2025\n"
        "Page 2 of 3\n"
        "TEST NAME  RESULT  FLAG  UNITS  REFERENCE INTERVAL\n"
        "' Fictional TSH ' 13.80 ' mIU/L ' (0.27-4.20) 'HH\n"
        "  This is free text with unsupported 12 trailing words\n"
        "Measured marker  4.5   g/L\n"
        "Measured marker 5.5   g/L\n"
    )
    rows = extract_observations(source)

    assert [row.line_start for row in rows] == [5, 7, 8]
    assert [(row.value_text, row.flag_text) for row in rows] == [
        ("13.80", "HH"), ("4.5", None), ("5.5", None),
    ]
    assert rows[0].source_line == source.splitlines()[4]
