"""Focused storage tests; no real credentials or cloud requests."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.jobs_postings_collection.base import Posting
from tools.storage.bigquery_client import BigQueryClient, BigQueryConfig, StorageError
from tools.storage.job_repository import JobRepository, main, prepare_rows


def posting(**kw):
    fields = dict(id="adzuna:123", source="adzuna", title="Senior Data Engineer",
                  company="Example Corp", location="Paris", url="https://example.org/job/123?token=fictional",
                  date_posted=None, description="Python and SQL. Contact recruiter@privacy.invalid")
    return Posting(**{**fields, **kw}).to_dict()


def test_stable_key_and_hash_without_contact_or_query_values():
    [row] = prepare_rows([posting(), posting()])
    assert row["url"] == "https://example.org/job/123"
    assert row["description"].endswith("[EMAIL]")
    assert row["programming_languages"] == ["Python", "SQL"]
    assert row["technologies"] == []
    assert "privacy.invalid" not in json.dumps(row) and "fictional" not in json.dumps(row)
    [changed] = prepare_rows([posting(description="Python, SQL and Snowflake")])
    assert changed["job_id"] == row["job_id"]
    assert changed["content_hash"] != row["content_hash"]


@pytest.mark.parametrize("record", [
    {"cv": "not permitted", **posting()},
    {**posting(), "id": "adzuna:"},
    {**posting(), "source": "unknown"},
])
def test_bad_input_rejected_before_cloud_calls(record):
    with pytest.raises(StorageError):
        prepare_rows([record])


def test_conflicting_versions_rejected():
    with pytest.raises(StorageError, match="Conflicting"):
        prepare_rows([posting(), posting(description="Different content")])


def test_dry_run_needs_no_client(monkeypatch, tmp_path, capsys):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *_a: None)
    monkeypatch.setenv("JOB_SWARM_KNOWN_IDENTITY", "")
    path = tmp_path / "postings.json"
    path.write_text(json.dumps({"postings": [posting(), posting()]}))
    assert main(["--input", str(path), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == {"postings": 1, "dry_run": True}


def test_empty_batch_no_storage_calls():
    storage = Mock()
    assert JobRepository(storage).upsert([]).new == []
    storage.check_dataset.assert_not_called()


def make_repository():
    pytest.importorskip("google.cloud.bigquery")
    client = Mock()
    client.get_dataset.return_value = SimpleNamespace(location="EU")
    adapter = BigQueryClient(BigQueryConfig("example-project", "job_agent", "EU"), client=client)
    return JobRepository(adapter), client


def test_staging_merge_and_cleanup():
    repo, client = make_repository()
    [row] = prepare_rows([posting()])
    client.query.return_value.result.return_value = [{"job_id": row["job_id"], "change_type": "new"}]
    result = repo.upsert([posting(), posting()])
    assert result.new == [row["job_id"]]
    client.get_dataset.assert_called_once_with("example-project.job_agent")
    target, stage = [c.args[0] for c in client.create_table.call_args_list]
    assert target.table_id == "job_postings" and stage.table_id.startswith("_job_stage_")
    assert stage.expires is not None
    load_args = client.load_table_from_json.call_args
    assert load_args.args[0] == [row]
    assert load_args.kwargs["location"] == "EU"
    assert load_args.kwargs["job_config"].max_bad_records == 0
    sql = client.query.call_args.args[0]
    assert "BEGIN TRANSACTION" in sql and "MERGE" in sql and "content_hash !=" in sql
    assert "WHEN MATCHED THEN" in sql and "first_seen_at" in sql
    assert "COMMIT TRANSACTION" in sql
    assert client.query.call_args.kwargs["location"] == "EU"
    client.delete_table.assert_called_once_with(str(stage.reference), not_found_ok=True)


def test_staging_failure_never_merges_or_leaks_error():
    repo, client = make_repository()
    client.load_table_from_json.return_value.result.side_effect = RuntimeError("sensitive request data")
    with pytest.raises(StorageError, match="staging load failed") as err:
        repo.upsert([posting()])
    assert "sensitive request data" not in str(err.value)
    client.query.assert_not_called()
    client.delete_table.assert_called_once()


def test_config_validation_and_wrong_location():
    with pytest.raises(StorageError):
        BigQueryConfig("invalid;sql", "job_agent", "EU")
    repo, client = make_repository()
    client.get_dataset.return_value.location = "US"
    with pytest.raises(StorageError, match="location"):
        repo.upsert([posting()])
    client.create_table.assert_not_called()
