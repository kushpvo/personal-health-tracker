"""Extract review candidates from a single page without normalizing its evidence."""

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class RawObservation:
    label: str
    value_text: str
    source_line: str
    line_start: int
    line_end: int
    comparator_text: str | None = None
    unit_text: str | None = None
    interval_text: str | None = None
    flag_text: str | None = None
    specimen_text: str | None = None
    method_text: str | None = None
    code_system: str | None = None
    code_text: str | None = None


_NUMBER = r"[+\-−]?(?:[0-9]+(?:[.,][0-9]+)*(?:[.,](?![0-9]))?|[.,][0-9]+)(?:[eE][+\-−]?[0-9]+)?"
_COMPARATOR = r"<=|>=|≤|≥|<|>|="
_QUALITATIVE = (
    r"not[ \t]+detected|non[ \t-]*reactive|detected|reactive|positive|negative|"
    r"trace|absent|present|equivocal|indeterminate|[0-9]+\+"
)
_UNIT = r"(?:[A-Za-zµμ%°£×][A-Za-z0-9µμ%°·×^*/._+²³⁹¹−-]*|[0-9]+(?:\^[0-9]+)?/[A-Za-zµμ][A-Za-z0-9/µμ^−-]*|1)"
# A slash or percent can mark an attached unit. Plain attached letters may be
# part of a malformed result, so leave them for review in explicit table cells.
_ATTACHED_UNIT = r"(?:%|[A-Za-zµμ][A-Za-z0-9µμ.^-]*/[A-Za-zµμ])"
_VALUE_START = re.compile(
    rf"(?:(?P<comparator>{_COMPARATOR})[ \t]*)?"
    rf"(?P<value>{_QUALITATIVE}|{_NUMBER})"
    rf"(?=$|[ \t\u00a0(\[]|{_ATTACHED_UNIT})",
    re.IGNORECASE,
)
_COMPARATOR_START = re.compile(rf"^(?:{_COMPARATOR})")
_UNIT_START = re.compile(rf"{_UNIT}(?=$|[ \t\u00a0(\[])")
_FLAG_START = re.compile(
    r"(?:H[ \t]+H|L[ \t]+L|HH|LL|H|L|N|A|HIGH|LOW|ABNORMAL|CRITICAL|\*)(?=$|[ \t\u00a0(\[])",
    re.IGNORECASE,
)
_LIMIT = rf"(?:(?:{_COMPARATOR})[ \t]*)?{_NUMBER}"
_INTERVAL_START = re.compile(
    rf"(?:\([^()]*\)|\[[^\[\]]*\]|see[ \t]+note|"
    rf"{_LIMIT}[ \t]*(?:[-–—−]|[ \t]+to[ \t]+)[ \t]*{_LIMIT}|"
    rf"(?:{_COMPARATOR})[ \t]*{_NUMBER})(?=$|[ \t\u00a0]|{_ATTACHED_UNIT})",
    re.IGNORECASE,
)
_WIDE_SEPARATOR = re.compile(r"\t+|[ \u00a0]{2,}")
_WORD_SEPARATOR = re.compile(r"[ \t\u00a0]+")
_PIPE_CELL = re.compile(r"\|")
_DECORATED_CELL = re.compile(r"\||(?<!\w)['‘!]|['‘!](?=\s|$)")
_HEADER = re.compile(
    r"^(?:(?:patient|physician|collected|drawn|collection date|report date|date of service|"
    r"specimen date|date collected|date reported|date|lab|specimen)[ \t]*:|"
    r"(?:test name|component|your value|result|reference interval|units?|flag)(?:[ \t]{2,}|\t|$)|"
    r"page[ \t]+[0-9]+\b)",
    re.IGNORECASE,
)
_LABEL_LETTER = re.compile(r"[^\W\d_]")


@dataclass(frozen=True)
class _Fields:
    value_text: str
    comparator_text: str | None
    unit_text: str | None
    interval_text: str | None
    flag_text: str | None


def _tail_fields(tail: str) -> tuple[str | None, str | None, str | None] | None:
    unit = interval = flag = None
    while tail := tail.lstrip(" \t\u00a0"):
        interval_match = _INTERVAL_START.match(tail)
        flag_match = _FLAG_START.match(tail)
        unit_match = _UNIT_START.match(tail)
        if interval_match and interval is None:
            interval = interval_match[0]
            tail = tail[interval_match.end():]
            # An unparenthesized interval may print its own unit after the bounds.
            # Keep it in the interval literal when the result already has a unit.
            trailing = tail.lstrip(" \t\u00a0")
            interval_unit = _UNIT_START.match(trailing)
            if unit and interval_unit and not _FLAG_START.match(trailing) and re.search(r"[0-9]", interval) and interval[0] not in "([":
                interval += tail[:len(tail) - len(trailing) + interval_unit.end()]
                tail = trailing[interval_unit.end():]
        elif flag_match and flag is None:
            flag = flag_match[0]
            tail = tail[flag_match.end():]
        elif unit_match and not flag_match and unit is None:
            unit = unit_match[0]
            tail = tail[unit_match.end():]
        else:
            return None
    return unit, interval, flag


def _known_fields(result: str) -> _Fields | None:
    match = _VALUE_START.match(result)
    if match is None:
        return None
    tail = _tail_fields(result[match.end():])
    if tail is None:
        return None
    return _Fields(match["value"], match["comparator"], *tail)


def _literal_fields(value_cell: str, tail: str = "") -> _Fields:
    """Keep an explicit but unclassified result cell for human review."""
    comparator = _COMPARATOR_START.match(value_cell)
    if comparator and value_cell[comparator.end():].strip():
        value_cell = value_cell[comparator.end():].strip()
    else:
        comparator = None
    return _Fields(
        value_cell, comparator[0] if comparator else None,
        *(_tail_fields(tail) or (None, None, None)),
    )


def _extract_fields(line: str) -> tuple[str, _Fields] | None:
    if "|" in line or line.startswith(("'", "‘", "!")):
        separator = _DECORATED_CELL if line.startswith(("'", "‘", "!")) else _PIPE_CELL
        cells = [cell.strip() for cell in separator.split(line) if cell.strip()]
        if len(cells) >= 2:
            label, result, *tail = cells
            fields = _known_fields(result + (" " + " ".join(tail) if tail else ""))
            return label, fields or _literal_fields(result, " ".join(tail))

    parts = _WIDE_SEPARATOR.split(line, maxsplit=1)
    if len(parts) == 2:
        label, result = parts
        fields = _known_fields(result)
        if fields is not None:
            return label, fields

    # A flattened row needs a recognized value and some structure after it.
    # Test the first plausible boundary only so a later reference value cannot
    # become the result when the first candidate's trailing fields are unclear.
    for separator in _WORD_SEPARATOR.finditer(line):
        label = line[:separator.start()]
        result = line[separator.end():]
        if _VALUE_START.match(result) is None:
            continue
        fields = _known_fields(result)
        if fields and (fields.unit_text or fields.interval_text or fields.flag_text):
            return label, fields
        break
    if len(parts) == 2:
        label, result = parts
        return label, _literal_fields(*_WIDE_SEPARATOR.split(result, maxsplit=1))
    return None


def extract_observations(page_text: str) -> list[RawObservation]:
    """Return candidate rows in page order with 1-based evidence line numbers."""
    observations = []
    for line_number, source_line in enumerate(page_text.splitlines(), start=1):
        line = source_line.strip()
        if not line or _HEADER.match(line):
            continue
        parsed = _extract_fields(line)
        if parsed is None:
            continue
        label, fields = parsed
        if not _LABEL_LETTER.search(label) or _HEADER.match(label):
            continue
        observations.append(RawObservation(
            label=label, value_text=fields.value_text, comparator_text=fields.comparator_text,
            unit_text=fields.unit_text, interval_text=fields.interval_text, flag_text=fields.flag_text,
            source_line=source_line, line_start=line_number, line_end=line_number,
        ))
    return observations
