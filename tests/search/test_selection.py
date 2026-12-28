import pytest

from tools.search.criteria import Criteria
from tools.search.selection import apply_hard_filters, top_n, total_score

OK = {"skills": 30, "seniority": 15, "location_contract": 10, "sector_interest": 10, "compensation": 5}


def crit(**kw):
    return Criteria(**{**dict(roles=["DS"], seniority="senior", locations=["Paris"]), **kw})


def test_total_is_the_sum():
    assert total_score(OK) == 70


@pytest.mark.parametrize("bad", [{**OK, "skills": 41}, {**OK, "skills": -1}, {**OK, "skills": "30"},
                                 {**OK, "skills": True}, {k: v for k, v in OK.items() if k != "skills"}])
def test_total_rejects_invalid_scores(bad):
    with pytest.raises(ValueError):
        total_score(bad)


def test_hard_filters():
    scored = [{"offer_id": "a", "scores": OK},
              {"offer_id": "low", "scores": {**OK, "skills": 0}},
              {"offer_id": "deal", "scores": OK, "dealbreakers_hit": ["night shifts"]},
              {"offer_id": "emp", "scores": OK},
              {"offer_id": "bad", "scores": {**OK, "skills": 99}}]
    postings = {"emp": {"company": "Bad Corp SA"}}
    passed, eliminated = apply_hard_filters(scored, postings, crit(excluded_employers=["bad corp"]))
    assert [p["offer_id"] for p in passed] == ["a"] and passed[0]["total"] == 70
    reasons = {e["id"]: e["reason"] for e in eliminated}
    assert "below threshold" in reasons["low"] and "dealbreaker" in reasons["deal"]
    assert reasons["emp"] == "excluded employer" and "invalid" in reasons["bad"]


def test_top_n():
    kept, dropped = top_n([{"offer_id": str(i), "total": i} for i in range(5)], 2)
    assert [k["offer_id"] for k in kept] == ["4", "3"] and len(dropped) == 3
