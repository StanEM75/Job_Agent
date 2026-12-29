"""Test incremental ranking and archive recovery with fictional offers."""

import json

import pytest

from src.jobs_postings_scoring import select_offers as selection


def posting(i, tech=None, skills=None):
    return {"id": f"adzuna:{i}", "title": f"Example offer {i}",
            "description": "Example description.", "technologies": tech or [], "skills": skills or []}


def read(directory, name):
    return json.loads((directory / name).read_text())["postings"]


def test_top_five_accumulate_and_skip_existing_ids(tmp_path):
    batch = [
        posting(1, ["Docker"]), posting(2, ["dbt"]), posting(3, ["Snowflake"], ["FinOps"]),
        posting(4, ["Git"]), posting(5, ["Power BI"]), posting(6, [], ["Data Quality"]),
        posting(7),
    ]
    assert selection.archive_offers(batch, tmp_path) == {
        "new_best": 5, "new_other": 2, "skipped_existing": 0, "best_total": 5, "other_total": 2,
    }
    best = read(tmp_path, selection.BEST_FILE)
    other = read(tmp_path, selection.OTHER_FILE)
    assert [row["id"] for row in best] == ["adzuna:3", "adzuna:2", "adzuna:6", "adzuna:4", "adzuna:5"]
    assert [row["id"] for row in other] == ["adzuna:1", "adzuna:7"]
    assert best[0]["total_score"] == 20
    assert best[0]["description"] == "Example description."
    assert selection.archive_offers(batch, tmp_path)["skipped_existing"] == 7
    assert read(tmp_path, selection.BEST_FILE) == best
    assert read(tmp_path, selection.OTHER_FILE) == other

    # An already classified ID remains in its original archive even if it changes.
    next_batch = [posting(1, ["dbt", "Snowflake"]), posting(8, ["Docker"])]
    assert selection.archive_offers(next_batch, tmp_path) == {
        "new_best": 1, "new_other": 0, "skipped_existing": 1, "best_total": 6, "other_total": 2,
    }
    assert read(tmp_path, selection.BEST_FILE)[:5] == best
    assert read(tmp_path, selection.OTHER_FILE) == other


def test_cli_empty_batch_initializes_both_archives(tmp_path, capsys):
    source = tmp_path / "input.json"
    source.write_text(json.dumps({"postings": []}))
    directory = tmp_path / "archives"
    assert selection.main(["--input", str(source), "--output-dir", str(directory)]) == 0
    assert json.loads(capsys.readouterr().out)["best_total"] == 0
    assert read(directory, selection.BEST_FILE) == read(directory, selection.OTHER_FILE) == []


def test_recovery_keeps_original_classification_after_interrupted_publish(tmp_path, monkeypatch):
    batch = [posting(i, ["dbt"] if i < 6 else ["Docker"]) for i in range(1, 8)]
    real_write = selection._write_json

    def fail_other(path, payload):
        if path.name == selection.OTHER_FILE:
            raise OSError("Simulated interruption")
        real_write(path, payload)

    with monkeypatch.context() as patch:
        patch.setattr(selection, "_write_json", fail_other)
        with pytest.raises(OSError):
            selection.archive_offers(batch, tmp_path)
    assert (tmp_path / selection.PENDING_FILE).exists()
    assert selection.archive_offers(batch, tmp_path)["skipped_existing"] == 7
    assert not (tmp_path / selection.PENDING_FILE).exists()
    assert [row["id"] for row in read(tmp_path, selection.BEST_FILE)] == [
        f"adzuna:{i}" for i in range(1, 6)
    ]
    assert [row["id"] for row in read(tmp_path, selection.OTHER_FILE)] == ["adzuna:6", "adzuna:7"]


def test_reject_overlapping_or_incomplete_archives(tmp_path):
    (tmp_path / selection.BEST_FILE).write_text(json.dumps({"postings": [posting(1)]}))
    with pytest.raises(ValueError):
        selection.archive_offers([posting(2)], tmp_path)
    (tmp_path / selection.OTHER_FILE).write_text(json.dumps({"postings": [posting(1)]}))
    with pytest.raises(ValueError):
        selection.archive_offers([posting(2)], tmp_path)
    assert read(tmp_path, selection.BEST_FILE) == read(tmp_path, selection.OTHER_FILE) == [posting(1)]
