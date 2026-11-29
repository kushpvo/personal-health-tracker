from app.services.v2_matcher import MatchCandidate, match_concept


def test_context_can_disambiguate_without_stripping_parenthetical_qualifiers():
    candidates = [MatchCandidate(1, "Example (free)", specimen="serum"),
                  MatchCandidate(2, "Example (free)", specimen="urine"),
                  MatchCandidate(3, "Example (total)")]
    assert match_concept("example", candidates, owner_id=1).reason == "unmatched_label"
    undecided = match_concept("EXAMPLE  (free)", candidates, owner_id=1)
    assert undecided.concept_id is None and undecided.candidate_concept_ids == (1, 2)
    assert match_concept("Example (free)", candidates, owner_id=1,
                         context={"specimen": "serum"}).concept_id == 1


def test_exact_code_alias_conflict_and_other_owner_alias_do_not_select_a_concept():
    candidates = [MatchCandidate(1, code_system="example", code="11"),
                  MatchCandidate(2, "Test", owner_id=2)]
    assert match_concept("Test", candidates, owner_id=1).concept_id is None
    assert match_concept("Test", candidates, owner_id=1, code_system="example", code="11").concept_id == 1
    conflict = match_concept("Test", candidates, owner_id=2, code_system="example", code="11")
    assert conflict.concept_id is None and conflict.reason == "code_alias_conflict"


def test_no_first_match_wins_when_multiple_aliases_qualify():
    candidates = [MatchCandidate(2, "test"), MatchCandidate(1, "test")]
    result = match_concept("test", candidates, owner_id=1)
    assert result.concept_id is None and result.candidate_concept_ids == (1, 2)
