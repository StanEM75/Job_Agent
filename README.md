# Job Search Swarm

A coordinator agent plus five specialist sub-agents (Evaluator, Sorter, Investigator, Writer, Critic) with agent definitions for the OpenAI Agents SDK and Claude Managed Agents. Python collectors find job postings; the agents score them against your CV, researches the employers and prepares application files. **You review, choose and send them yourself: the tool never sends anything.**

## Status

| Part                                                                          | State                                                                                  |
| ----------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| Local app (Streamlit), **Demo mode**                                          | Works, tested end to end with fictional data and simulated agents                      |
| Vault, consent, anonymizer, PII checks, selection rules, tracker, review gate | Implemented and tested                                                                 |
| Collectors (France Travail, Adzuna, RSS, career pages, JobSpy)                | Implemented, tested against mocked responses only. **Never run against the live APIs** |
| Agents and skills (definitions, upload scripts)                               | Provider-neutral local skill contracts; both providers still unvalidated live                                         |
| **Live mode** (real agents)                                                   | OpenAI connected and tested offline with mock models; **not validated against live APIs**                         |

## How it works

One phase per step, with the human decisions enforced **in code**, not in prompts:

1. **Criteria**: you define the search.
2. **CV**: you give explicit consent; the CV is stored encrypted locally (AES-256-GCM, key in the OS keychain); your identity (name, email, phone, address, profile links) is replaced by placeholders; you validate the anonymized master CV.
3. **Search**: collect deterministically in Python, score (the Evaluator rates, code computes totals), hard filters in code (threshold, dealbreakers, excluded employers), Sorter ranks, top N.
4. **Applications**: company brief, three CV versions (A/B/C) with a before/after table, a Critic check. The app shows the risks first, then the change tables; you must confirm you read them, and a version with a blocking issue needs an explicit override.
5. **Tracking**: `suivi.csv` with the follow-up date at D+7.

Application payloads are checked for known personal identifiers before model calls (fail closed). Real identity is put back locally, only in the documents you download.

## Quick start (Demo, no API key)

```bash
uv sync
uv run streamlit run app/streamlit_app.py
```

Open http://localhost:8501, pick **Demo**, load the sample CV. The first CV analysis creates a key named `job-search-swarm` in your OS keychain.

## Collect job postings without AI

Collection runs the same Python code as the app and needs neither a CV nor an
OpenAI/Anthropic API key. Save your criteria in the app, fill in the relevant
job API credentials in your local environment, then run:

```bash
uv run python -m src.jobs_postings_collection.collect
```

The script writes consolidated JSON to stdout with normalized `postings`,
deduplication/age filter `dropped` reasons and per-source `sources` statuses.
To save individual JSON reports and the consolidated result in a git-ignored
directory, run:

```bash
uv run python -m src.jobs_postings_collection.collect --output-dir outputs/collectors
```

With the default two sources, this writes `adzuna.json`, `france_travail.json`
and `postings.json`. Every attempted source produces a report, even when
skipped, rate-limited or failing. Each source report uses the same JSON schema
(`source`, `status`, `postings`) and contains normalized postings before global
deduplication and age filtering. An unsuccessful source has an empty list.
The combined report records this run only; files from sources not attempted
are not updated. Use a fresh output directory to keep runs separate.

Each collector can also run independently, for example:

```bash
uv run python -m src.jobs_postings_collection.adzuna --output-dir outputs/collectors
uv run python -m src.jobs_postings_collection.france_travail --output-dir outputs/collectors
```

The other modules are `rss`, `career_pages` and `jobspy_module`. Equivalently,
use `python -m src.jobs_postings_collection.collect --source adzuna` with `uv run`.
Single-source runs emit only the selected source's JSON on stdout and write
only its corresponding file when `--output-dir` is set. No source is queried
twice. The internal Python API keeps typed postings for the application; it
does not create files unless the CLI export is requested.

### Common posting schema

Every normalized posting from every collector includes its original fields
(ID, title, company, location, URL, publication date, description, source,
salary and contract), plus the following deterministic enrichment fields:

```json
{
  "technologies": ["Azure", "dbt", "Snowflake"],
  "programming_languages": ["Python", "SQL"],
  "skills": ["CI/CD", "Data Modeling", "ETL"],
  "seniority": "Senior",
  "experience_years_min": 5,
  "remote_policy": "Hybrid"
}
```

All six keys are always present in both individual and consolidated JSON
reports and in postings passed to the evaluator. Extraction uses title and
description only, with an extensible keyword/alias vocabulary in
`src/jobs_postings_collection/enrichment.py`. Seniority is matched in the title; experience
and remote policy require explicit wording. Unknown or conflicting information
is represented as `null`. Keyword mentions are not necessarily requirements;
the source description remains authoritative. Adzuna snippets and other
incomplete descriptions may omit relevant skills. No additional API/LLM calls
are made.

Exit codes: 0 = all attempted sources succeeded; 1 = partial result;
2 = invalid criteria, export error or no source succeeded. No LLM is called.

Existing sources (no new providers added):

| Source | Configuration |
| --- | --- |
| France Travail | France; API client ID and secret |
| Adzuna | France endpoint; API app ID and key |
| RSS/Atom | Optional; supply explicit feed URLs with repeatable `--rss-url` flags |
| Career pages | Optional; supply explicit job page URLs with repeatable `--career-url` flags; JSON-LD only |
| LinkedIn and Indeed via JobSpy | Disabled by default; needs explicit user opt-in in saved criteria and the optional dependency |

There are no predefined RSS feeds or career-page URLs. Those flags are currently
available in the standalone script. France-specific sources and defaults do
not cover a Canadian job search yet. Each source retains its existing query
limits, rate-limit handling and credential checks. Live APIs remain untested.

## Deterministic technology and general skills scoring

Score a single-source or consolidated collector JSON report locally, without
an LLM, CV or credentials:

```bash
uv run python -m src.jobs_postings_scoring.score --input outputs/collectors/postings.json --output outputs/scoring/scores.json
```

The report is ranked by the combined raw score (highest first, posting ID for
ties). It contains a separate record per posting:

```json
{
  "max_technology_score": 73,
  "max_skills_score": 63,
  "max_total_score": 136,
  "scores": [
    {
      "id": "adzuna:123",
      "technology_score": 27,
      "matched_technologies": {"dbt": 10, "Git": 7, "Snowflake": 10},
      "skills_score": 15,
      "matched_skills": {"Data Modeling": 7, "Data Quality": 8},
      "total_score": 42
    }
  ]
}
```

The two weight dictionaries are defined in `src/jobs_postings_scoring/score.py`.
Each technology and general skill counts once, regardless of repeated mentions
or recognized aliases. Unweighted items (including ETL, which is distinct
from ELT) add zero points. If a normalized list is missing or empty, the scorer
reuses the collector's title and description enrichment. The raw maximum is
73 technology points plus 63 skills points, for a combined score out of 136.
No normalization or agent evaluation is applied. The report stays local and
separate from the original collector JSON and BigQuery posting table.
No offer is excluded based on its score.

### Incremental offer selection

Select up to five new job postings with the highest combined score and archive
all remaining new postings separately:

```bash
uv run python -m src.jobs_postings_scoring.select_offers --input outputs/collectors/postings.json --output-dir outputs/scoring
```

The selector reuses the scoring module directly, so a separate scoring CLI run
is not required. It writes two cumulative JSON reports, `best_offers.json`
and `other_offers.json`, with the complete original posting and both score
breakdowns. Each has a top-level `postings` list. Previously archived IDs are
skipped across both files, even if their source content changes; earlier
classifications remain unchanged. The five-offer limit is per batch of unseen
IDs, not a limit on the accumulated best archive. Ties use the stable posting
ID, and a batch of fewer than five unseen postings goes entirely into the best
archive. There is no minimum score threshold.

The command prints JSON counts for new best, new other, skipped existing and
cumulative archive sizes. Use one writer per archive directory. A temporary
pending selection journal allows a later invocation to finish an interrupted
two-file update without promoting previously rejected offers. Keep both
archives together under the ignored `outputs/` directory. These reports
are local selection results, not BigQuery ingestion inputs.

## Optional BigQuery storage

Use a dedicated Google Cloud project with the BigQuery API enabled and an
existing dataset in the chosen location. Configure local Application Default
Credentials (ADC) and install the optional dependency:

```bash
gcloud auth application-default login
uv sync --extra bigquery
```

Set the following in your local `.env` (replace the project and location if
needed):

```dotenv
GCP_PROJECT_ID=your-gcp-project
BQ_DATASET=job_agent
BQ_LOCATION=EU
```

Collect and normalize offers, then validate the batch locally before writing:

```bash
uv run python -m src.jobs_postings_collection.collect --output-dir outputs/collectors
uv run --extra bigquery python -m tools.storage.job_repository --input outputs/collectors/postings.json --dry-run
uv run --extra bigquery python -m tools.storage.job_repository --input outputs/collectors/postings.json
```

The repository creates the `job_postings` table in the configured existing
dataset. It deduplicates source IDs within a batch, uploads only validated
posting fields to an expiring staging table, then uses a transactional SQL
MERGE to insert new jobs, update changed content and refresh `last_seen_at`
for unchanged jobs. The JSON result distinguishes new, changed and unchanged
job IDs. `first_seen_at` is preserved; `updated_at` changes only when the
normalized content hash changes. An empty batch does not delete any jobs.

The persistent key is based on the source and its stable external ID; the
existing collector handles cross-source duplicates within each run. Historical
cross-source alias matching and a scoring cache are not included yet. Use a
single writer for the table; BigQuery does not enforce uniqueness here.
No raw API responses, criteria, CVs, applications or evaluation results are
sent. Contact identifiers are heuristically redacted and URLs lose query
strings and fragments. The full source URLs stay in the local reports.
Unknown array values become empty arrays in BigQuery's repeated columns; the
local normalized JSON retains nulls. The PII check is not a guarantee of
anonymity, particularly for names not provided to the detector.

This is an opt-in CLI: Streamlit and the evaluator workflow are unchanged.
No live BigQuery writes have been verified; the storage tests mock the client.

## Live mode

Dependencies are defined in `pyproject.toml`; use `uv sync` (there is no
separate requirements file).

Create a local `.env` file in the repository root and fill in only the values
needed for your chosen backend and job sources. Do not commit the file.

```dotenv
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
FRANCE_TRAVAIL_CLIENT_ID=
FRANCE_TRAVAIL_CLIENT_SECRET=
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
```

The optional model overrides are `OPENAI_MODEL_FAST`, `OPENAI_MODEL_BALANCED`
and `OPENAI_MODEL_STRONG`. Defaults are defined in `create_specialists.py`.

### OpenAI Live mode

1. Set `OPENAI_API_KEY` in your local `.env` and the credentials for the
   job collectors you use (France Travail, Adzuna).
2. Run `uv sync` and `uv run streamlit run app/streamlit_app.py`.
3. Select **Live (OpenAI)**, save criteria and explicitly validate the anonymized CV.

No cloud agent provisioning or ID files are required. The coordinator handles
evaluation, sorting, employer research and writing through phase-specific tools;
Python runs the Critic/Writer review loop, with at most three reviews per version
and two revision rounds. Local collectors handle job collection; no Scout agent is used.

The OpenAI backend checks payloads and model inputs (including nested tool calls)
for identifiers, disables SDK tracing and requests non-stored model responses.
This is not a guarantee of zero provider retention: the PII detector is
heuristic, and provider data policies still apply. The actual live API has not
been tested; start with fictional data and a small search.

For offline inspection of agent definitions, run:

```bash
uv run python create_specialists.py
uv run python create_coordinator.py
```

These commands make no model calls. Export optional model overrides or load
the environment before building.

### Legacy Anthropic Live mode (optional)

1. In your local `.env`, fill in `ANTHROPIC_API_KEY`, France Travail (`FRANCE_TRAVAIL_CLIENT_ID`/`_SECRET`) and Adzuna (`ADZUNA_APP_ID`/`_KEY`) credentials. Multi-agent on Managed Agents is a research preview: your workspace may need access.
2. Create the cloud resources, in this order:
   ```bash
   uv run python create_specialists.py --provider anthropic
   uv run python -m tools.legacy_anthropic.upload_skills
   uv run python create_coordinator.py --provider anthropic
   uv run python -m tools.legacy_anthropic.setup_environment
   ```
3. Start the app and choose **Live (Anthropic)**. Existing legacy cloud agents
   should be reprovisioned with the updated five-specialist roster before use.

Model IDs in `create_specialists.py` / `create_coordinator.py` should be checked against your workspace.

## Skills and developer tooling

The four `skills/*/SKILL.md` files are provider-neutral runtime instructions.
OpenAI agents read them directly at construction time; the optional Anthropic
uploader uses the same skill-to-agent mapping. These are application skills,
not automatically installed Codex development skills. Their JSON examples are
tested against the OpenAI backend contracts.

For development with Codex, `AGENTS.md` contains the repository conventions.
A trusted project can load `.codex/hooks.json`; review and trust the hook in
Codex with `/hooks` before relying on it. It checks literal shell commands
and added patch content with the shared `tools/privacy/dev_privacy.py` checker.
The Claude Code hook calls the same checker.

The checker refuses private runtime paths, literal shell references to CV-like
documents, identified PII in CV-like edits, and nonempty credential assignments
in any local environment template. To check for your own name or aliases, export
`JOB_SWARM_KNOWN_IDENTITY` as a semicolon-separated list in your local
environment. Do not commit the list.

Before committing, scan the staged Git blobs:

```bash
python3 tools/privacy/dev_privacy.py --staged
```

Optionally install the repository's pre-commit hook (review any existing
`core.hooksPath` first; this command replaces that setting):

```bash
git config core.hooksPath .githooks
```

This blocks staged private paths (including all `outputs/` files), PII in
CV-like documents, configured identity strings in staged text, and nonempty
credential assignments in any staged environment template. It also refuses uninspectable binary
CV-like files. These checks are heuristic, not a sandbox or secret scanner:
computed shell paths, other tools, unrecognized document names, new secrets
and direct remote commits can bypass them. Keep the runtime vault and PII
gates enabled and never put actual CVs or credentials in development prompts,
fixtures or repository files.

## Layout

Deterministic job collection lives in `src/jobs_postings_collection/`,
independent of agent tools and orchestration. Tools are grouped by responsibility.
The privacy package contains code only; private runtime files retain their
existing ignored locations.

```
app/                  Streamlit UI, pipeline (phases + decision points), backends (demo / live)
src/
  jobs_postings_collection/  France Travail, Adzuna, RSS, career pages and JobSpy (off by default)
  jobs_postings_scoring/     deterministic weighted technology and skills ranking
tools/
  privacy/           encrypted vault, anonymizer, PII checks and developer privacy checker
  search/            search criteria and deterministic scoring/selection
  storage/           optional incremental BigQuery repository for job postings
  applications/      user review gate and application tracker
  legacy_anthropic/  optional Anthropic environment and skill provisioning
skills/               scoring-grid, cv-tailoring, company-brief, critic-checklist
.codex/               Codex project privacy hook
.claude/              optional legacy Claude Code privacy hook
.githooks/            optional staged-content privacy check
create_*.py           build OpenAI agents or provision legacy Managed Agents
tests/
  privacy/           vault, anonymization, PII and development hooks
  search/            criteria and offer selection
  collectors/        source-specific collectors and collection CLI
  storage/           BigQuery preparation and mocked persistence
  scoring/           deterministic technology and skills scoring
  applications/      review gate and tracking
  agents/            specialist definitions and skill contracts
  app/               pipeline, backend and Streamlit integration
  legacy_anthropic/  legacy provisioning entry points
  architecture/      package layout and path invariants
```

## Tests

```bash
uv run pytest
# Or run just one area:
uv run pytest tests/collectors/
```

The suite covers both agent builders, skill JSON contracts, the OpenAI runner
with fake model responses, the Streamlit Demo flow, development hooks and an
actual Git pre-commit rejection in a disposable repository. No API keys or
real CVs are needed.

## Privacy and safety rules

- CV and master CV live only in the local encrypted vault; retention 90 days by default; "Delete all my data" in the app.
- Never commit personal data or credentials: `.vault/`, `criteria.json`, `suivi.csv`, `outputs/`, `.env` and its variants and agent ID files are git-ignored.
- JobSpy (LinkedIn, Indeed) is off unless you accept the warning; guest mode, low volume, stops at the first 429.
- No agent has any way to send or submit an application.
- Name detection is not pattern-based: give your name so it can be anonymized.

See `AGENTS.md` for the project conventions (all code in English).
