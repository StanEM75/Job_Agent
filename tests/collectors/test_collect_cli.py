"""Run the standalone collection entry point with fictional criteria and HTTP responses."""

import json

import dotenv
import httpx
import pytest

from tests.collectors.helpers import EXTRA, TODAY, adzuna_result, criteria, router
from src.jobs_postings_collection import collect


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


def test_single_source_outputs_json_without_calling_other_collectors(saved_criteria, monkeypatch, capsys, tmp_path):
    actual = collect.collect_all
    calls = []

    def adz(request):
        calls.append(request.url.host)
        return httpx.Response(200, json={"results": [adzuna_result(1)]})

    def unexpected(_request):
        pytest.fail("France Travail must not be called for an Adzuna-only run")

    with router(adzuna=adz, ft_token=unexpected) as client:
        monkeypatch.setattr(collect, "collect_all", lambda c, **kw: actual(
            c, client=client, extra_kwargs=EXTRA, today=TODAY, **kw))
        output = tmp_path / "reports"
        assert collect.main(["--criteria", str(saved_criteria), "--output-dir", str(output)],
                            default_source="adzuna") == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["source"] == "adzuna" and payload["status"] == "ok"
    assert payload["postings"][0]["date_posted"] == "2026-12-05"
    assert len(calls) == 1
    assert {p.name for p in output.iterdir()} == {"adzuna.json"}
    assert json.loads((output / "adzuna.json").read_text()) == payload


def test_all_sources_export_individual_and_consolidated_reports(saved_criteria, monkeypatch, capsys, tmp_path):
    actual = collect.collect_all
    calls = []
    def adz(request):
        calls.append(request.url.host)
        return httpx.Response(200, json={"results": [
            adzuna_result(1), adzuna_result(2),
            adzuna_result(3, title="Old offer", created="2026-09-01T00:00:00Z"),
        ]})
    with router(adzuna=adz, ft_token=lambda r: httpx.Response(429)) as client:
        monkeypatch.setattr(collect, "collect_all", lambda c, **kw: actual(
            c, client=client, extra_kwargs=EXTRA, today=TODAY, **kw))
        output = tmp_path / "reports"
        assert collect.main(["--criteria", str(saved_criteria), "--output-dir", str(output)]) == 1
    combined = json.loads(capsys.readouterr().out)
    assert len(calls) == 1
    assert {p.name for p in output.iterdir()} == {"adzuna.json", "france_travail.json", "postings.json"}
    assert json.loads((output / "postings.json").read_text()) == combined
    assert len(combined["postings"]) == 1 and len(combined["dropped"]) == 2
    raw = json.loads((output / "adzuna.json").read_text())
    assert len(raw["postings"]) == 3 and raw["status"] == "ok"
    assert json.loads((output / "france_travail.json").read_text()) == {
        "source": "france_travail", "status": "rate_limited", "postings": []}


@pytest.mark.parametrize("source", ["rss", "career_pages", "jobspy"])
def test_selected_but_unconfigured_source_has_json_status(saved_criteria, capsys, source):
    assert collect.main(["--criteria", str(saved_criteria), "--source", source]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["source"] == source and payload["status"].startswith("skipped:")
    assert payload["postings"] == []


@pytest.mark.parametrize(("module", "source"), [
    ("adzuna", "adzuna"), ("france_travail", "france_travail"),
    ("rss", "rss"), ("career_pages", "career_pages"), ("jobspy_module", "jobspy"),
])
def test_collector_module_exposes_json_cli(saved_criteria, module, source, tmp_path):
    import os
    import subprocess
    import sys

    from tests import ROOT

    # Empty environment values override any local dotenv credentials.
    env = {**os.environ, **{name: "" for name in (
        "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "FRANCE_TRAVAIL_CLIENT_ID",
        "FRANCE_TRAVAIL_CLIENT_SECRET", "ADZUNA_APP_ID", "ADZUNA_APP_KEY")}}
    output = tmp_path / "module-reports"
    result = subprocess.run(
        [sys.executable, "-m", f"src.jobs_postings_collection.{module}", "--criteria", str(saved_criteria),
         "--output-dir", str(output)], cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 2  # credentials/URLs/opt-in intentionally absent
    report = json.loads(result.stdout)
    assert report["source"] == source and report["status"].startswith("skipped:")
    assert report["postings"] == []
    assert json.loads((output / f"{source}.json").read_text()) == report
