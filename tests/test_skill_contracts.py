"""Check the documented skill JSON examples against the Live backend contracts."""

import json
import re
from pathlib import Path

import pytest

from app.openai_backend import OpenAIBackend, _validate_application, _validate_review
from create_specialists import SPECIALIST_SKILLS, build_specialists
from tools.legacy_anthropic.upload_skills import SKILL_TO_SPECIALIST

ROOT = Path(__file__).resolve().parents[1]


def example(name):
    instructions = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(r"```json\n(.*?)\n```", instructions, re.S)
    assert match
    return json.loads(match.group(1))


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fictional-test-key")
    return OpenAIBackend()


def test_skill_registry_identical_for_both_providers():
    assert SKILL_TO_SPECIALIST == {skill: key for key, skill in SPECIALIST_SKILLS.items()}
    for key, skill in SPECIALIST_SKILLS.items():
        assert (ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8") in build_specialists()[key].instructions


def test_scoring_example_validates_against_live_contract(backend, monkeypatch):
    row = example("scoring-grid")
    assert len(row["justification"].splitlines()) == 2
    monkeypatch.setattr(backend, "_phase", lambda *_: {"scores": [row]})
    assert backend.evaluate("[NAME]", {}, [{"id": row["offer_id"]}]) == [row]


def test_company_brief_example_validates_against_live_contract(backend, monkeypatch):
    row = example("company-brief")
    monkeypatch.setattr(backend, "_phase", lambda *_: {"briefs": [row]})
    assert backend.investigate([{"id": row["offer_id"]}]) == [row]


def test_writer_example_validates_against_live_contract():
    app = example("cv-tailoring")
    _validate_application(app, app["offer_id"], "write")


def test_critic_example_validates_against_live_contract():
    row = example("critic-checklist")
    _validate_review(row, row["offer_id"], row["version"], row["iteration"])
