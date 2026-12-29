"""Test general skill scoring and combined ranking with fictional offers."""

import pytest

from src.jobs_postings_scoring.score import (
    MAX_SKILLS_SCORE,
    MAX_TOTAL_SCORE,
    SKILL_WEIGHTS,
    TECHNOLOGY_WEIGHTS,
    rank_postings,
    score_posting,
    score_skills,
)


def test_weighted_skills_count_once_and_ignore_unlisted_skills():
    result = score_skills({"skills": [
        "Data Modeling", "data modelling", "DATA QUALITY", "ELT", "ETL",
        "continuous integration and delivery", "CI/CD", "Machine Learning",
    ]})
    assert result == {
        "skills_score": 27,
        "matched_skills": {"CI/CD": 4, "Data Modeling": 7, "Data Quality": 8, "ELT": 8},
    }


def test_full_match_has_63_skill_points_and_136_total_points():
    assert MAX_SKILLS_SCORE == 63
    assert MAX_TOTAL_SCORE == 136
    result = score_posting({
        "technologies": list(TECHNOLOGY_WEIGHTS), "skills": list(SKILL_WEIGHTS),
    })
    assert result["skills_score"] == 63
    assert result["matched_skills"] == SKILL_WEIGHTS
    assert result["technology_score"] == 73
    assert result["total_score"] == 136


def test_missing_skills_reuses_collector_extractor():
    assert score_skills({"description": "FinOps, data quality, data modelling, and retrieval-augmented generation."}) == {
        "skills_score": 26,
        "matched_skills": {"Data Modeling": 7, "Data Quality": 8, "FinOps": 10, "RAG": 1},
    }
    assert score_skills({"skills": None}) == {"skills_score": 0, "matched_skills": {}}
    with pytest.raises(ValueError):
        score_skills({"skills": "FinOps"})


def test_combined_ranking_can_override_technology_only_order():
    result = rank_postings([
        {"id": "a", "technologies": ["dbt"], "skills": []},
        {"id": "b", "technologies": ["Docker"], "skills": ["FinOps", "Data Quality"]},
    ])
    assert result["max_technology_score"] == 73
    assert result["max_skills_score"] == 63
    assert result["max_total_score"] == 136
    assert [(row["id"], row["total_score"]) for row in result["scores"]] == [
        ("b", 19), ("a", 10),
    ]
