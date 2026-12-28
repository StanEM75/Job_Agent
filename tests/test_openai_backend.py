"""Offline backend tests with real SDK agent definitions and fake model responses."""

import json
from types import SimpleNamespace

import pytest
from agents import Agent, Model, ModelResponse, Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

from app.backends import DEMO_CV, DEMO_POSTINGS, BackendError, FakeBackend
from app.openai_backend import OpenAIBackend
from tools.privacy.pii_check import PIIDetected

POSTING = DEMO_POSTINGS[0]
CRITERIA = {"locations": ["Lyon"], "dealbreakers": []}


@pytest.fixture
def backend(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-api-key")
    return OpenAIBackend("English", known_identity=["Jane Doe"])


def result(data):
    return SimpleNamespace(final_output=json.dumps(data), interruptions=[], checkpoint_reason=None)


def completed(phase, **results):
    return result({"phase": phase, "status": "done", "results": results, "to_decide": []})


def score():
    return FakeBackend().evaluate(DEMO_CV, CRITERIA, [POSTING])[0]


def application():
    return FakeBackend().write(DEMO_CV, POSTING, {}, CRITERIA)


def review(label, iteration, verdict="OK"):
    corrections = [] if verdict == "OK" else [{
        "severity": "blocking", "check": 1, "quote": "claim",
        "problem": "unsupported claim", "suggested_fix": "remove claim",
    }]
    return {"offer_id": POSTING["id"], "version": label, "iteration": iteration,
            "verdict": verdict, "corrections": corrections, "doubts_for_user": []}


def test_key_required_without_contacting_api(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(BackendError, match="OPENAI_API_KEY"):
        OpenAIBackend()


def test_evaluate_uses_phase_coordinator_and_disables_tracing(backend, monkeypatch):
    def run(agent, text, *, run_config, max_turns):
        assert {tool.name for tool in agent.tools} == {"evaluator"}
        assert agent.model_settings.tool_choice == "required"
        assert "Phase: evaluate" in text and "validated by the user" in text
        assert run_config.tracing_disabled and not run_config.trace_include_sensitive_data
        assert run_config.model_settings.store is False and max_turns > 0
        assert run_config.call_model_input_filter
        return completed("evaluate", scores=[score()])

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    assert backend.evaluate(DEMO_CV, CRITERIA, [POSTING]) == [score()]


@pytest.mark.parametrize("data", [
    {"phase": "sort", "status": "done", "results": {}},
    {"phase": "evaluate", "status": "blocked", "results": {}},
    {"phase": "evaluate", "status": "done", "results": {"scores": []}},
    {"phase": "evaluate", "status": "done", "results": {"scores": [{"offer_id": "unexpected"}]}},
])
def test_bad_phase_outputs_fail_closed(backend, monkeypatch, data):
    monkeypatch.setattr("app.openai_backend.Runner.run_sync", lambda *a, **k: result(data))
    with pytest.raises(BackendError):
        backend.evaluate(DEMO_CV, CRITERIA, [POSTING])


def test_rejects_bad_scores(backend, monkeypatch):
    row = score()
    row["scores"]["skills"] = 100
    monkeypatch.setattr("app.openai_backend.Runner.run_sync", lambda *a, **k: completed("evaluate", scores=[row]))
    with pytest.raises(BackendError, match="invalid score"):
        backend.evaluate(DEMO_CV, CRITERIA, [POSTING])


def test_sort_rejects_unknown_offer(backend, monkeypatch):
    monkeypatch.setattr("app.openai_backend.Runner.run_sync", lambda *a, **k: completed(
        "sort", selected=[{"id": "not-in-input", "rank": 1}], dropped=[], borderline=[]))
    with pytest.raises(BackendError):
        backend.sort([score()], 1)


def test_investigation_without_cv(backend, monkeypatch):
    brief = FakeBackend().investigate([POSTING])[0]
    for line in brief["brief"].values():
        line["text"] = "not found"

    def run(agent, text, **kwargs):
        assert {tool.name for tool in agent.tools} == {"investigator"}
        assert "master_cv" not in text
        return completed("investigate", briefs=[brief])

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    assert backend.investigate([POSTING]) == [brief]


def test_write_returns_exact_versions(backend, monkeypatch):
    app = application()
    monkeypatch.setattr("app.openai_backend.Runner.run_sync", lambda *a, **k: completed("write", application=app))
    assert backend.write(DEMO_CV, POSTING, {}, CRITERIA) == app


def test_pii_blocks_before_sdk_call(backend, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("SDK called with identifiers")

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", unexpected)
    with pytest.raises(PIIDetected):
        backend.evaluate("Jane Doe", CRITERIA, [POSTING])


def test_rejects_pii_in_output(backend, monkeypatch):
    row = score()
    row["justification"] = "Jane Doe"
    monkeypatch.setattr("app.openai_backend.Runner.run_sync", lambda *a, **k: completed("evaluate", scores=[row]))
    with pytest.raises(PIIDetected):
        backend.evaluate(DEMO_CV, CRITERIA, [POSTING])


def test_error_message_never_contains_provider_payload(backend, monkeypatch):
    def run(*a, **k):
        raise RuntimeError("private@example.io")

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    with pytest.raises(BackendError) as error:
        backend.evaluate(DEMO_CV, CRITERIA, [POSTING])
    assert "private@example.io" not in str(error.value)


def test_review_loop_caps_calls_and_escalates(backend, monkeypatch):
    calls = []

    def run(agent, text, **kwargs):
        payload = json.loads(text.split("\n", 2)[2])
        calls.append((agent.name, payload))
        if agent.name == "Critic":
            return result(review(payload["version"], payload["iteration"],
                                 "CORRECTIONS" if payload["version"] == "C" else "OK"))
        assert agent.name == "Writer" and set(payload["corrections_by_version"]) == {"C"}
        return result(payload["application"])

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    checked = backend.critique(DEMO_CV, POSTING, application())
    assert checked["critic"]["C"]["verdict"] == "ESCALATE"
    assert checked["critic"]["A"]["verdict"] == "OK"
    assert sum(name == "Critic" for name, _ in calls) == 9
    assert sum(name == "Writer" for name, _ in calls) == 2


def test_review_stops_when_all_versions_ok(backend, monkeypatch):
    calls = []

    def run(agent, text, **kwargs):
        payload = json.loads(text.split("\n", 2)[2])
        calls.append(agent.name)
        return result(review(payload["version"], payload["iteration"]))

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    assert backend.critique(DEMO_CV, POSTING, application())["critic"]["B"]["verdict"] == "OK"
    assert calls == ["Critic"] * 3


class ScriptedModel(Model):
    """Use the actual SDK runner, but never perform a network request."""

    def __init__(self, outputs):
        self.outputs = iter(outputs)
        self.calls = 0

    async def get_response(self, *args, **kwargs):
        self.calls += 1
        return ModelResponse(output=[next(self.outputs)], usage=Usage(), response_id=None)

    async def stream_response(self, *args, **kwargs):
        raise AssertionError("Unexpected streaming")
        yield


def message(text):
    return ResponseOutputMessage(id="msg_test", role="assistant", status="completed", type="message",
                                 content=[ResponseOutputText(type="output_text", text=text, annotations=[])])


def test_nested_agent_input_is_guarded_with_actual_sdk(backend, monkeypatch):
    # The outer model tries to delegate a real identifier. The inner model
    # must never run, and the outer phase must not publish a result.
    for key in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    child_model = ScriptedModel([message("{}")])
    child = Agent(name="Evaluator", model=child_model)
    arguments = json.dumps({"input": "Jane Doe"})
    call = ResponseFunctionToolCall(name="evaluator", arguments=arguments,
                                    call_id="call_test", type="function_call")
    manager_model = ScriptedModel([call, message(json.dumps({"phase": "evaluate", "status": "done", "results": {}}))])
    manager = Agent(name="Coordinator", model=manager_model,
                    tools=[child.as_tool(tool_name="evaluator", tool_description="Evaluate")])
    monkeypatch.setattr("app.openai_backend.build_coordinator", lambda phase: manager)
    with pytest.raises(PIIDetected):
        backend.evaluate(DEMO_CV, CRITERIA, [POSTING])
    assert manager_model.calls == 1
    assert child_model.calls == 0


def test_real_sdk_runs_nested_agent_without_network(backend, monkeypatch):
    for key in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    row = score()
    child_model = ScriptedModel([message(json.dumps(row))])
    child = Agent(name="Evaluator", model=child_model)
    call = ResponseFunctionToolCall(name="evaluator", arguments=json.dumps({"input": "Evaluate anonymized CV"}),
                                    call_id="call_test", type="function_call")
    manager_model = ScriptedModel([call, message(json.dumps({
        "phase": "evaluate", "status": "done", "results": {"scores": [row]}
    }))])
    manager = Agent(name="Coordinator", model=manager_model,
                    tools=[child.as_tool(tool_name="evaluator", tool_description="Evaluate")])
    monkeypatch.setattr("app.openai_backend.build_coordinator", lambda phase: manager)
    assert backend.evaluate(DEMO_CV, CRITERIA, [POSTING]) == [row]
    assert manager_model.calls == 2 and child_model.calls == 1


def test_pipeline_live_end_to_end_with_mock_models(backend, monkeypatch, tmp_path):
    from app.backends import SAMPLE_RAW_CV
    from app.pipeline import Pipeline
    from tools.search.criteria import Criteria
    from tools.applications.tracker import Tracker
    from tools.privacy.vault import Vault

    def run(agent, text, **kwargs):
        header, _, payload = text.partition("\n")
        phase = header.split(": ", 1)[1]
        payload = json.loads(payload.split("\n", 2 if phase == "evaluate" else 1)[-1])
        assert "Jane Doe" not in text and "gmail.com" not in text
        fake = FakeBackend()
        if phase == "evaluate":
            return completed(phase, scores=fake.evaluate(payload["master_cv"], payload["criteria"], payload["postings"]))
        if phase == "sort":
            selected = fake.sort(payload["scored"], payload["max_applications"])["selected"]
            return completed(phase, selected=selected, dropped=[], borderline=[])
        if phase == "investigate":
            briefs = fake.investigate(payload["postings"])
            for line in briefs[0]["brief"].values():
                line["text"] = "not found"
            return completed(phase, briefs=briefs)
        if phase == "write":
            return completed(phase, application=fake.write(payload["master_cv"], payload["posting"],
                                                            payload["brief"], payload["criteria"]))
        assert phase == "critique"
        return result(review(payload["version"], payload["iteration"]))

    monkeypatch.setattr("app.openai_backend.Runner.run_sync", run)
    criteria = Criteria(roles=["Data Scientist"], seniority="senior", locations=["Lyon"], min_score=0)
    pipe = Pipeline(Vault(tmp_path / "vault", key_provider=lambda: bytes(32)), backend, criteria,
                    known_identity=["Jane Doe"], tracker=Tracker(tmp_path / "suivi.csv"),
                    collector=lambda _: [POSTING])
    pipe.ingest_cv(SAMPLE_RAW_CV, consent=True)
    pipe.validate_master_cv()
    assert pipe.search()[0]["offer_id"] == POSTING["id"]
    app = pipe.prepare(POSTING["id"])
    assert set(app["critic"]) == {"A", "B", "C"}
    assert "Jane Doe" not in str(app)
    assert "Jane Doe" in pipe.choose(POSTING["id"], "A", confirmed=True)["cv"]
