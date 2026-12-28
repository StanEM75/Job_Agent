"""Run the standalone collection entry point with fictional criteria and HTTP responses."""

import json

import dotenv
import httpx
import pytest

from tests.collectors.helpers import EXTRA, TODAY, adzuna_result, criteria, router
from tools.collectors import collect


@pytest.fixture
def saved_criteria(tmp_path, monkeypatch):
    # No real config, API keys, CV or .env is used.
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *_a, **_kw: None)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "FRANCE_TRAVAIL_CLIENT_ID",
                 "FRANCE_TRAVAIL_CLIENT_SECRET", "ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "fictional.json"
    criteria().save(path)
    return path


def test_cli_runs_without_model_keys(saved_criteria, monkeypatch, capsys):
    actual = collect.collect_all
    adz = lambda r: httpx.Response(200, json={"results": [adzuna_result(1)]})
    with router(adzuna=adz) as client:
        monkeypatch.setattr(collect, "collect_all", lambda c, **kw: actual(
            c, client=client, extra_kwargs=EXTRA, today=TODAY, **kw))
        assert collect.main(["--criteria", str(saved_criteria)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sources"] == {"france_travail": "ok", "adzuna": "ok"}
    assert [p["id"] for p in payload["postings"]] == ["adzuna:1"]


def test_cli_reports_partial_result(saved_criteria, monkeypatch, capsys):
    actual = collect.collect_all
    with router(ft_token=lambda r: httpx.Response(503)) as client:
        monkeypatch.setattr(collect, "collect_all", lambda c, **kw: actual(
            c, client=client, extra_kwargs=EXTRA, today=TODAY, **kw))
        assert collect.main(["--criteria", str(saved_criteria)]) == 1
    assert json.loads(capsys.readouterr().out)["sources"]["france_travail"].startswith("error:")


def test_cli_reports_no_successful_source(saved_criteria, capsys):
    assert collect.main(["--criteria", str(saved_criteria)]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert not payload["postings"]
    assert all(s.startswith("skipped:") for s in payload["sources"].values())


def test_cli_rejects_bad_criteria_before_collection(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(collect, "collect_all", lambda *_a, **_kw: pytest.fail("No network"))
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{}")
    assert collect.main(["--criteria", str(invalid)]) == 2
    captured = capsys.readouterr()
    assert not captured.out and "Invalid or missing search criteria" in captured.err


def test_cli_passes_only_explicit_optional_urls(saved_criteria, monkeypatch, capsys):
    seen = []
    def fake(c, **kw):
        seen.append((c, kw))
        return collect.CollectionResult([], sources={"rss": "ok"})
    monkeypatch.setattr(collect, "collect_all", fake)
    assert collect.main(["--criteria", str(saved_criteria),
                         "--rss-url", "https://example.org/feed",
                         "--rss-url", "https://example.org/other",
                         "--career-url", "https://example.org/job"]) == 0
    c, kw = seen[0]
    assert not c.jobspy_enabled
    assert kw == {"rss_urls": ["https://example.org/feed", "https://example.org/other"],
                  "career_urls": ["https://example.org/job"]}
    assert json.loads(capsys.readouterr().out)["postings"] == []
