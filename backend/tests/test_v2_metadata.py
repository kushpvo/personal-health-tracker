from app.services.v2_metadata import extract_metadata


def test_collection_and_report_have_separate_precision_and_page_evidence():
    pages = [
        (1, "Laboratory: Fictional Laboratory\nReport: Jan 2025"),
        (2, "\n  Collected: 16 Jan 2025 14:35 UTC  \nUpload date: 2025-01-30"),
    ]

    result = extract_metadata(pages)

    collection = result.collection_date.selected
    report = result.report_date.selected
    assert (collection.value, collection.precision, collection.confidence) == ("2025-01-16", "day", "unambiguous")
    assert (report.value, report.precision) == ("2025-01", "month")
    assert (collection.evidence.page_number, collection.evidence.line_number) == (2, 2)
    assert collection.evidence.raw_text == "16 Jan 2025 14:35 UTC"
    assert collection.evidence.source_line == pages[1][1].splitlines()[1]
    assert report.evidence.page_number == 1
    assert report.evidence.source_line == "Report: Jan 2025"
    assert result.lab_candidates[0].raw_text == "Fictional Laboratory"


def test_ambiguous_numeric_date_keeps_both_candidates_and_does_not_use_report_date():
    result = extract_metadata([(1, "Collection Date: 03/04/2025\nReported on: 2025-04-08")])

    assert result.collection_date.status == "ambiguous"
    assert result.collection_date.selected is None
    candidate, = result.collection_date.candidates
    assert candidate.evidence.raw_text == "03/04/2025"
    assert candidate.possible_values == ("2025-03-04", "2025-04-03")
    assert result.report_date.selected.value == "2025-04-08"


def test_unlabeled_dates_and_upload_dates_do_not_become_collection_dates():
    result = extract_metadata([(1, "15/03/2025\nUploaded: 2025-03-20\nCollected by Test Person\nDate of service: 2025-03-15")])

    assert result.collection_date.status == "missing"
    assert result.collection_date.candidates == ()
    assert result.report_date.status == "missing"


def test_conflicting_known_dates_remain_reviewable_and_invalid_dates_remain_unparsed():
    result = extract_metadata([
        (1, "Collection Date: 13/04/2025\nReport Date: 2025-02-29"),
        (2, "Date collected: April 14, 2025"),
    ])

    assert result.collection_date.status == "conflicting"
    assert result.collection_date.selected is None
    assert [c.value for c in result.collection_date.candidates] == ["2025-04-13", "2025-04-14"]
    assert result.report_date.status == "unparsed"
    assert result.report_date.selected is None
    assert result.report_date.candidates[0].evidence.raw_text == "2025-02-29"


def test_compatible_repeated_evidence_uses_most_precise_explicit_candidate():
    result = extract_metadata([
        (1, "Collected: 2025\nDate reported: 04/04/2025"),
        (2, "Collection Date: April 2025\nCollection Date: 2025-04-06T00:15:00+05:30"),
    ])

    assert result.collection_date.status == "resolved"
    assert result.collection_date.selected.value == "2025-04-06"
    assert [c.precision for c in result.collection_date.candidates] == ["year", "month", "day"]
    assert result.report_date.selected.value == "2025-04-04"
