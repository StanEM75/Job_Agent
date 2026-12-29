"""
Pipeline: the sequence of phases and the human decision points, in code.

The UI (or any other front end) drives this class; it never talks to a
backend directly. Guarantees enforced here, not in prompts:
- no CV is read without a recorded consent;
- the CV is anonymized before any backend call, and every payload is checked
  with `assert_no_pii` first (fail closed);
- scoring only starts once the user validated the master CV;
- score arithmetic, hard filters and top N are plain code;
- a CV version can only be chosen through `validate_choice`;
- nothing is ever sent anywhere: `choose` returns text for the user to send.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from typing import Callable

from app.backends import Backend
from tools.privacy.anonymizer import Anonymizer, save_mapping
from src.jobs_postings_collection.collect import CollectionResult, collect_all
from tools.search.criteria import Criteria
from tools.privacy.pii_check import assert_no_pii
from tools.applications.review_gate import LABELS, validate_choice
from tools.search.selection import apply_hard_filters
from tools.applications.tracker import Tracker
from tools.privacy.vault import ConsentRequired, Vault

CONSENT_SCOPE = "cv_parsing"


class PipelineError(Exception):
    pass


def default_collector(criteria: Criteria) -> CollectionResult:
    return collect_all(criteria)


class Pipeline:
    def __init__(
        self,
        vault: Vault,
        backend: Backend,
        criteria: Criteria,
        *,
        known_identity: list[str],
        tracker: Tracker | None = None,
        collector: Callable[[Criteria], CollectionResult | list[dict]] = default_collector,
    ) -> None:
        self.vault, self.backend, self.criteria = vault, backend, criteria
        self.identity = [n for n in known_identity if n.strip()]
        self.tracker = tracker or Tracker()
        self.collector = collector
        self.anonymizer = Anonymizer(self.identity)
        self.master_cv_id: str | None = None
        self.master_cv_validated = False
        self.collection_sources: dict[str, str] = {}
        self.postings: dict[str, dict] = {}
        self.digest: list[dict] = []
        self.eliminated: list[dict] = []
        self.applications: dict[str, dict] = {}

    # -- CV ---------------------------------------------------------------------

    def ingest_cv(self, raw_text: str, consent: bool) -> str:
        """Store the CV encrypted, anonymize it, return the anonymized master CV for validation."""
        if not consent:
            raise ConsentRequired("Explicit consent is required before the CV is parsed.")
        if not self.identity:
            raise PipelineError("Provide your name so it can be anonymized.")
        self.master_cv_validated = False
        self.master_cv_id = None
        self._reset_search()
        self.anonymizer = Anonymizer(self.identity)
        self.vault.record_consent(CONSENT_SCOPE)
        self.vault.put(raw_text.encode(), "cv")
        anonymized = self.anonymizer.anonymize(raw_text)  # fail closed
        self.master_cv_id = self.vault.put(anonymized.encode(), "master_cv")
        save_mapping(self.vault, self.anonymizer)
        self.master_cv_validated = False
        return anonymized

    @property
    def master_cv(self) -> str:
        if not self.vault.has_consent(CONSENT_SCOPE):
            raise ConsentRequired("Explicit CV consent is required.")
        if not self.master_cv_id:
            raise PipelineError("No master CV yet.")
        return self.vault.get(self.master_cv_id).decode()

    def validate_master_cv(self) -> None:
        if not self.master_cv_id:
            raise PipelineError("No master CV to validate.")
        self.master_cv_validated = True

    # -- search -------------------------------------------------------------------

    def _guard(self, payload) -> None:
        """Nothing leaves unless it is free of personal identifiers."""
        assert_no_pii(json.dumps(payload, ensure_ascii=False), self.identity)

    def _sanitize_posting(self, p: dict) -> dict:
        """Third-party contact details in a posting (recruiter email...) are redacted too."""
        scrub = Anonymizer([])
        return {**p, "description": scrub.anonymize(p.get("description", ""))}

    def _reset_search(self) -> None:
        self.collection_sources = {}
        self.postings = {}
        self.digest = []
        self.eliminated = []
        self.applications = {}

    def search(self, postings: list[dict] | None = None) -> list[dict]:
        if not self.master_cv_validated:
            raise PipelineError("Validate the master CV before scoring.")
        master_cv = self.master_cv
        self._reset_search()
        raw = postings if postings is not None else self.collector(self.criteria)
        collection_dropped = []
        if isinstance(raw, CollectionResult):
            self.collection_sources = raw.sources.copy()
            collection_dropped = raw.dropped.copy()
            raw = [p.to_dict() for p in raw.postings]
        self.postings = {p["id"]: self._sanitize_posting(p) for p in raw}
        if not self.postings:
            self.digest, self.eliminated = [], collection_dropped
            return []

        criteria = asdict(self.criteria)
        self._guard([master_cv, criteria, list(self.postings.values())])
        scored = self.backend.evaluate(master_cv, criteria, list(self.postings.values()))
        self._guard(scored)

        passed, eliminated = apply_hard_filters(scored, self.postings, self.criteria)
        selected: list[dict] = []
        if passed:
            self._guard(passed)
            result = self.backend.sort(passed, self.criteria.max_dossiers)
            self._guard(result)
            by_id = {x["offer_id"]: x for x in passed}
            notes = {s["id"]: s for s in result.get("selected", [])}
            order = sorted((i for i in notes if i in by_id), key=lambda i: notes[i].get("rank", 1e9))
            selected = [by_id[i] for i in order][: self.criteria.max_dossiers]  # never add back, never exceed N
            eliminated += [d for d in result.get("dropped", []) if isinstance(d, dict)]
            eliminated += [{"id": i, "reason": "not kept by the Sorter"} for i in by_id if i not in order and i not in
                           {d.get("id") for d in result.get("dropped", []) if isinstance(d, dict)}]
        self.eliminated = collection_dropped + eliminated
        self.digest = [
            {"offer_id": s["offer_id"], "rank": n + 1, "total": s["total"], "justification": s["justification"],
             "unknowns": s.get("unknowns", []), **{k: self.postings[s["offer_id"]].get(k, "")
                                                  for k in ("title", "company", "location", "url", "salary")}}
            for n, s in enumerate(selected)
        ]
        return self.digest

    # -- application ---------------------------------------------------------------

    def prepare(self, offer_id: str) -> dict:
        """Company brief, three CV versions, critic check. Returns the application for review."""
        if not self.master_cv_validated:
            raise PipelineError("Validate the master CV before preparing an application.")
        if offer_id not in self.postings or not any(d["offer_id"] == offer_id for d in self.digest):
            raise PipelineError("Select an offer from the search results first.")
        master_cv = self.master_cv
        posting, criteria = self.postings[offer_id], asdict(self.criteria)

        self._guard([posting])
        brief = self.backend.investigate([posting])[0]
        self._guard([master_cv, posting, brief, criteria])
        application = self.backend.write(master_cv, posting, brief, criteria)
        self._guard(application)
        checked = self.backend.critique(master_cv, posting, application)
        self._guard(checked)
        reviews = checked.get("critic", {})
        if not isinstance(reviews, dict) or set(reviews) != set(LABELS) or any(
            not isinstance(reviews[label], dict) or reviews[label].get("verdict") not in
            ("OK", "CORRECTIONS", "ESCALATE") for label in LABELS
        ):
            raise PipelineError("All three CV versions require a Critic review.")
        application = {**checked["application"], "critic": checked["critic"], "brief": brief}
        self.applications[offer_id] = application

        row = next((d for d in self.digest if d["offer_id"] == offer_id), {})
        self.tracker.upsert(offer_id, title=posting["title"], company=posting["company"], url=posting["url"],
                            score=row.get("total", ""), status="prepared")
        return application

    def choose(self, offer_id: str, label: str, *, confirmed: bool, override: bool = False) -> dict:
        """Apply the review gate, record the choice, return the texts for the user to send himself."""
        if not self.vault.has_consent(CONSENT_SCOPE):
            raise ConsentRequired("Explicit CV consent is required.")
        application = self.applications.get(offer_id)
        if not application:
            raise PipelineError("Prepare this offer first.")
        validate_choice(application, label, confirmed=confirmed, override=override)
        self.tracker.upsert(offer_id, status="chosen", cv_version=label + (" (override)" if override else ""))
        return {
            "cv": self.anonymizer.restore(application["versions"][label]["cv"]),
            "cover_message": self.anonymizer.restore(application.get("cover_message", "")),
            "questions_for_user": application.get("questions_for_user", []),
        }

    def mark_applied(self, offer_id: str, on: date | None = None) -> dict:
        """The USER reports that he sent the application; this tool never sends anything."""
        return self.tracker.mark_applied(offer_id, on)
