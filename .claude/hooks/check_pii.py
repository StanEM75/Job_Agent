#!/usr/bin/env python3
"""Backward-compatible Claude Code entry point for the shared privacy check."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.privacy.dev_privacy import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["--hook", "claude"]))
