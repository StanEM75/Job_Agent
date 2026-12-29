"""Focused common-schema checks for the five collector adapters."""

import json

import pytest

from src.jobs_postings_collection.adzuna import parse_result
from src.jobs_postings_collection.career_pages import parse_page
from src.jobs_postings_collection.enrichment import extract_metadata
from src.jobs_postings_collection.france_travail import parse_offer
from src.jobs_postings_collection.jobspy_module import parse_row
from src.jobs_postings_collection.rss import parse_feed

TITLE = "Senior Analytics Engineer (Hybrid)"
DESCRIPTION = "Minimum 5 years of experience. Python, SQL, Snowflake, dbt and Azure. Data modeling, ETL, CI/CD."

EXPECTED = {
    "technologies": ["Azure", "dbt", "Snowflake"],
    "programming_languages": ["Python", "SQL"],
    "skills": ["CI/CD", "Data Modeling", "ETL"],
    "seniority": "Senior",
    "experience_years_min": 5,
    "remote_policy": "Hybrid",
}


def test_every_collector_uses_the_same_enriched_json_schema():
    career = {"@type": "JobPosting", "title": TITLE, "description": DESCRIPTION}
    page = f'<script type="application/ld+json">{json.dumps(career)}</script>'
    feed = f'<rss version="2.0"><channel><title>Example</title><item><title>{TITLE}</title><description>{DESCRIPTION}</description><guid>1</guid></item></channel></rss>'
    postings = [
        parse_result({"id": "1", "title": TITLE, "description": DESCRIPTION}),
        parse_offer({"id": "1", "intitule": TITLE, "description": DESCRIPTION}),
        parse_page(page, "https://example.org/job")[0],
        parse_feed(feed.encode())[0],
        parse_row({"id": "1", "site": "indeed", "title": TITLE, "description": DESCRIPTION}),
    ]
    outputs = [json.loads(json.dumps(posting.to_dict())) for posting in postings]
    assert len({frozenset(output) for output in outputs}) == 1
    assert all({key: output[key] for key in EXPECTED} == EXPECTED for output in outputs)


def test_empty_or_incidental_text_does_not_invent_metadata():
    data = extract_metadata("Remote Sensing Analyst", "JavaScript is not JavaScriptX. Hybrid cloud; Sparkling water. SQLServer.")
    assert data == {**dict.fromkeys(EXPECTED), "programming_languages": ["JavaScript"]}
    assert extract_metadata("Data Analyst", "") == dict.fromkeys(EXPECTED)


def test_aliases_are_case_insensitive_and_deduplicated():
    data = extract_metadata("Junior Engineer", "MS Fabric, Microsoft Fabric, K8S, Kubernetes, PySpark, Spark, POWERBI, Python, C++, C#.")
    assert data["technologies"] == ["Apache Spark", "Kubernetes", "Microsoft Fabric", "Power BI", "PySpark"]
    assert data["programming_languages"] == ["C#", "C++", "Python"]
    assert data["seniority"] == "Junior"


@pytest.mark.parametrize(("description", "years"), [
    ("5+ years of professional experience", 5),
    ("3 to 5 years of experience", 3),
    ("Minimum 5 ans d'experience", 5),
    ("Up to 5 years of experience", None),
    ("5 years of experience and 2 years of experience", None),
    ("Python 3.13", None),
])
def test_experience_only_uses_explicit_unambiguous_years(description, years):
    assert extract_metadata("Engineer", description)["experience_years_min"] == years


@pytest.mark.parametrize(("title", "description", "policy"), [
    ("Engineer", "This is a fully remote role.", "Remote"),
    ("Engineer - Remote", "", "Remote"),
    ("Engineer", "No remote work. Work on-site.", "On-site"),
    ("Engineer", "Fully remote or hybrid work.", None),
    ("Engineer", "Travail hybride.", "Hybrid"),
    ("Engineer", "Remote sensing with hybrid cloud.", None),
])
def test_remote_policy_avoids_incidental_and_conflicting_mentions(title, description, policy):
    assert extract_metadata(title, description)["remote_policy"] == policy
