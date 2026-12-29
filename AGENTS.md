# AGENTS.md

## Project

Job Search Swarm: a coordinator agent plus specialist sub-agents (Evaluator, Sorter, Investigator, Writer, Critic) with the OpenAI Agents SDK Live backend and an optional legacy Claude Managed Agents backend. Deterministic Python collectors find job postings; the agents score them and prepare application files that the user reviews and sends. The system never sends anything itself.

## Language rule

All code in this repository is written in English:

- Identifiers (variables, functions, classes, files, modules)
- Comments and docstrings
- Error messages, log messages and CLI prompts
- Tests (names, comments, fixtures, sample data)
- Agent system prompts and skill files (`SKILL.md`)
- Commit messages and README content

Only the content produced for the end user at runtime (daily digest, cover letters, follow-up messages) may be in French, and that is controlled by the user's `languages` criterion, not hardcoded. Agent prompts must instruct the agent which language to answer in.

Do not mix languages inside a file. No accented characters in source code except inside runtime data for the end user.

## Privacy rules (non-negotiable)

- The CV and master CV live only in the encrypted local vault (`tools/privacy/vault.py`). Never write their content to logs, error messages, temp files or git.
- Storing a CV requires a recorded consent (`Vault.record_consent`). Never bypass `consent_scope`.
- Anonymize the CV (name, email, phone, address) before sending anything to an API.
- Personal files are git-ignored: `.vault/`, `criteria.json`, `suivi.csv`, `outputs/`, `.env`, agent ID files. Never commit them. Do not open private runtime files with coding tools or put real CVs in development prompts or fixtures. Use fictional data.
- Only validated public job posting fields may be uploaded to BigQuery. Never upload CVs, identity mappings, criteria, applications or raw API responses.
- No tool for sending applications or clicking "Apply" is ever given to an agent.
- JobSpy (LinkedIn, Indeed) stays disabled unless the user explicitly accepts the warning.

## Commands

- Install: `uv sync`
- Tests: `uv run pytest`
- Before committing: `python3 tools/privacy/dev_privacy.py --staged`. Review the Codex hook via `/hooks` and use the optional Git hook as described in README.
- Python >= 3.13; use `uv add` for dependencies.

## Conventions

- Security guarantees (consent, vault access, deletion) are enforced in code, not in prompts.
- Deterministic work (job collection, CSV tracking, score arithmetic, date logic) is code, not an LLM agent.
- Place new tools in the relevant responsibility package under `tools/` (privacy, search, storage, applications, or legacy_anthropic).
- Keep deterministic job posting collection in `src/jobs_postings_collection/`, independent of agent tools and orchestration.
- Every new module comes with tests in the matching responsibility package under `tests/`.
- Use `tests.ROOT` for repository-relative test paths; shared test helpers belong beside the tests that use them.
- Keep runtime instructions in `skills/*/SKILL.md` provider-neutral and consistent with the backend JSON contracts.
