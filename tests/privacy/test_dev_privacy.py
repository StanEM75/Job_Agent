"""Codex hook payloads and staged Git blob checks. Fictional data only."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tools.privacy.dev_privacy import ROOT, PrivacyBlock, check_hook, check_staged

SYNTHETIC_EMAIL = "candidate@privacy.invalid"


@pytest.fixture(autouse=True)
def no_configured_identity(monkeypatch):
    monkeypatch.delenv("JOB_SWARM_KNOWN_IDENTITY", raising=False)


def patch(path, text):
    return f"*** Begin Patch\n*** Add File: {path}\n+{text}\n*** End Patch"


def payload(command, name="apply_patch", cwd=ROOT):
    return {"tool_name": name, "tool_input": {"command": command}, "cwd": str(cwd)}


def run_codex(command, name="apply_patch", cwd=ROOT):
    return subprocess.run(
        [sys.executable, str(ROOT / "tools/privacy/dev_privacy.py"), "--hook", "codex"],
        input=json.dumps(payload(command, name, cwd)), text=True, capture_output=True,
    )


def test_codex_configuration_matches_documented_tools():
    config = json.loads((ROOT / ".codex/hooks.json").read_text())
    pre = config["hooks"]["PreToolUse"][0]
    assert all(re.fullmatch(pre["matcher"], tool) for tool in ("Bash", "apply_patch"))
    assert "--hook codex" in pre["hooks"][0]["command"]
    assert "git rev-parse --show-toplevel" in pre["hooks"][0]["command"]


def test_codex_patch_blocks_identifier_without_repeating_it():
    r = run_codex(patch("candidate_cv.md", SYNTHETIC_EMAIL))
    assert r.returncode == 2
    assert "email" in r.stderr and SYNTHETIC_EMAIL not in r.stderr and "candidate_cv" not in r.stderr


def test_codex_patch_allows_anonymized_text():
    assert run_codex(patch("candidate_cv.md", "[NAME] [EMAIL]")).returncode == 0


def test_patch_checks_multiple_files_independently():
    command = ("*** Begin Patch\n*** Add File: tests/privacy/test_fixture.py\n"
               f"+{SYNTHETIC_EMAIL}\n"
               f"*** Add File: candidate_cv.md\n+{SYNTHETIC_EMAIL}\n*** End Patch")
    assert run_codex(command).returncode == 2


def test_patch_only_scans_added_lines_not_deleted_identifiers():
    command = ("*** Begin Patch\n*** Update File: candidate_cv.md\n@@\n"
               f"-{SYNTHETIC_EMAIL}\n+[EMAIL]\n*** End Patch")
    assert run_codex(command).returncode == 0


def test_patch_checks_paths_relative_to_session_cwd():
    assert run_codex(patch("../candidate_cv.md", SYNTHETIC_EMAIL), cwd=ROOT / "app").returncode == 2


def test_patch_checks_rename_destination():
    command = ("*** Begin Patch\n*** Update File: report.txt\n*** Move to: candidate_cv.md\n"
               f"@@\n+{SYNTHETIC_EMAIL}\n*** End Patch")
    assert run_codex(command).returncode == 2


@pytest.mark.parametrize("path", [".env", ".env.local", ".vault/item.enc", "criteria.json", "suivi.csv"])
def test_patch_blocks_private_runtime_paths(path):
    assert run_codex(patch(path, "fictional")).returncode == 2


@pytest.mark.parametrize("command", ["cat .env", "cat .env.local", "cat .vault/x", "cat outputs/cv.txt",
                                     "git add -f criteria.json", "echo 'candidate@privacy.invalid' > resume.txt"])
def test_shell_blocks_literal_private_access(command):
    assert run_codex(command, "Bash").returncode == 2


@pytest.mark.parametrize("command", ["uv run pytest", "git status --short", "cat .env.example", "git diff -- README.md"])
def test_shell_allows_normal_development(command):
    assert run_codex(command, "Bash").returncode == 0


def test_known_identity_blocks_even_non_cv_file(monkeypatch):
    monkeypatch.setenv("JOB_SWARM_KNOWN_IDENTITY", "Fictional Person")
    with pytest.raises(PrivacyBlock, match="known_identity"):
        check_hook(payload(patch("notes.txt", "Fictional Person")), provider="codex")


def test_unknown_payload_fails_closed():
    with pytest.raises(PrivacyBlock, match="Malformed"):
        check_hook(None, provider="codex")
    with pytest.raises(PrivacyBlock, match="Malformed patch"):
        check_hook(payload("unexpected input"), provider="codex")


def git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def stage(repo, name, content):
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    git(repo, "add", "-f", "--", name)
    return path


@pytest.mark.parametrize("path", [".env", ".env.local", ".vault/record.enc", "outputs/application.txt",
                                 "criteria.json", "suivi.csv", ".coordinator_id"])
def test_git_staged_private_path_blocked(repo, path):
    stage(repo, path, "fictional")
    with pytest.raises(PrivacyBlock, match="Private runtime"):
        check_staged(repo)


def test_git_reads_staged_content_not_working_copy(repo):
    p = stage(repo, "candidate_cv.md", SYNTHETIC_EMAIL)
    p.write_text("[EMAIL]")
    with pytest.raises(PrivacyBlock, match="email"):
        check_staged(repo)
    git(repo, "add", "--", p.name)
    check_staged(repo)


def test_git_allows_example_env_and_synthetic_test_fixture(repo):
    stage(repo, ".env.example", "OPENAI_API_KEY=\nANTHROPIC_API_KEY=\nOTHER_SETTING=default\n")
    stage(repo, "tests/privacy/test_cv.py", f"FAKE = '{SYNTHETIC_EMAIL}'")
    check_staged(repo)


def test_git_blocks_uninspectable_cv_binary(repo):
    p = repo / "resume.pdf"
    p.write_bytes(b"%PDF-1.7\n\xff")
    git(repo, "add", "--", p.name)
    with pytest.raises(PrivacyBlock, match="binary CV-like"):
        check_staged(repo)


def install_privacy_tools(repo):
    import shutil

    for relative in (
        ".githooks/pre-commit", ".codex/hooks.json",
        "tools/__init__.py", "tools/privacy/__init__.py",
        "tools/privacy/dev_privacy.py", "tools/privacy/pii_check.py",
    ):
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)


def test_configured_codex_command_resolves_relocated_checker(repo):
    install_privacy_tools(repo)
    config = json.loads((repo / ".codex/hooks.json").read_text())
    command = config["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    cwd = repo / "tools"
    result = subprocess.run(
        command, shell=True, cwd=cwd,
        input=json.dumps(payload(patch("../candidate_cv.md", SYNTHETIC_EMAIL), cwd=cwd)),
        text=True, capture_output=True,
    )
    assert result.returncode == 2
    assert "email" in result.stderr and SYNTHETIC_EMAIL not in result.stderr
    allowed = subprocess.run(
        command, shell=True, cwd=cwd,
        input=json.dumps(payload(patch("../candidate_cv.md", "[EMAIL]"), cwd=cwd)),
        text=True, capture_output=True,
    )
    assert allowed.returncode == 0


def test_git_hook_installed_blocks_commit(repo):
    install_privacy_tools(repo)
    (repo / ".githooks/pre-commit").chmod(0o755)
    git(repo, "config", "core.hooksPath", ".githooks")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.org")
    stage(repo, ".env", "fictional")
    committed = subprocess.run(["git", "-C", str(repo), "commit", "-m", "Test"],
                               capture_output=True, text=True)
    assert committed.returncode != 0
    assert "Private runtime data is staged" in committed.stderr
    git(repo, "rm", "--cached", ".env")
    stage(repo, ".env.example", "OPENAI_API_KEY=")
    git(repo, "commit", "-qm", "Safe example")


def test_shell_blocks_literal_cv_document_read():
    assert run_codex("cat candidate_cv.md", "Bash").returncode == 2


def test_patch_blocks_nonempty_template_credentials():
    r = run_codex(patch(".env.example", "OPENAI_API_KEY=fictional-secret"))
    assert r.returncode == 2 and "fictional-secret" not in r.stderr


def test_git_blocks_nonempty_template_credentials(repo):
    stage(repo, ".env.example", "OPENAI_API_KEY=fictional-secret")
    with pytest.raises(PrivacyBlock, match="Credential values"):
        check_staged(repo)
