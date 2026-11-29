"""Extract labeled collection and report date candidates with page evidence."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class SourceEvidence:
    page_number: int
    line_number: int
    source_line: str
    raw_text: str


@dataclass(frozen=True)
class DateCandidate:
    evidence: SourceEvidence
    value: str | None
    precision: str
    confidence: str
    possible_values: tuple[str, ...] = ()


@dataclass(frozen=True)
class DateSelection:
    status: str
    selected: DateCandidate | None
    candidates: tuple[DateCandidate, ...]


@dataclass(frozen=True)
class ExtractionMetadata:
    collection_date: DateSelection
    report_date: DateSelection
    lab_candidates: tuple[SourceEvidence, ...]


_COLLECTION_LABEL = (
    r"specimen collection date|collection date(?:[ /]time)?|specimen date|date collected|"
    r"collected(?: on)?|drawn(?: on)?"
)
_REPORT_LABEL = r"report date(?:[ /]time)?|date reported|reported(?: on)?"
_DATE_LINE = re.compile(
    rf"^[ \t]*(?:(?P<collection>{_COLLECTION_LABEL})|{_REPORT_LABEL}|(?P<short_report>report))"
    r"(?:(?P<colon>[ \t]*:[ \t]*)|[ \t]+)(?P<value>\S(?:.*\S)?)[ \t]*$",
    re.IGNORECASE,
)
_LAB_LINE = re.compile(
    r"^[ \t]*(?:lab|laboratory|testing lab(?:oratory)?)[ \t]*:[ \t]*(?P<value>\S(?:.*\S)?)[ \t]*$",
    re.IGNORECASE,
)

_MONTHS = {
    name: month
    for month, names in enumerate(
        (
            ("jan", "january"), ("feb", "february"), ("mar", "march"),
            ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
            ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"),
            ("nov", "november"), ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
_MONTH = rf"(?:{'|'.join(_MONTHS)})\.?"
_NAMED_FIRST = re.compile(
    rf"(?P<month>{_MONTH})[ \t]+(?P<day>[0-9]{{1,2}}),?[ \t]+(?P<year>[0-9]{{4}})",
    re.IGNORECASE,
)
_NAMED_SECOND = re.compile(
    rf"(?P<day>[0-9]{{1,2}})[ \t-]+(?P<month>{_MONTH})[ \t-]+(?P<year>[0-9]{{4}})",
    re.IGNORECASE,
)
_NAMED_MONTH = re.compile(rf"(?P<month>{_MONTH})[ \t]+(?P<year>[0-9]{{4}})", re.IGNORECASE)
_DATE_LIKE = re.compile(rf"(?:[0-9]|{_MONTH}\b)", re.IGNORECASE)
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_ISO_MONTH = re.compile(r"([0-9]{4})-([0-9]{2})")
_YEAR = re.compile(r"[0-9]{4}")
_LOCAL = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})")
_PRINTED_TIME = re.compile(
    r"(?<=[0-9])(?:[Tt]|[ \t]+)[0-9]{1,2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
    r"(?:[ \t]*(?:am|pm))?(?:[ \t]*(?:Z|UTC|[+-][0-9]{2}:?[0-9]{2}))?$",
    re.IGNORECASE,
)


def _day_value(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _date_values(raw_text: str) -> tuple[str, ...]:
    without_time = _PRINTED_TIME.sub("", raw_text)
    if _ISO_DATE.fullmatch(without_time):
        year, month, day = map(int, without_time.split("-"))
        value = _day_value(year, month, day)
        return (value,) if value else ()

    for pattern in (_NAMED_FIRST, _NAMED_SECOND):
        match = pattern.fullmatch(without_time)
        if match:
            month = _MONTHS[match["month"].rstrip(".").lower()]
            value = _day_value(int(match["year"]), month, int(match["day"]))
            return (value,) if value else ()

    local = _LOCAL.fullmatch(without_time)
    if local:
        left, right, year = int(local[1]), int(local[3]), int(local[4])
        values = (_day_value(year, left, right), _day_value(year, right, left))
        return tuple(sorted({value for value in values if value}))

    # A time alongside partial date evidence is inconsistent. Preserve it as unparsed.
    if raw_text != without_time:
        return ()
    iso_month = _ISO_MONTH.fullmatch(raw_text)
    named_month = _NAMED_MONTH.fullmatch(raw_text)
    if iso_month or named_month:
        year = int(iso_month[1] if iso_month else named_month["year"])
        month = int(iso_month[2]) if iso_month else _MONTHS[named_month["month"].rstrip(".").lower()]
        return (f"{year:04}-{month:02}",) if _day_value(year, month, 1) else ()
    if _YEAR.fullmatch(raw_text) and int(raw_text) > 0:
        return (raw_text,)
    return ()


def _date_candidate(evidence: SourceEvidence) -> DateCandidate:
    values = _date_values(evidence.raw_text)
    if len(values) == 1:
        value = values[0]
        precision = {4: "year", 7: "month", 10: "day"}[len(value)]
        return DateCandidate(evidence, value, precision, "unambiguous", values)
    confidence = "ambiguous" if values else "unparsed"
    return DateCandidate(evidence, None, "unknown", confidence, values)


def _select(candidates: list[DateCandidate]) -> DateSelection:
    evidence = tuple(candidates)
    if not candidates:
        return DateSelection("missing", None, evidence)
    if any(candidate.confidence == "ambiguous" for candidate in candidates):
        return DateSelection("ambiguous", None, evidence)
    if any(candidate.value is None for candidate in candidates):
        return DateSelection("unparsed", None, evidence)
    selected = max(candidates, key=lambda candidate: len(candidate.value or ""))
    if all(selected.value.startswith(candidate.value) for candidate in candidates):
        return DateSelection("resolved", selected, evidence)
    return DateSelection("conflicting", None, evidence)


def extract_metadata(pages: Iterable[tuple[int, str]]) -> ExtractionMetadata:
    """Capture separately labeled dates and lab candidates from numbered pages."""
    collection = []
    reports = []
    labs = []
    for page_number, page_text in pages:
        for line_number, source_line in enumerate(page_text.splitlines(), start=1):
            match = _DATE_LINE.fullmatch(source_line)
            if match and (
                _DATE_LIKE.match(match["value"]) or (match["colon"] and not match["short_report"])
            ):
                evidence = SourceEvidence(page_number, line_number, source_line, match["value"])
                target = collection if match["collection"] else reports
                target.append(_date_candidate(evidence))
                continue
            lab = _LAB_LINE.fullmatch(source_line)
            if lab:
                labs.append(SourceEvidence(page_number, line_number, source_line, lab["value"]))
    return ExtractionMetadata(_select(collection), _select(reports), tuple(labs))
