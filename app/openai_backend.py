"""OpenAI Live backend. Local orchestration, no cloud agent IDs or sessions."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import replace

from agents import ModelSettings, RunConfig, Runner
from agents.run import CallModelData, ModelInputData

from app.backends import BackendError
from create_coordinator import build_coordinator
from create_specialists import build_specialists
from tools.privacy.pii_check import PIIDetected, assert_no_pii
from tools.applications.review_gate import LABELS
from tools.search.selection import MAX_SCORES, total_score

MAX_REVIEW_ROUNDS = 3
EVALUATION_BATCH_SIZE = 8
MAX_TURNS = 12


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _require(condition: bool, phase: str) -> None:
    if not condition:
        raise BackendError(f"Phase '{phase}': invalid or incomplete result.")


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _objects(value) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def _offer_ids(rows: list[dict], expected: list[str], phase: str) -> None:
    ids = [row.get("offer_id") for row in rows]
    _require(all(isinstance(oid, str) for oid in ids) and sorted(ids) == sorted(expected), phase)


def _validate_application(application, offer_id: str, phase: str) -> None:
    _require(isinstance(application, dict) and application.get("offer_id") == offer_id, phase)
    versions = application.get("versions")
    _require(isinstance(versions, dict) and set(versions) == set(LABELS), phase)
    for version in versions.values():
        _require(isinstance(version, dict) and isinstance(version.get("cv"), str)
                 and bool(version["cv"].strip()) and _objects(version.get("changes")), phase)
        for change in version["changes"]:
            _require(all(isinstance(change.get(k), str) for k in ("location", "before", "after", "type")), phase)
    _require(isinstance(application.get("cover_message"), str)
             and _strings(application.get("questions_for_user"))
             and _strings(application.get("watch_points")), phase)


def _validate_review(review, offer_id: str, label: str, iteration: int) -> None:
    phase = "critique"
    _require(isinstance(review, dict) and review.get("offer_id") == offer_id
             and review.get("version") == label
             and type(review.get("iteration")) is int and review["iteration"] == iteration
             and review.get("verdict") in ("OK", "CORRECTIONS", "ESCALATE")
             and _objects(review.get("corrections")) and _strings(review.get("doubts_for_user")), phase)
    for correction in review["corrections"]:
        _require(correction.get("severity") in ("blocking", "fix", "nit")
                 and all(isinstance(correction.get(k), str)
                         for k in ("quote", "problem", "suggested_fix")), phase)
    actionable = any(c["severity"] in ("blocking", "fix") for c in review["corrections"])
    _require(not (review["verdict"] == "OK" and actionable)
             and not (review["verdict"] == "CORRECTIONS" and not review["corrections"])
             and not (review["verdict"] == "ESCALATE" and iteration < MAX_REVIEW_ROUNDS), phase)


class OpenAIBackend:
    """Run isolated phases; the Pipeline is responsible for consent and review."""

    name = "LIVE (OPENAI)"

    def __init__(self, language: str = "English", *, known_identity: Iterable[str] = ()) -> None:
        if not os.environ.get("OPENAI_API_KEY", "").strip():
            raise BackendError("OpenAI Live mode needs OPENAI_API_KEY in .env.")
        self._language = language
        self._identity = tuple(n.strip() for n in known_identity if n and n.strip())
        # No model call, session, or remote provisioning at construction.

    def _guard(self, payload) -> None:
        # Check decoded fields as well as serialized tool arguments. This also
        # catches identifiers hidden by JSON escaping.
        if isinstance(payload, str):
            assert_no_pii(payload, self._identity)
            if payload.lstrip().startswith(("{", "[")):
                try:
                    decoded = json.loads(payload)
                except ValueError:
                    return
                self._guard(decoded)
        elif isinstance(payload, dict):
            for key, value in payload.items():
                self._guard(key)
                self._guard(value)
        elif isinstance(payload, (list, tuple)):
            for item in payload:
                self._guard(item)
        elif hasattr(payload, "model_dump"):
            self._guard(payload.model_dump(mode="json"))

    def _guard_model_input(self, data: CallModelData) -> ModelInputData:
        # RunConfig is inherited by agents invoked as tools. Check the actual
        # model input on every turn, including intermediate tool results.
        self._guard(data.model_data.input)
        return data.model_data

    def _run(self, agent, phase: str, payload: dict) -> dict:
        text = f"Phase: {phase}\noutput_language: {self._language}\n"
        if phase == "evaluate":
            text += "The master CV was validated by the user.\n"
        text += _json(payload)
        self._guard(payload)
        self._guard(text)
        blocked = None

        def guard_input(data: CallModelData) -> ModelInputData:
            nonlocal blocked
            if blocked is not None:
                raise blocked
            try:
                return self._guard_model_input(data)
            except PIIDetected as exc:
                # An agent-as-tool may handle a child error as a tool result.
                # Preserve the block for the outer call regardless.
                blocked = exc
                raise

        try:
            result = Runner.run_sync(
                agent, text, max_turns=MAX_TURNS,
                run_config=RunConfig(
                    tracing_disabled=True,
                    trace_include_sensitive_data=False,
                    model_settings=ModelSettings(store=False),
                    call_model_input_filter=guard_input,
                ),
            )
        except PIIDetected:
            raise
        except Exception:
            if blocked is not None:
                raise blocked from None
            # Provider/SDK errors may contain personal data or credentials.
            raise BackendError(f"Phase '{phase}': OpenAI execution failed. Check configuration and retry.") from None

        if blocked is not None:
            raise blocked from None
        if result.interruptions or result.checkpoint_reason or not isinstance(result.final_output, str):
            raise BackendError(f"Phase '{phase}': no completed result.")
        self._guard(result.final_output)
        try:
            data = json.loads(result.final_output)
        except (ValueError, TypeError):
            raise BackendError(f"Phase '{phase}': expected a JSON object.") from None
        _require(isinstance(data, dict), phase)
        # Also inspect decoded strings (e.g. escaped identifiers).
        self._guard(data)
        return data

    def _phase(self, phase: str, payload: dict) -> dict:
        coordinator = build_coordinator(phase=phase)
        # Force delegation on the first turn. The SDK resets tool_choice after
        # tool use, allowing the coordinator to return the final JSON result.
        coordinator.model_settings = replace(coordinator.model_settings, tool_choice="required")
        data = self._run(coordinator, phase, payload)
        _require(data.get("phase") == phase, phase)
        if data.get("status") != "done":
            # Never display raw model-generated reasons in exception messages.
            raise BackendError(f"Phase '{phase}': coordinator did not complete the phase.")
        _require(isinstance(data.get("results"), dict), phase)
        return data["results"]

    def evaluate(self, master_cv: str, criteria: dict, postings: list[dict]) -> list[dict]:
        out = []
        for start in range(0, len(postings), EVALUATION_BATCH_SIZE):
            batch = postings[start:start + EVALUATION_BATCH_SIZE]
            rows = self._phase("evaluate", {"master_cv": master_cv, "criteria": criteria, "postings": batch}).get("scores")
            _require(_objects(rows), "evaluate")
            _offer_ids(rows, [p["id"] for p in batch], "evaluate")
            for row in rows:
                scores = row.get("scores")
                _require(isinstance(scores, dict) and set(scores) == set(MAX_SCORES)
                         and isinstance(row.get("justification"), str)
                         and _strings(row.get("unknowns")) and _strings(row.get("dealbreakers_hit")), "evaluate")
                try:
                    total_score(scores)
                except ValueError:
                    raise BackendError("Phase 'evaluate': invalid score.") from None
            out.extend(rows)
        return out

    def sort(self, scored: list[dict], n: int) -> dict:
        if not scored:
            return {"selected": [], "dropped": [], "borderline": []}
        data = self._phase("sort", {"scored": scored, "max_applications": n})
        selected, dropped = data.get("selected"), data.get("dropped")
        _require(_objects(selected) and _objects(dropped) and _objects(data.get("borderline")), "sort")
        allowed = {row["offer_id"] for row in scored}
        ids = [item.get("id") for item in selected]
        ranks = [item.get("rank") for item in selected]
        _require(all(isinstance(oid, str) and oid in allowed for oid in ids)
                 and len(set(ids)) == len(ids) and len(ids) <= n
                 and all(type(rank) is int and rank > 0 for rank in ranks)
                 and len(set(ranks)) == len(ranks), "sort")
        _require(all(isinstance(item.get("id"), str) and item["id"] in allowed
                     and item["id"] not in ids and isinstance(item.get("reason"), str)
                     for item in dropped), "sort")
        return data

    def investigate(self, postings: list[dict]) -> list[dict]:
        briefs = []
        for posting in postings:
            rows = self._phase("investigate", {"postings": [posting]}).get("briefs")
            _require(_objects(rows), "investigate")
            _offer_ids(rows, [posting["id"]], "investigate")
            row = rows[0]
            brief = row.get("brief")
            _require(isinstance(brief, dict) and set(brief) == {"activity", "size", "recent_news", "stack", "culture"}
                     and isinstance(row.get("company"), str) and _strings(row.get("red_flags")), "investigate")
            for line in brief.values():
                _require(isinstance(line, dict) and isinstance(line.get("text"), str)
                         and (line["text"].lower() == "not found"
                              or (isinstance(line.get("source"), str) and line["source"].startswith(("https://", "http://"))
                                  and isinstance(line.get("date"), str) and bool(line["date"]))), "investigate")
            briefs.append(row)
        return briefs

    def write(self, master_cv: str, posting: dict, brief: dict, criteria: dict) -> dict:
        application = self._phase("write", {"master_cv": master_cv, "posting": posting, "brief": brief,
                                          "criteria": criteria}).get("application")
        _validate_application(application, posting["id"], "write")
        return application

    def critique(self, master_cv: str, posting: dict, application: dict) -> dict:
        """Review all versions; Python bounds the loop, not an agent prompt.

        Revising a shared cover message invalidates earlier reviews, so all
        versions are reviewed again after each revision round.
        """
        offer_id = posting["id"]
        _validate_application(application, offer_id, "critique")
        current = deepcopy(application)
        specialists = build_specialists()
        critic, writer = specialists["critic"], specialists["writer"]
        for iteration in range(1, MAX_REVIEW_ROUNDS + 1):
            reviews = {}
            for label in LABELS:
                review = self._run(critic, "critique", {
                    "master_cv": master_cv, "posting": posting,
                    "offer_id": offer_id, "version": label, "iteration": iteration,
                    "tailored_version": current["versions"][label],
                    "cover_message": current["cover_message"],
                })
                _validate_review(review, offer_id, label, iteration)
                reviews[label] = review
            corrections = {label: review["corrections"] for label, review in reviews.items()
                           if review["verdict"] != "OK"}
            if not corrections:
                return {"application": current, "critic": reviews}
            if iteration == MAX_REVIEW_ROUNDS:
                for review in reviews.values():
                    if review["verdict"] != "OK":
                        review["verdict"] = "ESCALATE"
                return {"application": current, "critic": reviews}

            revised = self._run(writer, "revise", {
                "task": "Return the entire application with only the listed corrections applied. "
                        "Keep all other versions and the cover message unchanged unless a correction requires a change.",
                "master_cv": master_cv, "posting": posting, "application": current,
                "corrections_by_version": corrections,
            })
            _validate_application(revised, offer_id, "critique")
            _require(all(revised["versions"][label] == current["versions"][label]
                         for label in LABELS if label not in corrections), "critique")
            current = revised

        raise BackendError("Phase 'critique': review did not complete.")
