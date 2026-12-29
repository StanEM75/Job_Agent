"""Score normalized job postings against weighted technology and general skill vocabularies."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from src.jobs_postings_collection.enrichment import SKILLS, TECHNOLOGIES, extract_metadata


TECHNOLOGY_WEIGHTS = {
    "Airflow": 4,
    "Apache Spark": 1,
    "Azure": 2,
    "BigQuery": 3,
    "Databricks": 3,
    "Dataiku": 5,
    "dbt": 10,
    "Docker": 1,
    "Git": 7,
    "GitHub Actions": 5,
    "GitLab": 2,
    "Google Cloud": 4,
    "Microsoft Fabric": 2,
    "OpenAI Agents SDK": 1,
    "pandas": 5,
    "Power BI": 7,
    "PySpark": 1,
    "Snowflake": 10,
}
MAX_TECHNOLOGY_SCORE = sum(TECHNOLOGY_WEIGHTS.values())


SKILL_WEIGHTS = {
    "Agentic AI": 2,
    "CI/CD": 4,
    "Data Engineering": 5,
    "Data Governance": 2,
    "Data Modeling": 7,
    "Data Orchestration": 2,
    "Data Quality": 8,
    "Data Visualization": 7,
    "Data Warehousing": 3,
    "ELT": 8,
    "FinOps": 10,
    "Generative AI": 1,
    "LLMs": 2,
    "RAG": 1,
    "Vector Search": 1,
}
MAX_SKILLS_SCORE = sum(SKILL_WEIGHTS.values())
MAX_TOTAL_SCORE = MAX_TECHNOLOGY_SCORE + MAX_SKILLS_SCORE


def _match_weights(
    posting: dict, field: str, weights: dict[str, int], vocabulary: dict[str, str]
) -> dict[str, int]:
    values = posting.get(field)
    if values is not None and (
        not isinstance(values, list)
        or not all(isinstance(value, str) for value in values)
    ):
        raise ValueError(f"Expected a list of {field} names or null.")

    # Older collector reports may lack enrichment. Reuse the same extractor,
    # rather than maintaining a second set of text-matching rules.
    if not values:
        title = posting.get("title") or ""
        description = posting.get("description") or ""
        if not isinstance(title, str) or not isinstance(description, str):
            raise ValueError("Invalid posting text.")
        values = extract_metadata(title, description)[field] or []

    normalized = {" ".join(value.casefold().split()) for value in values}
    return {
        label: points
        for label, points in weights.items()
        if any(value == label.casefold()
               or re.fullmatch(vocabulary[label], value) for value in normalized)
    }


def score_technologies(posting: dict) -> dict:
    """Return a raw score and its breakdown; each canonical label counts once."""
    matched = _match_weights(posting, "technologies", TECHNOLOGY_WEIGHTS, TECHNOLOGIES)
    return {
        "technology_score": sum(matched.values()),
        "matched_technologies": matched,
    }


def score_skills(posting: dict) -> dict:
    """Return a raw general skills score and its breakdown."""
    matched = _match_weights(posting, "skills", SKILL_WEIGHTS, SKILLS)
    return {"skills_score": sum(matched.values()), "matched_skills": matched}


def score_posting(posting: dict) -> dict:
    """Combine the two independent raw point totals without normalization."""
    technologies = score_technologies(posting)
    skills = score_skills(posting)
    return {
        **technologies,
        **skills,
        "total_score": technologies["technology_score"] + skills["skills_score"],
    }


def rank_postings(postings: list[dict]) -> dict:
    """Rank the full batch by combined score, using the stable posting ID for ties."""
    if not isinstance(postings, list):
        raise ValueError("Expected a list of normalized job postings.")
    scores = []
    seen = set()
    for posting in postings:
        if not isinstance(posting, dict):
            raise ValueError("Invalid normalized job posting.")
        posting_id = posting.get("id")
        if not isinstance(posting_id, str) or not posting_id.strip() or posting_id in seen:
            raise ValueError("Posting IDs must be nonempty and unique.")
        seen.add(posting_id)
        scores.append({"id": posting_id, **score_posting(posting)})
    scores.sort(key=lambda result: (-result["total_score"], result["id"]))
    return {
        "max_technology_score": MAX_TECHNOLOGY_SCORE,
        "max_skills_score": MAX_SKILLS_SCORE,
        "max_total_score": MAX_TOTAL_SCORE,
        "scores": scores,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Local collector JSON report")
    parser.add_argument("--output", type=Path, help="Optional separate JSON scoring report")
    args = parser.parse_args(argv)
    try:
        report = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or "postings" not in report:
            raise ValueError("Expected a collector JSON report.")
        result = rank_postings(report["postings"])
        payload = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if args.output is not None:
            if args.input.resolve() == args.output.resolve():
                raise ValueError("The scoring report must not overwrite the collector report.")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding="utf-8")
        sys.stdout.write(payload)
    except (OSError, ValueError):
        print("Invalid or unavailable collector report, or unable to write scoring report.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
