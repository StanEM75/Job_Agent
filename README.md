# Job Search Swarm

A coordinator agent plus six specialist sub-agents (Scout, Evaluator, Sorter, Investigator, Writer, Critic) with agent definitions for the OpenAI Agents SDK and Claude Managed Agents. It finds job postings, scores them against your CV, researches the employers and prepares application files. **You review, choose and send them yourself: the tool never sends anything.**

## Status

| Part                                                                          | State                                                                                  |
| ----------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| Local app (Streamlit), **Demo mode**                                          | Works, tested end to end with fictional data and simulated agents                      |
| Vault, consent, anonymizer, PII checks, selection rules, tracker, review gate | Implemented and tested                                                                 |
| Collectors (France Travail, Adzuna, RSS, career pages, JobSpy)                | Implemented, tested against mocked responses only. **Never run against the live APIs** |
| Agents and skills (definitions, upload scripts)                               | OpenAI definitions available locally; neither provider validated live                                         |
| **Live mode** (real agents)                                                   | **Not validated.** First real run expected to need adjustments                         |

## How it works

One phase per step, with the human decisions enforced **in code**, not in prompts:

1. **Criteria**: you define the search.
2. **CV**: you give explicit consent; the CV is stored encrypted locally (AES-256-GCM, key in the OS keychain); your identity (name, email, phone, address, profile links) is replaced by placeholders; you validate the anonymized master CV.
3. **Search**: collect, score (the Evaluator rates, code computes totals), hard filters in code (threshold, dealbreakers, excluded employers), Sorter ranks, top N.
4. **Applications**: company brief, three CV versions (A/B/C) with a before/after table, a Critic check. The app shows the risks first, then the change tables; you must confirm you read them, and a version with a blocking issue needs an explicit override.
5. **Tracking**: `suivi.csv` with the follow-up date at D+7.

Anything sent to an AI service is checked for personal identifiers first (fail closed). Real identity is put back locally, only in the documents you download.

## Quick start (Demo, no API key)

```bash
uv sync
uv run streamlit run app/streamlit_app.py
```

Open http://localhost:8501, pick **Demo**, load the sample CV. The first CV analysis creates a key named `job-search-swarm` in your OS keychain.

## Live mode

The OpenAI agent factories are implemented, but the existing Streamlit Live backend still uses Anthropic. Configuring an OpenAI key alone does not enable OpenAI Live mode.

### OpenAI agent definitions (offline)

```bash
uv run python create_specialists.py
uv run python create_coordinator.py
```

These commands build and display local SDK agent definitions without model calls,
cloud provisioning or ID files. The specialist skills are read from `skills/`
at construction time; only Investigator has a web search tool. Model overrides
are documented in `.env.example` (export them or load the environment before building).

The future OpenAI runner must enforce the existing consent, PII and review
gates, restrict tools to the current phase, enforce the Critic revision limit
and disable sensitive tracing before running agents. No OpenAI Live run has
been validated.

### Existing Anthropic Live mode

1. `cp .env.example .env` and fill in `ANTHROPIC_API_KEY`, France Travail (`FRANCE_TRAVAIL_CLIENT_ID`/`_SECRET`) and Adzuna (`ADZUNA_APP_ID`/`_KEY`) credentials. Multi-agent on Managed Agents is a research preview: your workspace may need access.
2. Create the cloud resources, in this order:
   ```bash
   uv run python create_specialists.py --provider anthropic
   uv run python tools/upload_skills.py
   uv run python create_coordinator.py --provider anthropic
   uv run python tools/setup_environment.py
   ```
3. Start the app and choose **Live**.

Model IDs in `create_specialists.py` / `create_coordinator.py` should be checked against your workspace.

## Layout

```
app/                  Streamlit UI, pipeline (phases + decision points), backends (demo / live)
tools/                vault, anonymizer, pii_check, selection, tracker, review_gate, config
tools/collectors/     France Travail, Adzuna, RSS, career pages (JSON-LD), JobSpy (off by default)
skills/               scoring-grid, cv-tailoring, company-brief, critic-checklist
.claude/              project hook that blocks CV-like files containing personal identifiers
create_*.py           build OpenAI agents or provision legacy Managed Agents
tests/                pytest suite
```

## Tests

```bash
uv run pytest
```

## Privacy and safety rules

- CV and master CV live only in the local encrypted vault; retention 90 days by default; "Delete all my data" in the app.
- Nothing personal is committed: `.vault/`, `criteria.json`, `suivi.csv`, `outputs/`, `.env` and agent ID files are git-ignored.
- JobSpy (LinkedIn, Indeed) is off unless you accept the warning; guest mode, low volume, stops at the first 429.
- No agent has any way to send or submit an application.
- Name detection is not pattern-based: give your name so it can be anonymized.

See `AGENTS.md` for the project conventions (all code in English).
