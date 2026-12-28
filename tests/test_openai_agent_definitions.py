"""Offline checks for the OpenAI agent builders. No model calls."""

import sys
from pathlib import Path

import pytest
from agents import WebSearchTool

import create_coordinator
import create_specialists

KEYS = {"scout", "evaluator", "sorter", "investigator", "writer", "critic"}


def test_specialists_build_without_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    for variable, _ in create_specialists.OPENAI_MODEL_TIERS.values():
        monkeypatch.delenv(variable, raising=False)
    agents = create_specialists.build_specialists()
    assert set(agents) == KEYS
    for agent in agents.values():
        assert create_specialists.COMMON_RULES in agent.instructions
        assert agent.model.startswith("gpt-")
        assert agent.model_settings.store is False
        assert not agent.handoffs


def test_only_investigator_can_access_web():
    agents = create_specialists.build_specialists()
    for key, agent in agents.items():
        if key == "investigator":
            assert len(agent.tools) == 1
            assert isinstance(agent.tools[0], WebSearchTool)
        else:
            assert agent.tools == []
    assert "Do not fetch pages" in agents["scout"].instructions


def test_skills_are_loaded_from_repository(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    agents = create_specialists.build_specialists()
    expected = {
        "evaluator": "scoring-grid",
        "investigator": "company-brief",
        "writer": "cv-tailoring",
        "critic": "critic-checklist",
    }
    assert create_specialists.SPECIALIST_SKILLS == expected
    for key, skill in expected.items():
        path = Path(create_specialists.__file__).resolve().parent / "skills" / skill / "SKILL.md"
        assert path.read_text(encoding="utf-8") in agents[key].instructions


def test_models_are_configurable(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL_FAST", "fast-test")
    monkeypatch.setenv("OPENAI_MODEL_BALANCED", "balanced-test")
    monkeypatch.setenv("OPENAI_MODEL_STRONG", "strong-test")
    agents = create_specialists.build_specialists()
    assert agents["scout"].model == agents["sorter"].model == "fast-test"
    for key in ("evaluator", "investigator", "writer"):
        assert agents[key].model == "balanced-test"
    assert agents["critic"].model == "strong-test"
    assert create_coordinator.build_coordinator().model == "strong-test"


def test_coordinator_has_six_specialists_as_tools():
    coordinator = create_coordinator.build_coordinator()
    assert {tool.name for tool in coordinator.tools} == KEYS
    assert len(coordinator.tools) == len(KEYS)
    assert not coordinator.handoffs
    assert coordinator.model_settings.store is False
    assert "never send" in coordinator.instructions.lower()


@pytest.mark.parametrize(
    ("phase", "keys"),
    [
        ("collect", {"scout"}),
        ("evaluate", {"evaluator"}),
        ("sort", {"sorter"}),
        ("investigate", {"investigator"}),
        ("write", {"writer"}),
        ("critique", {"critic", "writer"}),
    ],
)
def test_coordinator_phase_has_only_allowed_tools(phase, keys):
    coordinator = create_coordinator.build_coordinator(phase=phase)
    assert {tool.name for tool in coordinator.tools} == keys


def test_unknown_phase_fails_closed():
    with pytest.raises(ValueError, match="Unknown coordinator phase"):
        create_coordinator.build_coordinator(phase="send")


@pytest.mark.parametrize("module", [create_specialists, create_coordinator])
def test_default_cli_does_not_create_cloud_resources(module, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", [module.__file__])
    module.main()
    assert "No API calls or ID files created" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("module", "legacy_function"),
    [
        (create_specialists, "create_anthropic_specialists"),
        (create_coordinator, "create_anthropic_coordinator"),
    ],
)
def test_anthropic_cli_is_preserved(module, legacy_function, monkeypatch):
    calls = []
    monkeypatch.setattr(module, legacy_function, lambda: calls.append(True))
    monkeypatch.setattr(sys, "argv", [module.__file__, "--provider", "anthropic"])
    module.main()
    assert calls == [True]
