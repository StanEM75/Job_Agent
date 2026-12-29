import pytest

from app.backends import DEMO_POSTINGS, SAMPLE_RAW_CV, FakeBackend
from app.pipeline import Pipeline, PipelineError
from tools.search.criteria import Criteria
from tools.applications.review_gate import ReviewError
from tools.applications.tracker import Tracker
from tools.privacy.vault import ConsentRequired, Vault

NAME = ["Jane Doe"]


def criteria(**kw):
    base = dict(roles=["Data Scientist"], seniority="senior", locations=["Lyon"], min_score=40,
                dealbreakers=["on-call duty"])
    return Criteria(**{**base, **kw})


@pytest.fixture
def pipe(tmp_path):
    vault = Vault(tmp_path / "vault", key_provider=lambda: bytes(range(32)))
    return Pipeline(vault, FakeBackend(), criteria(), known_identity=NAME,
                    tracker=Tracker(tmp_path / "suivi.csv"), collector=lambda c: DEMO_POSTINGS)


@pytest.fixture
def ready(pipe):
    pipe.ingest_cv(SAMPLE_RAW_CV, consent=True)
    pipe.validate_master_cv()
    return pipe


# ------------------------------------------------------------------ CV / consent

def test_no_consent_no_parsing_and_nothing_stored(pipe):
    with pytest.raises(ConsentRequired):
        pipe.ingest_cv(SAMPLE_RAW_CV, consent=False)
    assert pipe.vault.list() == []


def test_name_is_required_for_anonymization(tmp_path):
    p = Pipeline(Vault(tmp_path / "v", key_provider=lambda: bytes(32)), FakeBackend(), criteria(), known_identity=[],
                 tracker=Tracker(tmp_path / "s.csv"))
    with pytest.raises(PipelineError):
        p.ingest_cv(SAMPLE_RAW_CV, consent=True)


def test_ingest_anonymizes_and_stores_encrypted(pipe):
    anonymized = pipe.ingest_cv(SAMPLE_RAW_CV, consent=True)
    assert "Jane" not in anonymized and "gmail" not in anonymized and "[NAME]" in anonymized
    kinds = sorted(i.kind for i in pipe.vault.list())
    assert kinds == ["cv", "identity_map", "master_cv"]
    for f in pipe.vault.dir.glob("*.enc"):
        assert b"Jane" not in f.read_bytes()


def test_scoring_requires_validated_master_cv(pipe):
    pipe.ingest_cv(SAMPLE_RAW_CV, consent=True)
    with pytest.raises(PipelineError):
        pipe.search()


# ------------------------------------------------------------------------ search

def test_search_applies_hard_filters_and_ranks(ready):
    digest = ready.search()
    ids = [d["offer_id"] for d in digest]
    assert "demo:3" not in ids                       # dealbreaker: on-call duty
    assert all(d["total"] >= 40 for d in digest)
    assert [d["total"] for d in digest] == sorted((d["total"] for d in digest), reverse=True)
    assert any(e["id"] == "demo:3" and "dealbreaker" in e["reason"] for e in ready.eliminated)


def test_every_elimination_has_a_reason(ready):
    ready.search()
    assert ready.eliminated and all(e["reason"] for e in ready.eliminated)


def test_top_n_is_respected(tmp_path):
    p = Pipeline(Vault(tmp_path / "v", key_provider=lambda: bytes(range(32))), FakeBackend(),
                 criteria(max_dossiers=1, min_score=0, dealbreakers=[]), known_identity=NAME,
                 tracker=Tracker(tmp_path / "s.csv"), collector=lambda c: DEMO_POSTINGS)
    p.ingest_cv(SAMPLE_RAW_CV, consent=True)
    p.validate_master_cv()
    assert len(p.search()) == 1


def test_excluded_employer_is_eliminated_by_code(tmp_path):
    p = Pipeline(Vault(tmp_path / "v", key_provider=lambda: bytes(range(32))), FakeBackend(),
                 criteria(excluded_employers=["northwind"], dealbreakers=[]), known_identity=NAME,
                 tracker=Tracker(tmp_path / "s.csv"), collector=lambda c: DEMO_POSTINGS)
    p.ingest_cv(SAMPLE_RAW_CV, consent=True)
    p.validate_master_cv()
    p.search()
    assert any(e["id"] == "demo:1" and e["reason"] == "excluded employer" for e in p.eliminated)


def test_sorter_cannot_reintroduce_an_eliminated_offer(ready):
    class Cheating(FakeBackend):
        def sort(self, scored, n):
            return {"selected": [{"id": "demo:3", "rank": 1, "note": "sneaky"}] +
                                [{"id": s["offer_id"], "rank": 2} for s in scored], "dropped": []}

    ready.backend = Cheating()
    assert "demo:3" not in [d["offer_id"] for d in ready.search()]


def test_backend_never_receives_identifiers(ready):
    seen = []

    class Spy(FakeBackend):
        def evaluate(self, master_cv, criteria, postings):
            seen.append((master_cv, postings))
            return super().evaluate(master_cv, criteria, postings)

    ready.backend = Spy()
    ready.search()
    text = str(seen)
    assert "Jane" not in text and "gmail" not in text and "06 00" not in text


def test_third_party_contacts_in_postings_are_redacted(ready):
    postings = [{**DEMO_POSTINGS[0], "description": DEMO_POSTINGS[0]["description"] + " Contact: hr.person@gmail.com"}]
    ready.collector = lambda c: postings
    ready.search()
    assert "gmail" not in ready.postings["demo:1"]["description"]


def test_payload_with_identity_is_blocked_before_leaving(ready):
    from tools.privacy.pii_check import PIIDetected

    leaked = [{**DEMO_POSTINGS[0], "company": "Jane Doe Consulting"}]
    ready.collector = lambda c: leaked
    with pytest.raises(PIIDetected):
        ready.search()


# ------------------------------------------------------- prepare / choose / track

def test_prepare_produces_three_versions_with_change_tables(ready):
    ready.search()
    app = ready.prepare("demo:1")
    assert set(app["versions"]) == {"A", "B", "C"} and all("changes" in v for v in app.values() if isinstance(v, dict) and "cv" in v)
    assert ready.tracker.rows()[0]["status"] == "prepared"


def test_demo_posting_asking_for_unlisted_tech_raises_a_watch_point(ready):
    ready.search()
    app = ready.prepare("demo:2")
    assert any("kubernetes" in w.lower() for w in app["watch_points"])


def test_choice_requires_confirmation(ready):
    ready.search()
    ready.prepare("demo:1")
    with pytest.raises(ReviewError):
        ready.choose("demo:1", "A", confirmed=False)


def test_blocked_version_needs_override(ready):
    ready.search()
    ready.prepare("demo:1")
    with pytest.raises(ReviewError):
        ready.choose("demo:1", "C", confirmed=True)
    out = ready.choose("demo:1", "C", confirmed=True, override=True)
    assert ready.tracker.rows()[0]["cv_version"] == "C (override)" and out["cv"]


def test_choose_restores_identity_locally_only(ready):
    ready.search()
    app = ready.prepare("demo:1")
    assert "Jane" not in str(app)                      # what the agents produced is anonymous
    out = ready.choose("demo:1", "A", confirmed=True)
    assert "Jane Doe" in out["cv"] and "jane.doe.demo@gmail.com" in out["cv"]
    assert "Jane Doe" in out["cover_message"]


def test_choose_before_prepare_fails(ready):
    ready.search()
    with pytest.raises(PipelineError):
        ready.choose("demo:1", "A", confirmed=True)


def test_mark_applied_schedules_follow_up(ready):
    from datetime import date

    ready.search()
    ready.prepare("demo:1")
    ready.choose("demo:1", "A", confirmed=True)
    row = ready.mark_applied("demo:1", date(2026, 12, 11))
    assert row["status"] == "applied" and row["follow_up_on"] == "2026-12-18"


def test_pipeline_has_no_sending_capability():
    import inspect

    import app.backends as b
    import app.pipeline as p

    src = inspect.getsource(p) + inspect.getsource(b)
    assert not any(w in src for w in ("smtplib", "sendmail", "send_email", "click"))


def test_prepare_refuses_filtered_offer(ready):
    ready.search()
    with pytest.raises(PipelineError, match="Select an offer"):
        ready.prepare("demo:3")


def test_revoked_consent_blocks_before_backend(ready):
    ready.vault.record_consent("cv_parsing", granted=False)
    with pytest.raises(ConsentRequired):
        ready.search()


def test_critic_output_with_identity_is_blocked(ready):
    from tools.privacy.pii_check import PIIDetected

    class Leaking(FakeBackend):
        def critique(self, master_cv, posting, application):
            out = super().critique(master_cv, posting, application)
            out["critic"]["A"]["doubts_for_user"] = ["Jane Doe"]
            return out

    ready.backend = Leaking()
    ready.search()
    with pytest.raises(PIIDetected):
        ready.prepare("demo:1")
    assert not ready.applications


def test_missing_critic_review_blocks_application(ready):
    class MissingReview(FakeBackend):
        def critique(self, master_cv, posting, application):
            return {"application": application, "critic": {}}

    ready.backend = MissingReview()
    ready.search()
    with pytest.raises(PipelineError, match="Critic review"):
        ready.prepare("demo:1")
    assert not ready.applications


def test_collection_report_preserved_before_scoring(ready):
    from src.jobs_postings_collection.base import Posting
    from src.jobs_postings_collection.collect import CollectionResult

    raw = DEMO_POSTINGS[0]
    posting = Posting(id=raw["id"], title=raw["title"], company=raw["company"],
                      location=raw["location"], url=raw["url"], date_posted=None,
                      description=raw["description"], source="demo")
    dropped = [{"id": "duplicate:1", "reason": "duplicate"}]
    ready.collector = lambda c: CollectionResult(
        [posting], dropped, {"france_travail": "ok", "adzuna": "rate_limited"})
    assert ready.search()
    assert ready.collection_sources == {"france_travail": "ok", "adzuna": "rate_limited"}
    assert dropped[0] in ready.eliminated


def test_empty_collection_does_not_call_agents(ready):
    from src.jobs_postings_collection.collect import CollectionResult

    class NoCalls:
        def evaluate(self, *_a):
            pytest.fail("No agent call on empty collection")

    ready.backend = NoCalls()
    ready.collector = lambda c: CollectionResult(
        [], [{"id": "old:1", "reason": "older than 30 days"}], {"adzuna": "ok"})
    assert ready.search() == []
    assert ready.collection_sources == {"adzuna": "ok"}
    assert ready.eliminated == [{"id": "old:1", "reason": "older than 30 days"}]
    assert ready.search(postings=[]) == []
    assert ready.collection_sources == {}
    assert ready.eliminated == []
