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
import tempfile
from contextlib import redirect_stdout
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import httpx

from src.jobs_postings_collection.adzuna import collect_adzuna
from src.jobs_postings_collection.base import CollectorError, Posting, RateLimited, deduplicate, filter_by_age
from src.jobs_postings_collection.career_pages import collect_career_pages
from src.jobs_postings_collection.france_travail import collect_france_travail
from src.jobs_postings_collection.jobspy_module import collect_jobspy
from src.jobs_postings_collection.rss import collect_rss
from tools.search.criteria import Criteria


SOURCE_NAMES = ("france_travail", "adzuna", "rss", "career_pages", "jobspy")


@dataclass
class SourceResult:
    """Normalized source output, before cross-source deduplication and age filtering."""

    source: str
    status: str
    postings: list[Posting] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "status": self.status,
            "postings": [p.to_dict() for p in self.postings],
        }


@dataclass
class CollectionResult:
    postings: list[Posting]
    dropped: list[dict] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    source_results: dict[str, SourceResult] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "postings": [p.to_dict() for p in self.postings],
            "dropped": self.dropped,
            "sources": self.sources,
        }


def collect_all(
    criteria: Criteria,
    *,
    source: str | None = None,
    rss_urls: list[str] | None = None,
    career_urls: list[str] | None = None,
    client: httpx.Client | None = None,
    today: date | None = None,
    extra_kwargs: dict | None = None,
) -> CollectionResult:
    """`extra_kwargs` maps a source name to extra keyword args (credentials, sleep, scraper)."""
    criteria.validate()
    if source is not None and source not in SOURCE_NAMES:
        raise ValueError("Unknown job source.")
    extra = extra_kwargs or {}
    steps = {
        "france_travail": lambda: collect_france_travail(criteria, client=client, **extra.get("france_travail", {})),
        "adzuna": lambda: collect_adzuna(criteria, client=client, **extra.get("adzuna", {})),
        "rss": lambda: collect_rss(rss_urls, client=client),
        "career_pages": lambda: collect_career_pages(career_urls, client=client),
        "jobspy": lambda: collect_jobspy(criteria, **extra.get("jobspy", {})),
    }
    unavailable = {
        "rss": "No RSS URLs configured." if not rss_urls else "",
        "career_pages": "No career page URLs configured." if not career_urls else "",
        "jobspy": "JobSpy has not been enabled in the saved criteria." if not criteria.jobspy_enabled else "",
    }

    chosen = [source] if source is not None else [name for name in SOURCE_NAMES if not unavailable.get(name)]
    all_postings: list[Posting] = []
    reports: dict[str, SourceResult] = {}
    for name in chosen:
        if reason := unavailable.get(name):
            reports[name] = SourceResult(name, f"skipped: {reason}")
            continue
        try:
            found = steps[name]()
        except RateLimited:
            reports[name] = SourceResult(name, "rate_limited")
        except CollectorError as exc:
            msg = str(exc)
            status = f"skipped: {msg}" if "credentials missing" in msg else f"error: {msg}"
            reports[name] = SourceResult(name, status)
        except (ValueError, TypeError, AttributeError, KeyError):
            reports[name] = SourceResult(name, "error: Invalid source response.")
        else:
            reports[name] = SourceResult(name, "ok", found)
            all_postings.extend(found)

    kept, dup_dropped = deduplicate(all_postings)
    kept, old_dropped = filter_by_age(kept, criteria.max_age_days, today)
    return CollectionResult(kept, dup_dropped + old_dropped,
                            {name: report.status for name, report in reports.items()}, reports)


def json_text(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=True, indent=2, allow_nan=False) + "\n"


def write_json_file(path: Path, payload: dict) -> None:
    """Replace a report only after the new JSON has been fully written."""
    text = json_text(payload)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".report-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None, *, default_source: str | None = None) -> int:
    """Collect offers using saved criteria; print a machine-readable JSON report."""
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="Collect job postings without an LLM or CV.")
    if default_source is None:
        parser.add_argument("--source", choices=SOURCE_NAMES, help="Collect only the selected source")
    parser.add_argument("--output-dir", type=Path,
                        help="Also write one JSON file per attempted source and the combined report")
    parser.add_argument("--criteria", type=Path, default=root / "criteria.json",
                        help="Saved search criteria JSON file")
    parser.add_argument("--rss-url", action="append", default=[], help="Approved RSS/Atom URL (repeatable)")
    parser.add_argument("--career-url", action="append", default=[], help="Approved job page URL (repeatable)")
    args = parser.parse_args(argv)
    source = default_source or args.source
    try:
        criteria = Criteria.load(args.criteria)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        print("Invalid or missing search criteria. Save valid criteria first.", file=sys.stderr)
        return 2

    # Load job API credentials locally; never require model credentials.
    load_dotenv(root / ".env")
    kwargs = {"rss_urls": args.rss_url, "career_urls": args.career_url}
    if source is not None:
        kwargs["source"] = source
    # Keep stdout valid JSON even if an optional collector prints progress.
    with redirect_stdout(sys.stderr):
        result = collect_all(criteria, **kwargs)
    payload = result.source_results[source].to_dict() if source is not None else result.to_dict()
    sys.stdout.write(json_text(payload))

    if args.output_dir is not None:
        try:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            for name, report in result.source_results.items():
                write_json_file(args.output_dir / f"{name}.json", report.to_dict())
            if source is None:
                write_json_file(args.output_dir / "postings.json", result.to_dict())
        except OSError:
            print("Unable to write the local JSON reports.", file=sys.stderr)
            return 2
    if not any(status == "ok" for status in result.sources.values()):
        return 2
    return 0 if all(status == "ok" for status in result.sources.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
