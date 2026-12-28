"""Guard tool package layout and repository-root resolution."""

from tools.legacy_anthropic import upload_skills
from tools.privacy import dev_privacy
from tests import ROOT


def test_tools_are_grouped_in_packages():
    root = ROOT / "tools"
    assert {p.name for p in root.glob("*.py")} == {"__init__.py"}
    for package in ("privacy", "search", "collectors", "applications", "legacy_anthropic", "storage"):
        assert (root / package / "__init__.py").is_file()


def test_relocated_scripts_resolve_the_same_repository_root():
    assert dev_privacy.ROOT == upload_skills.ROOT == ROOT
    assert upload_skills.SKILLS_DIR == ROOT / "skills"
