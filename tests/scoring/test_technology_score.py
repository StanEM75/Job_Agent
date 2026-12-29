"""Test technology scoring with fictional offers."""

import json

import pytest

from src.jobs_postings_scoring.score import (
    MAX_TECHNOLOGY_SCORE,
    TECHNOLOGY_WEIGHTS,
    main,
    rank_postings,
    score_technologies,
)


def test_weighted_matches_count_once_and_ignore_unlisted_technologies():
    result = score_technologies({
        "technologies": ["DBT", "dbt Core", "Snowflake", "GCP", "Google Cloud",
                         "GitHub Actions", "GitLab", "AWS", "PySpark"],
    })
    assert result == {
        "technology_score": 32,
        "matched_technologies": {
            "dbt": 10, "Snowflake": 10, "Google Cloud": 4,
            "GitHub Actions": 5, "GitLab": 2, "PySpark": 1,
        },
    }


def test_full_match_scores_73_and_zero_match_scores_zero():
    assert MAX_TECHNOLOGY_SCORE == 73
    assert score_technologies({"technologies": list(TECHNOLOGY_WEIGHTS)}) == {
        "technology_score": 73,
        "matched_technologies": TECHNOLOGY_WEIGHTS,
    }
    assert score_technologies({"technologies": ["AWS", "GitHub", "Sparkling"]}) == {
        "technology_score": 0, "matched_technologies": {},
    }
    assert score_technologies({"technologies": None})["technology_score"] == 0


def test_missing_enrichment_reuses_collector_extractor():
    assert score_technologies({
        "title": "Analytics Engineer", "description": "PowerBI, dbt, DBT Cloud, Apache Airflow.",
    }) == {
        "technology_score": 21,
        "matched_technologies": {"Airflow": 4, "dbt": 10, "Power BI": 7},
    }


def test_rank_scores_descending_and_breaks_ties_by_id():
    report = rank_postings([
        {"id": "z", "technologies": ["Docker"]},
        {"id": "b", "technologies": ["Snowflake"]},
        {"id": "a", "technologies": ["dbt"]},
        {"id": "c", "technologies": []},
    ])
    assert [row["id"] for row in report["scores"]] == ["a", "b", "z", "c"]
    assert report["max_technology_score"] == 73
    with pytest.raises(ValueError):
        rank_postings([{"id": "x"}, {"id": "x"}])
    with pytest.raises(ValueError):
        score_technologies({"technologies": "dbt"})


def test_cli_writes_separate_json_report(tmp_path, capsys):
    source = tmp_path / "postings.json"
    original = json.dumps({"postings": [{"id": "adzuna:1", "technologies": ["dbt", "Git"]}]})
    source.write_text(original)
    target = tmp_path / "scoring" / "scores.json"
    assert main(["--input", str(source), "--output", str(target)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["scores"][0]["technology_score"] == 17
    assert json.loads(target.read_text()) == payload
    assert main(["--input", str(source), "--output", str(source)]) == 2
    assert source.read_text() == original
