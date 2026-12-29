"""Score normalized job postings against a weighted technology vocabulary."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from src.jobs_postings_collection.enrichment import TECHNOLOGIES, extract_metadata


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


def score_technologies(posting: dict) -> dict:
    """Return a raw score and its breakdown; each canonical label counts once."""
    technologies = posting.get("technologies")
    if technologies is not None and (
        not isinstance(technologies, list)
        or not all(isinstance(value, str) for value in technologies)
    ):
        raise ValueError("Expected a list of technology names or null.")

    # Older collector reports may lack enrichment. Reuse the same extractor,
    # rather than maintaining a second set of text-matching rules.
    if not technologies:
        title = posting.get("title") or ""
        description = posting.get("description") or ""
        if not isinstance(title, str) or not isinstance(description, str):
            raise ValueError("Invalid posting text.")
        technologies = extract_metadata(title, description)["technologies"] or []

    normalized = {" ".join(value.casefold().split()) for value in technologies}
    matched = {
        label: points
        for label, points in TECHNOLOGY_WEIGHTS.items()
        if any(value == label.casefold()
               or re.fullmatch(TECHNOLOGIES[label], value) for value in normalized)
    }
    return {
        "technology_score": sum(matched.values()),
        "matched_technologies": matched,
    }


def rank_postings(postings: list[dict]) -> dict:
    """Rank the full batch by score, using the stable posting ID for ties."""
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
        scores.append({"id": posting_id, **score_technologies(posting)})
    scores.sort(key=lambda result: (-result["technology_score"], result["id"]))
    return {"max_technology_score": MAX_TECHNOLOGY_SCORE, "scores": scores}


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
