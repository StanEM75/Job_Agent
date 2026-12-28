"""Validate optional legacy provisioning commands without network calls."""

import os
import subprocess
import sys

import pytest

from tests import ROOT


@pytest.mark.parametrize("module", ["upload_skills", "setup_environment"])
def test_legacy_provisioning_cli_requires_credentials_without_network(module):
    result = subprocess.run(
        [sys.executable, "-m", f"tools.legacy_anthropic.{module}"],
        cwd=ROOT, env={**os.environ, "ANTHROPIC_API_KEY": ""},
        text=True, capture_output=True,
    )
    assert result.returncode == 1
    assert "Set ANTHROPIC_API_KEY" in result.stderr
