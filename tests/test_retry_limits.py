"""Exercise the UI/CLI settings through real workflow loops with scripted decisions."""

import io
import json
from itertools import islice
from unittest.mock import Mock

import pytest

from feedback_agent.agent import FeedbackLoopAgent
from feedback_agent.bounds import attempt_numbers
from feedback_agent.compaction import _generate_compacted_memory
from feedback_agent.config import config_from_dict
from feedback_agent.conversation import Turn
from feedback_agent.llm import ModelRequestRetrier
from feedback_agent.protocol import HARNESS_PROTOCOL_ERROR_STATUS, VALIDATED_FEEDBACK_DECISION_MARKER
from paranoid_ai.runtime import configure, model_settings
from test_feedback_agent import ScriptedClient, base_analysis
from test_workspace import task


UNLIMITED = dict.fromkeys((
    "retries", "analysis_attempts", "requirements_attempts", "plan_attempts",
    "repairs", "pushbacks", "compromises", "final_reviews", "request_attempts",
    "repeat_limit", "compaction_retries",
))


def harness(tmp_path, **settings):
    data = task(mode="harness", **(UNLIMITED | settings))
    saved = model_settings(data)
    config = configure(task(mode="harness") | json.loads(json.dumps(saved)), "http://local")["config"]
    config["runtime"].update(workspace=str(tmp_path), print_transcript=False)
    return FeedbackLoopAgent(
        config_from_dict(config, tmp_path),
        implementation_client=ScriptedClient(), feedback_client=ScriptedClient(),
    )


@pytest.mark.parametrize("changes", [
    {"retries": 0}, {"repairs": False}, {"request_attempts": ""},
    {"plan_attempts": 1.5}, {"pushbacks": 0, "compromises": 0},
    {"compaction_retries": -1},
])
def test_invalid_values_never_become_unlimited(changes):
    with pytest.raises(ValueError):
        model_settings(task(**changes))


def test_unlimited_approaches_stop_on_a_verified_result(tmp_path):
    agent = harness(tmp_path)
    cfg = agent.config
    assert cfg.loop.max_approach_reattempts is None
    assert list(islice(attempt_numbers(None), 3)) == [1, 2, 3]
    assert list(attempt_numbers(0)) == []
    assert all(getattr(cfg.phases, k).max_iterations is None for k in vars(cfg.phases))
    assert all(v is None for v in vars(cfg.review_policy).values())
    assert cfg.resolution_policy.max_same_error_repeats is None
    agent.discovery.web_research_phase = Mock(return_value={})
    agent.discovery._analyse = Mock(side_effect=[base_analysis() for _ in range(4)])
    passed = {"status": "resolved", "summary": "verified"}
    rework = {"status": "needs_rework", "summary": "check the assumption"}
    agent.discovery.analysis_review = Mock(side_effect=[rework, rework, passed, passed])
    agent.planning.requirements_refinement_phase = Mock(return_value=passed)
    agent.planning.plan_validation_phase = Mock(return_value=passed)
    step = {"id": "S1", "title": "Check"}
    agent.planning.next_pending_step = Mock(side_effect=[step, None, step, None])
    agent.implementation.implementation_loop_for_step = Mock(return_value={
        "step_id": "S1", "status": "resolved", "attempts": [],
    })
    agent.completion.final_project_review = Mock(side_effect=[rework, rework, passed, passed])
    agent.completion.final_correction_pass = Mock(return_value={})
    agent.feedback_client.responses = [
        json.dumps(dict(decision=decision, summary="assessment", recommended_next_approach=next_step,
                        evidence_reviewed=ids))
        for decision, next_step, ids in [
            ("retry_with_new_approach", "check alternative", ["a1:final_review:summary"]),
            ("keep_result", "", ["a1:step_result:0", "a2:final_review:summary"]),
        ]
    ]
    summary = agent.run()
    assert summary["final_status"] == "resolved" and len(summary["approach_history"]) == 2
    assert agent.completion.final_correction_pass.call_count == 2
    assert agent.discovery.analysis_review.call_count == 4
    assert len(agent.feedback_client.calls) == 2
    assert '"remaining_approach_attempts": "unlimited"' in agent.feedback_client.calls[0]["messages"][-1]["content"]


def test_blocked_retry_can_reference_previous_work_without_relabelling_it(tmp_path):
    agent = harness(tmp_path)
    agent.initialize()
    agent.feedback_client.responses = [
        json.dumps(dict(decision="retry_with_new_approach", recommended_next_approach="Inspect source",
                        summary="Check alternatives", evidence_reviewed=["a1:step_result:0"])),
        json.dumps(dict(decision="stop_unresolved", summary="Source missing",
                        evidence_reviewed=["a1:step_result:0", "a2:analysis_phase:summary"])),
    ]
    agent.completion.approach_review_phase(1, [{"step_id": "S1", "status": "resolved"}], {"status": "resolved"})
    agent.conversation.replace_with_memory("Previous work checked.", keep_recent_turns=0)
    blocker = {"step_id": "analysis_phase", "status": "cannot_resolve", "phase_result": {
        "iterations": [{"review": {"summary": "Source missing", "required_changes": ["Locate source"]}}],
    }}
    review = agent.completion.approach_review_phase(2, [blocker], {"status": "cannot_resolve"})
    assert review["evidence_reviewed"] == ["a1:step_result:0", "a2:analysis_phase:summary"]
    assert len(agent.feedback_client.calls) == 2
    prompt = agent.feedback_client.calls[-1]["messages"][-1]["content"]
    assert "Locate source" in prompt
    for stale in ("step_result:", "plan:summary", "requirements:summary", "final_review:"):
        assert stale not in prompt


@pytest.mark.parametrize("bad_ids", [
    ["a1:step_result:0"],  # Historical evidence alone cannot justify the new decision.
    ["a2:final_review:status", "a1:step_result:1"],  # This step never ran.
    ["a2:final_review:status", "a3:final_review:status"],
])
def test_review_repairs_only_from_issued_ids_and_requires_current_evidence(tmp_path, bad_ids):
    agent = harness(tmp_path)
    agent.initialize()

    def answer(ids):
        return json.dumps(dict(decision="keep_result", summary="Verified", evidence_reviewed=ids))

    agent.feedback_client.responses = [answer(["a1:step_result:0"]), answer(bad_ids), answer(["a2:final_review:status"])]
    agent.completion.approach_review_phase(1, [{"step_id": "S1", "status": "resolved"}], {"status": "resolved"})
    review = agent.completion.approach_review_phase(2, [{"step_id": "S2", "status": "resolved"}], {"status": "resolved"})
    assert review["evidence_reviewed"] == ["a2:final_review:status"]
    repair = agent.feedback_client.calls[-1]["messages"][-1]["content"]
    assert "APPROACH_REVIEW_CONTEXT_REPAIR" in repair
    assert bad_ids[-1] not in repair


def test_invalid_citations_never_receive_a_validation_receipt_even_on_repair(tmp_path):
    agent = harness(tmp_path)
    agent.initialize()
    agent.feedback_client.responses = [json.dumps({
        "decision": "keep_result", "summary": "Looks good",
        "evidence_reviewed": ["a1:step_result:0", "a1:final_review:verification_evidence:7"],
    })] * 2
    review = agent.completion.approach_review_phase(
        1, [{"step_id": "S1", "status": "resolved"}], {"status": "resolved"},
    )
    assert len(agent.feedback_client.calls) == 2
    assert review["decision"] == "stop_unresolved"
    assert review["status"] == HARNESS_PROTOCOL_ERROR_STATUS
    assert not any(turn.content.startswith(VALIDATED_FEEDBACK_DECISION_MARKER) for turn in agent.conversation.turns)


def test_unlimited_preparation_respects_a_blocker(tmp_path):
    agent = harness(tmp_path)
    agent.initialize()
    blocked = {"status": "cannot_resolve", "summary": "source unavailable"}
    agent.discovery._analyse = Mock(return_value=base_analysis())
    agent.discovery.analysis_review = Mock(side_effect=[blocked])
    assert agent.discovery.analysis_phase()["status"] == "cannot_resolve"
    agent.response_repair.extract_json_or_retry = Mock(return_value={"plan": []})
    agent.planning.requirements_review = Mock(side_effect=[blocked])
    assert agent.planning.requirements_refinement_phase()["status"] == "cannot_resolve"
    agent.planning.plan_validation_review = Mock(side_effect=[blocked])
    assert agent.planning.plan_validation_phase()["status"] == "cannot_resolve"


@pytest.mark.parametrize("strict,compromise,attempts,expected", [
    (None, 0, None, 10), (1, None, None, 10), (None, 3, 2, 2), (0, 3, None, 3),
])
def test_step_ends_at_the_first_finite_limit_or_decision(tmp_path, strict, compromise, attempts, expected):
    agent = harness(tmp_path, pushbacks=strict, compromises=compromise, repairs=attempts)
    agent.initialize()
    step = dict(id="S1", title="step", status="pending", validation_commands=[])
    agent.plan_steps = [step]
    agent.implementation.implementation_pass = Mock(return_value={})
    again = dict(status="needs_rework", summary="retry", deterministic_evidence_findings=["not ready"])
    review = agent.step_review.step_review_pass = Mock(side_effect=[again] * 9 + [dict(status="resolved")])
    result = agent.implementation.implementation_loop_for_step(step)
    assert review.call_count == expected
    assert (result["status"] == "resolved") == (expected == 10)
    assert review.call_args.args[-1] == ("hard_pushback" if strict is None else "compromise")


def test_unlimited_transport_and_summary_stop_on_success_without_growing_the_prompt(tmp_path):
    cfg = harness(tmp_path).config
    operation = Mock(side_effect=[TimeoutError()] * 4 + ["ok"])
    retrier = ModelRequestRetrier(attempts=cfg.implementation_model.retry_attempts, sleep_seconds=0, stream=io.StringIO())
    assert retrier.run(operation) == "ok"
    client = Mock()
    client.last_response_finish_reason = "stop"
    client.last_response_usage = {}
    client.chat_for_compaction.side_effect = [
        "bad", "bad", "bad", "PIVOTAL HISTORY\n- Validation found a missing input. Use the updated fixture for the next test.",
    ]
    result = _generate_compacted_memory(
        [Turn("user", "request")], previous_memory="", prompt="summarise",
        cfg=cfg.context_compaction, client=client, summary_max_tokens=512,
    )
    assert result["method"] == "model-repaired"
    assert [len(call.args[0]) for call in client.chat_for_compaction.call_args_list] == [1, 3, 3, 3]
