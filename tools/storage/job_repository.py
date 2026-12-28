"""Incrementally persist normalized job postings, without model or CV data.

Run explicitly against a local collector JSON report:
    python -m tools.storage.job_repository --input outputs/collectors/postings.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
import warnings
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from tools.privacy.anonymizer import Anonymizer
from tools.privacy.pii_check import PIIDetected
from tools.storage.bigquery_client import BigQueryClient, BigQueryConfig, StorageError

TABLE_NAME = "job_postings"
TEXT_FIELDS = ("title", "company", "location", "description", "salary", "contract",
               "seniority", "remote_policy")
ARRAY_FIELDS = ("technologies", "programming_languages", "skills")
PUBLIC_FIELDS = {"id", "source", "url", "date_posted", "experience_years_min", *TEXT_FIELDS, *ARRAY_FIELDS}
SOURCES = {"adzuna", "france_travail", "rss", "career_page", "jobspy:linkedin", "jobspy:indeed", "jobspy:unknown"}

# Explicit schema rather than autodetection. BigQuery represents missing
# repeated values as empty arrays; the original local JSON preserves null.
PAYLOAD_SCHEMA = (
    ("source", "STRING", "REQUIRED"),
    ("source_posting_id", "STRING", "REQUIRED"),
    ("title", "STRING", "NULLABLE"),
    ("company", "STRING", "NULLABLE"),
    ("location", "STRING", "NULLABLE"),
    ("url", "STRING", "NULLABLE"),
    ("date_posted", "DATE", "NULLABLE"),
    ("description", "STRING", "NULLABLE"),
    ("salary", "STRING", "NULLABLE"),
    ("contract", "STRING", "NULLABLE"),
    ("technologies", "STRING", "REPEATED"),
    ("programming_languages", "STRING", "REPEATED"),
    ("skills", "STRING", "REPEATED"),
    ("seniority", "STRING", "NULLABLE"),
    ("experience_years_min", "INTEGER", "NULLABLE"),
    ("remote_policy", "STRING", "NULLABLE"),
)
ROW_SCHEMA = (("job_id", "STRING", "REQUIRED"), ("content_hash", "STRING", "REQUIRED"), *PAYLOAD_SCHEMA)
TIMESTAMPS = ("first_seen_at", "last_seen_at", "updated_at")


def _hash(value: dict) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _public_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return None
        # Avoid tracking parameters, tokens and fragments in persisted URLs.
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        return None


def prepare_rows(postings: list[dict], known_identity: tuple[str, ...] = ()) -> list[dict]:
    """Validate public posting fields, redact contacts and deduplicate by source ID."""
    unique: dict[str, dict] = {}
    if not isinstance(postings, list):
        raise StorageError("Expected a list of normalized job postings.")
    for item in postings:
        if not isinstance(item, dict) or set(item) - PUBLIC_FIELDS:
            raise StorageError("Unexpected fields in normalized job posting; refusing cloud upload.")
        source, native_id = item.get("source"), item.get("id")
        if not isinstance(source, str) or source not in SOURCES:
            raise StorageError("Unsupported posting source.")
        prefix = ("career" if source == "career_page" else source.split(":")[0]) + ":"
        if (not isinstance(native_id, str) or not native_id.startswith(prefix)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,240}", native_id[len(prefix):])):
            raise StorageError("Missing or invalid source posting ID.")
        if not isinstance(item.get("title"), str) or not item["title"].strip():
            raise StorageError("Posting title is missing.")
        payload = {"source": source, "source_posting_id": native_id}
        for key in (*TEXT_FIELDS, "url", "date_posted"):
            value = item.get(key)
            if value is not None and not isinstance(value, str):
                raise StorageError("Invalid posting text field.")
            payload[key] = value
        payload["url"] = _public_url(payload["url"])
        if payload["date_posted"]:
            try:
                payload["date_posted"] = date.fromisoformat(payload["date_posted"]).isoformat()
            except ValueError:
                raise StorageError("Invalid posting publication date.") from None
        else:
            payload["date_posted"] = None
        for key in ARRAY_FIELDS:
            value = item.get(key)
            if value is not None and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
                raise StorageError("Invalid posting list field.")
            payload[key] = sorted(set(value or []), key=lambda v: (v.casefold(), v))
        years = item.get("experience_years_min")
        if years is not None and (type(years) is not int or years < 0):
            raise StorageError("Invalid years of experience.")
        payload["experience_years_min"] = years

        # No raw response, CV, criteria, evaluations or identity mapping is
        # persisted. Reject any surviving identifier rather than uploading it.
        scrub = Anonymizer(known_identity)
        try:
            sanitized = scrub.anonymize_json(payload)
        except PIIDetected:
            raise StorageError("Posting failed the local privacy check.") from None
        if sanitized["source_posting_id"] != native_id or sanitized["source"] != source:
            raise StorageError("Posting ID or source failed the local privacy check.")
        if sanitized["url"] != payload["url"]:
            sanitized["url"] = None
        # Redacting a URL is not sufficient if it is itself a profile link.
        # The anonymizer has already identified and removed such links.
        job_id = _hash({"source": source, "id": native_id})
        row = {"job_id": job_id, "content_hash": _hash(sanitized), **sanitized}
        if job_id in unique and unique[job_id] != row:
            raise StorageError("Conflicting versions of the same posting in one batch.")
        unique[job_id] = row
    return [unique[key] for key in sorted(unique)]


@dataclass
class LoadResult:
    new: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {key: {"count": len(ids), "job_ids": ids}
                for key, ids in (("new", self.new), ("changed", self.changed), ("unchanged", self.unchanged))}


def merge_sql(target: str, stage: str) -> str:
    names = [name for name, *_ in ROW_SCHEMA]
    updates = ", ".join(f"{name} = S.{name}" for name in names if name != "job_id")
    columns = ", ".join([*names, *TIMESTAMPS])
    values = ", ".join([*(f"S.{name}" for name in names), *("CURRENT_TIMESTAMP()" for _ in TIMESTAMPS)])
    return f"""
BEGIN TRANSACTION;
CREATE TEMP TABLE job_delta AS
SELECT S.job_id, CASE
    WHEN T.job_id IS NULL THEN 'new'
    WHEN T.content_hash != S.content_hash THEN 'changed'
    ELSE 'unchanged'
END AS change_type
FROM `{stage}` S LEFT JOIN `{target}` T USING (job_id);

MERGE `{target}` T USING `{stage}` S ON T.job_id = S.job_id
WHEN MATCHED AND T.content_hash != S.content_hash THEN
    UPDATE SET {updates}, updated_at = CURRENT_TIMESTAMP(), last_seen_at = CURRENT_TIMESTAMP()
WHEN MATCHED THEN
    UPDATE SET last_seen_at = CURRENT_TIMESTAMP()
WHEN NOT MATCHED THEN
    INSERT ({columns}) VALUES ({values});
COMMIT TRANSACTION;
SELECT job_id, change_type FROM job_delta ORDER BY job_id;
"""


class JobRepository:
    """Single-writer incremental store; no evaluator or application side effects."""

    def __init__(self, storage: BigQueryClient):
        self.storage = storage

    def upsert(self, postings: list[dict], known_identity: tuple[str, ...] = ()) -> LoadResult:
        rows = prepare_rows(postings, known_identity)
        if not rows:
            return LoadResult()
        self.storage.check_dataset()
        schema = [self.storage.sdk.SchemaField(name, kind, mode=mode) for name, kind, mode in ROW_SCHEMA]
        target_schema = schema + [self.storage.sdk.SchemaField(name, "TIMESTAMP", mode="REQUIRED") for name in TIMESTAMPS]
        target = self.storage.create_table(TABLE_NAME, target_schema, exists_ok=True)
        stage = self.storage.create_table(f"_job_stage_{uuid.uuid4().hex}", schema,
                                          expires=datetime.now(timezone.utc) + timedelta(days=1))
        try:
            self.storage.load_rows(stage, rows, schema)
            records = self.storage.query(merge_sql(target, stage))
        finally:
            try:
                self.storage.delete_table(stage)
            except StorageError:
                warnings.warn("Staging cleanup failed; the staging table expires automatically.", RuntimeWarning)
        result = LoadResult()
        groups = {"new": result.new, "changed": result.changed, "unchanged": result.unchanged}
        for record in records:
            groups[record["change_type"]].append(record["job_id"])
        return result


def main(argv: list[str] | None = None) -> int:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Local normalized collector JSON report")
    parser.add_argument("--dry-run", action="store_true", help="Validate and count postings without cloud access")
    args = parser.parse_args(argv)
    try:
        load_dotenv(Path(__file__).resolve().parents[2] / ".env")
        known = tuple(s.strip() for s in os.getenv("JOB_SWARM_KNOWN_IDENTITY", "").split(";") if s.strip())
        report = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(report, dict) or "postings" not in report:
            raise StorageError("Expected a collector JSON report.")
        postings = report["postings"]
        if args.dry_run:
            print(json.dumps({"postings": len(prepare_rows(postings, known)), "dry_run": True}))
            return 0
        result = JobRepository(BigQueryClient(BigQueryConfig.from_env())).upsert(postings, known)
        print(json.dumps(result.to_dict(), indent=2))
    except StorageError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError):
        print("Invalid or unavailable normalized collector report.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
