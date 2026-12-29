"""Guard tool package layout and repository-root resolution."""

from tools.legacy_anthropic import upload_skills
from tools.privacy import dev_privacy
from tests import ROOT


def test_tools_are_grouped_in_packages():
    root = ROOT / "tools"
    assert {p.name for p in root.glob("*.py")} == {"__init__.py"}
    for package in ("privacy", "search", "applications", "legacy_anthropic", "storage"):
        assert (root / package / "__init__.py").is_file()


def test_collectors_are_separate_from_agent_tools():
    assert (ROOT / "src" / "__init__.py").is_file()
    assert (ROOT / "src" / "jobs_postings_collection" / "__init__.py").is_file()
    assert not (ROOT / "tools" / "collectors").exists()


def test_relocated_scripts_resolve_the_same_repository_root():
    assert dev_privacy.ROOT == upload_skills.ROOT == ROOT
    assert upload_skills.SKILLS_DIR == ROOT / "skills"
