"""Development-only privacy checks for Codex, Claude Code and staged Git files.

This complements, never replaces, the runtime vault and PII checks. Shell
inspection is intentionally conservative and cannot interpret arbitrary code.
No diagnostic contains file names, commands, or matched identifier values.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.privacy.pii_check import find_pii  # noqa: E402

PRIVATE_DIRS = {".vault"}
PRIVATE_FILES = {
    "criteria.json", "suivi.csv", ".specialist_ids.json",
    ".coordinator_id", ".environment_id", ".skill_ids.json", ".last_session_id",
}
EXCLUDED_TOP_DIRS = {"tests", "skills", ".claude", ".codex", ".githooks", ".venv", "tools"}
CV_NAME = re.compile(r"(?:^|[^a-z])(cv|resume|master)(?:[^a-z]|$)", re.IGNORECASE)
PATCH_HEADER = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")
PRIVATE_LITERAL = re.compile(
    r"(?<![\w.-])(?:"
    + "|".join(re.escape(name) for name in sorted(PRIVATE_FILES | PRIVATE_DIRS | {"outputs"}))
    + r")(?![\w.-])"
)
ENV_LITERAL = re.compile(r"(?<![\w.-])\.env(?:\.[\w.-]+)?(?![\w.-])")
CREDENTIAL_LINE = re.compile(
    r"^[ \t]*(?:OPENAI_API_KEY|ANTHROPIC_API_KEY|FRANCE_TRAVAIL_CLIENT_ID|"
    r"FRANCE_TRAVAIL_CLIENT_SECRET|ADZUNA_APP_ID|ADZUNA_APP_KEY)[ \t]*=[ \t]*([^\r\n]*)\r?$",
    re.MULTILINE,
)
DOCUMENT_SUFFIXES = {".md", ".txt", ".json", ".csv", ".pdf", ".doc", ".docx", ".rtf", ".odt"}


class PrivacyBlock(Exception):
    """Safe diagnostic only; do not include sensitive input."""


def known_identity() -> list[str]:
    return [value.strip() for value in os.environ.get("JOB_SWARM_KNOWN_IDENTITY", "").split(";")
            if value.strip()]


def relative_path(path: str, root: Path, cwd: Path) -> Path | None:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = cwd / candidate
    # Match the lexical target even if a symlink points outside the repository.
    try:
        return Path(os.path.abspath(candidate)).relative_to(root.resolve())
    except ValueError:
        return None


def private_path(relative: Path, *, staged: bool = False) -> bool:
    return (
        any(part in PRIVATE_DIRS for part in relative.parts)
        or relative.name in PRIVATE_FILES
        or (relative.name.startswith(".env.") and relative.name != ".env.example")
        or relative.name == ".env"
        or (staged and "outputs" in relative.parts)
    )


def cv_path(relative: Path) -> bool:
    return bool(relative.parts and relative.parts[0] not in EXCLUDED_TOP_DIRS
                and (relative.parts[0] == "outputs" or CV_NAME.search(relative.name)))


def check_text(content: str, *, scan_patterns: bool) -> None:
    findings = find_pii(content, known_identity())
    findings = [f for f in findings if scan_patterns or f.kind == "known_identity"]
    if findings:
        details = ", ".join(f"{f.kind} (line {f.line})" for f in findings)
        raise PrivacyBlock(f"Personal identifiers detected: {details}. Use anonymized placeholders.")


def check_env_template(content: str) -> None:
    if any(match.group(1).strip() not in ("", '""', "''") for match in CREDENTIAL_LINE.finditer(content)):
        raise PrivacyBlock("Credential values must remain empty in the environment template.")


def check_path(path: str, root: Path, cwd: Path) -> Path | None:
    relative = relative_path(path, root, cwd)
    if relative is not None:
        if private_path(relative):
            raise PrivacyBlock("Access to a private runtime path is not allowed in development tools.")
        check_text(relative.as_posix(), scan_patterns=False)
    return relative


def check_patch(command: str, root: Path, cwd: Path) -> None:
    """Check paths and added lines separately, including rename destinations."""
    current: Path | None = None
    scan_patterns = False
    added: list[str] = []
    headers = 0

    def flush() -> None:
        if added:
            content = "\n".join(added)
            if current is not None and current.name == ".env.example":
                check_env_template(content)
            check_text(content, scan_patterns=scan_patterns)

    for line in command.splitlines():
        header = PATCH_HEADER.match(line)
        if header:
            headers += 1
            flush()
            added = []
            relative = check_path(header.group(1), root, cwd)
            # A move can change the sensitivity of the target as well.
            if line.startswith("*** Move to:"):
                scan_patterns = scan_patterns or bool(relative and cv_path(relative))
            else:
                scan_patterns = bool(relative and cv_path(relative))
            current = relative
        elif line.startswith("+") and current is not None:
            added.append(line[1:])
    flush()
    if not headers:
        raise PrivacyBlock("Malformed patch: no file headers.")


def check_hook(payload, root: Path = ROOT, *, provider: str) -> None:
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input"), dict):
        raise PrivacyBlock("Malformed development hook payload.")
    tool = payload["tool_input"]
    cwd_value = payload.get("cwd") or str(root)
    if not isinstance(cwd_value, str):
        raise PrivacyBlock("Malformed development hook working directory.")
    cwd = Path(cwd_value)

    if provider == "codex":
        name = payload.get("tool_name")
        command = tool.get("command")
        if not isinstance(command, str):
            raise PrivacyBlock("Missing development tool command.")
        if name == "apply_patch":
            check_patch(command, root, cwd)
        elif name == "Bash":
            # A literal path check covers common shell access, not all code.
            if PRIVATE_LITERAL.search(command) or any(
                match.group() != ".env.example" for match in ENV_LITERAL.finditer(command)
            ):
                raise PrivacyBlock("Shell command references a private runtime path.")
            # Recognize simple literal document names without opening them.
            # Shell expansions, computed paths and arbitrary programs remain
            # outside this heuristic.
            try:
                lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
                lexer.whitespace_split = True
                lexer.commenters = ""
                tokens = list(lexer)
            except ValueError:
                tokens = []
            for token in tokens:
                relative = relative_path(token, root, cwd)
                if relative is not None and relative.suffix.lower() in DOCUMENT_SUFFIXES and cv_path(relative):
                    raise PrivacyBlock("Shell command references a CV-like document. Use fictional fixtures for development.")
            check_text(command, scan_patterns=bool(CV_NAME.search(command)))
        else:
            raise PrivacyBlock("Unexpected development hook tool.")
    elif provider == "claude":
        path = tool.get("file_path")
        if not isinstance(path, str):
            raise PrivacyBlock("Missing development edit path.")
        relative = check_path(path, root, cwd)
        if relative is None:
            return
        content = tool.get("content", tool.get("new_string", ""))
        if not isinstance(content, str):
            raise PrivacyBlock("Malformed development edit content.")
        if relative.name == ".env.example":
            check_env_template(content)
        check_text(content, scan_patterns=cv_path(relative))
    else:
        raise PrivacyBlock("Unexpected development hook provider.")


def git_bytes(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args], check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        raise PrivacyBlock("Unable to inspect staged Git content.") from None


def check_staged(root: Path = ROOT) -> None:
    """Read staged blobs rather than working-tree files; reject private paths."""
    paths = git_bytes(root, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMRT")
    for raw_path in paths.split(b"\x00"):
        if not raw_path:
            continue
        path = os.fsdecode(raw_path)
        relative = Path(path)
        if private_path(relative, staged=True):
            raise PrivacyBlock("Private runtime data is staged. Unstage it before committing.")
        check_text(path, scan_patterns=False)
        if cv_path(relative) and relative.suffix.lower() in {".pdf", ".docx", ".doc", ".xlsx", ".png", ".jpg", ".jpeg", ".zip"}:
            raise PrivacyBlock("Cannot inspect a binary CV-like staged file.")
        blob = git_bytes(root, "show", ":" + path)
        try:
            content = blob.decode("utf-8")
        except UnicodeDecodeError:
            if cv_path(relative):
                raise PrivacyBlock("Cannot inspect a binary CV-like staged file.")
            continue
        if relative.name == ".env.example":
            check_env_template(content)
        check_text(content, scan_patterns=cv_path(relative))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--hook", choices=("codex", "claude"))
    mode.add_argument("--staged", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.staged:
            check_staged()
        else:
            try:
                payload = json.load(sys.stdin)
            except ValueError:
                raise PrivacyBlock("Malformed development hook JSON.") from None
            check_hook(payload, provider=args.hook)
    except PrivacyBlock as exc:
        print(f"Blocked: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
