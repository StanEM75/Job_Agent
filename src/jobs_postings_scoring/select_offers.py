"""Incrementally archive the five highest-scoring unseen job postings."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from src.jobs_postings_scoring.score import rank_postings


BEST_LIMIT = 5
BEST_FILE = "best_offers.json"
OTHER_FILE = "other_offers.json"
PENDING_FILE = ".selection_pending.json"


def _index(postings: list[dict]) -> dict[str, dict]:
    if not isinstance(postings, list):
        raise ValueError("Expected a list of job postings.")
    result = {}
    for posting in postings:
        if not isinstance(posting, dict):
            raise ValueError("Invalid job posting.")
        posting_id = posting.get("id")
        if not isinstance(posting_id, str) or not posting_id.strip() or posting_id in result:
            raise ValueError("Posting IDs must be nonempty and unique.")
        result[posting_id] = posting
    return result


def _known_ids(best: list[dict], other: list[dict]) -> set[str]:
    best_ids, other_ids = set(_index(best)), set(_index(other))
    if best_ids & other_ids:
        raise ValueError("The selection archives contain overlapping posting IDs.")
    return best_ids | other_ids


def select_new_offers(postings: list[dict], best: list[dict], other: list[dict]) -> tuple:
    """Rank unseen IDs only, preserving existing records and classifications."""
    batch = _index(postings)
    known = _known_ids(best, other)
    unseen = {key: value for key, value in batch.items() if key not in known}
    ranks = rank_postings(list(unseen.values()))["scores"]
    ranked = [{**unseen[score["id"]], **score} for score in ranks]
    new_best, new_other = ranked[:BEST_LIMIT], ranked[BEST_LIMIT:]
    updated_best, updated_other = best + new_best, other + new_other
    return updated_best, updated_other, {
        "new_best": len(new_best),
        "new_other": len(new_other),
        "skipped_existing": len(batch) - len(unseen),
        "best_total": len(updated_best),
        "other_total": len(updated_other),
    }


def _read_report(path: Path) -> list[dict]:
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or "postings" not in report:
        raise ValueError("Expected a job posting JSON report.")
    _index(report["postings"])
    return report["postings"]


def _write_json(path: Path, payload: dict) -> None:
    """Replace each individual file atomically, preserving the previous version on failure."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as temp:
            temp_path = Path(temp.name)
            json.dump(payload, temp, indent=2, ensure_ascii=False, allow_nan=False)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _publish_pending(directory: Path) -> None:
    """Recover an interrupted two-file update before accepting another batch."""
    pending = directory / PENDING_FILE
    if not pending.exists():
        return
    payload = json.loads(pending.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"best", "other"}:
        raise ValueError("Invalid pending selection.")
    _known_ids(payload["best"], payload["other"])
    _write_json(directory / BEST_FILE, {"postings": payload["best"]})
    _write_json(directory / OTHER_FILE, {"postings": payload["other"]})
    pending.unlink()


def archive_offers(postings: list[dict], directory: Path) -> dict:
    """Append a batch to two local JSON archives. Use a single writer."""
    _index(postings)
    directory.mkdir(parents=True, exist_ok=True)
    best_path, other_path = directory / BEST_FILE, directory / OTHER_FILE
    _publish_pending(directory)
    # Once initialized, both archives must exist; a missing file is not an
    # empty history and could allow previously selected IDs to be duplicated.
    if best_path.exists() != other_path.exists():
        raise ValueError("Both selection archives must be present.")
    initialized = best_path.exists()
    best = _read_report(best_path) if initialized else []
    other = _read_report(other_path) if initialized else []
    best, other, summary = select_new_offers(postings, best, other)
    if not initialized or summary["new_best"] or summary["new_other"]:
        _write_json(directory / PENDING_FILE, {"best": best, "other": other})
        _publish_pending(directory)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Local collector JSON report")
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/scoring"),
                        help="Directory holding the incremental archives")
    args = parser.parse_args(argv)
    try:
        reserved = {(args.output_dir / name).resolve() for name in (BEST_FILE, OTHER_FILE, PENDING_FILE)}
        if args.input.resolve() in reserved or len(reserved) != 3:
            raise ValueError("Selection input and archive paths must be distinct.")
        summary = archive_offers(_read_report(args.input), args.output_dir)
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError):
        print("Invalid or unavailable posting report or selection archives.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
