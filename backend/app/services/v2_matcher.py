"""Deterministic matching against reviewed codes and scoped aliases."""

import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class MatchCandidate:
    concept_id: int
    label: str | None = None
    code_system: str | None = None
    code: str | None = None
    owner_id: int | None = None
    lab: str | None = None
    specimen: str | None = None
    property: str | None = None
    method: str | None = None


@dataclass(frozen=True)
class Match:
    concept_id: int | None
    candidate_concept_ids: tuple[int, ...]
    reason: str
    code_matches: tuple[int, ...] = ()
    alias_matches: tuple[int, ...] = ()


def normalize_label(label: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", label).casefold().split())


def match_concept(
    label: str, candidates: Iterable[MatchCandidate], *, owner_id: int,
    code_system: str | None = None, code: str | None = None,
    context: Mapping[str, str | None] | None = None,
) -> Match:
    known = context or {}
    label_key = normalize_label(label)
    codes, aliases, incomplete_codes, incomplete_aliases = set(), set(), set(), set()
    for candidate in candidates:
        if candidate.owner_id not in (None, owner_id):
            continue
        matches_code = bool(code_system and code and (code_system, code) == (
            candidate.code_system, candidate.code,
        ))
        matches_alias = bool(label_key and candidate.label and normalize_label(candidate.label) == label_key)
        if not (matches_code or matches_alias):
            continue
        qualifiers = {key: getattr(candidate, key) for key in ("lab", "specimen", "property", "method")
                      if getattr(candidate, key) is not None}
        if any(known.get(key) not in (None, value) for key, value in qualifiers.items()):
            continue
        incomplete = any(known.get(key) is None for key in qualifiers)
        if matches_code:
            (incomplete_codes if incomplete else codes).add(candidate.concept_id)
        if matches_alias:
            (incomplete_aliases if incomplete else aliases).add(candidate.concept_id)

    all_ids = tuple(sorted(codes | aliases | incomplete_codes | incomplete_aliases))
    code_ids = tuple(sorted(codes | incomplete_codes))
    alias_ids = tuple(sorted(aliases | incomplete_aliases))

    def result(concept_id: int | None, reason: str) -> Match:
        return Match(concept_id, all_ids, reason, code_ids, alias_ids)

    if code_system or code:
        if len(codes) > 1:
            return result(None, "ambiguous_code")
        if incomplete_codes - codes:
            return result(None, "missing_context")
        if len(codes) == 1:
            selected = next(iter(codes))
            if aliases - codes:
                return result(None, "code_alias_conflict")
            return result(selected, "exact_code")
        return result(None, "unmatched_code")
    if len(aliases) > 1:
        return result(None, "ambiguous_alias")
    if incomplete_aliases - aliases:
        return result(None, "missing_context")
    if aliases:
        return result(next(iter(aliases)), "exact_alias")
    return result(None, "unmatched_label")
