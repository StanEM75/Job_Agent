"""
Collection orchestrator: runs every enabled collector, isolates failures per
source, then deduplicates and filters by age. The output can be used directly
or passed to the evaluation pipeline. Nothing here calls an LLM.

Each source reports a status so the user can see what was
actually searched: "ok", "skipped: ...", "rate_limited" or "error: ...".
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import httpx

from tools.collectors.adzuna import collect_adzuna
from tools.collectors.base import CollectorError, Posting, RateLimited, deduplicate, filter_by_age
from tools.collectors.career_pages import collect_career_pages
from tools.collectors.france_travail import collect_france_travail
from tools.collectors.jobspy_module import collect_jobspy
from tools.collectors.rss import collect_rss
from tools.search.criteria import Criteria


@dataclass
class CollectionResult:
    postings: list[Posting]
    dropped: list[dict] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "postings": [p.to_dict() for p in self.postings],
            "dropped": self.dropped,
            "sources": self.sources,
        }


def collect_all(
    criteria: Criteria,
    *,
    rss_urls: list[str] | None = None,
    career_urls: list[str] | None = None,
    client: httpx.Client | None = None,
    today: date | None = None,
    extra_kwargs: dict | None = None,
) -> CollectionResult:
    """`extra_kwargs` maps a source name to extra keyword args (credentials, sleep, scraper)."""
    criteria.validate()
    extra = extra_kwargs or {}
    steps = [
        ("france_travail", lambda: collect_france_travail(criteria, client=client, **extra.get("france_travail", {}))),
        ("adzuna", lambda: collect_adzuna(criteria, client=client, **extra.get("adzuna", {}))),
    ]
    if rss_urls:
        steps.append(("rss", lambda: collect_rss(rss_urls, client=client)))
    if career_urls:
        steps.append(("career_pages", lambda: collect_career_pages(career_urls, client=client)))
    if criteria.jobspy_enabled:
        steps.append(("jobspy", lambda: collect_jobspy(criteria, **extra.get("jobspy", {}))))

    all_postings: list[Posting] = []
    sources: dict[str, str] = {}
    for name, run in steps:
        try:
            found = run()
        except RateLimited:
            sources[name] = "rate_limited"
        except CollectorError as exc:
            msg = str(exc)
            sources[name] = f"skipped: {msg}" if "credentials missing" in msg else f"error: {msg}"
        except (ValueError, TypeError, AttributeError, KeyError):
            sources[name] = "error: Invalid source response."
        else:
            sources[name] = "ok"
            all_postings.extend(found)

    kept, dup_dropped = deduplicate(all_postings)
    kept, old_dropped = filter_by_age(kept, criteria.max_age_days, today)
    return CollectionResult(kept, dup_dropped + old_dropped, sources)


def main(argv: list[str] | None = None) -> int:
    """Collect offers using saved criteria; print a machine-readable JSON report."""
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Collect job postings without an LLM or CV.")
    parser.add_argument("--criteria", type=Path, default=root / "criteria.json",
                        help="Saved search criteria JSON file")
    parser.add_argument("--rss-url", action="append", default=[], help="Approved RSS/Atom URL (repeatable)")
    parser.add_argument("--career-url", action="append", default=[], help="Approved job page URL (repeatable)")
    args = parser.parse_args(argv)
    try:
        criteria = Criteria.load(args.criteria)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        print("Invalid or missing search criteria. Save valid criteria first.", file=sys.stderr)
        return 2

    # Load job API credentials locally; never require model credentials.
    load_dotenv(root / ".env")
    result = collect_all(criteria, rss_urls=args.rss_url, career_urls=args.career_url)
    print(json.dumps(result.to_dict(), ensure_ascii=True, indent=2))
    if not any(status == "ok" for status in result.sources.values()):
        return 2
    return 0 if all(status == "ok" for status in result.sources.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
