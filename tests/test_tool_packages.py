"""Guard the organized tool layout and relocated legacy module entry points."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.legacy_anthropic import upload_skills
from tools.privacy import dev_privacy

ROOT = Path(__file__).resolve().parents[1]


def test_tools_are_grouped_in_packages():
    root = ROOT / "tools"
    assert {p.name for p in root.glob("*.py")} == {"__init__.py"}
    for package in ("privacy", "search", "collectors", "applications", "legacy_anthropic"):
        assert (root / package / "__init__.py").is_file()


def test_relocated_scripts_resolve_the_same_repository_root():
    assert dev_privacy.ROOT == upload_skills.ROOT == ROOT
    assert upload_skills.SKILLS_DIR == ROOT / "skills"


@pytest.mark.parametrize("module", ["upload_skills", "setup_environment"])
def test_legacy_provisioning_cli_requires_credentials_without_network(module):
    result = subprocess.run(
        [sys.executable, "-m", f"tools.legacy_anthropic.{module}"],
        cwd=ROOT, env={**os.environ, "ANTHROPIC_API_KEY": ""},
        text=True, capture_output=True,
    )
    assert result.returncode == 1
    assert "Set ANTHROPIC_API_KEY" in result.stderr
