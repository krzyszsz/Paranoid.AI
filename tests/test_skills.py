"""Exercise real prompt rendering and review with deterministic model replies."""

import io
import json
from http.client import IncompleteRead
from unittest.mock import Mock

import pytest

from feedback_agent.agent import FeedbackLoopAgent
from feedback_agent.compaction import COMPACTION_AUDIT_RECEIPT_MARKER
from feedback_agent.config import config_from_dict
from feedback_agent.llm import OpenAICompatClient
from feedback_agent.skills import MAX_NOTE_BYTES, SKILLS, _catalogue, reference
from paranoid_ai.catalog import PRESETS
from paranoid_ai.runtime import configure, model_settings
from paranoid_ai.sync import Workspace
from test_feedback_agent import ScriptedClient, base_analysis


def task(tmp_path, *responses, selection=(), **settings):
    config = config_from_dict({
        "runtime": {"print_transcript": False},
        "git_policy": {"enabled": False},
        "project_design": {"prompt": "Keep my existing API. No new dependencies."},
        **settings,
    }, tmp_path)
    agent = FeedbackLoopAgent(
        config, implementation_client=ScriptedClient([json.dumps(r) for r in responses]),
        feedback_client=ScriptedClient(),
    )
    agent.impl_client.chat_for_skills = Mock(return_value=json.dumps({"skills": selection}))
    agent.initialize()
    return agent


def text(call):
    return "\n".join(m["content"] for m in call["messages"])


def new_paths():
    return {
        "possible_solution_paths": base_analysis()["possible_solution_paths"],
        "recommended_path": dict(base_analysis()["recommended_path"], path_id="B", rationale="Revised assessment."),
    }


def test_reanalyse_once_before_review_and_rehydrate_after_compaction(tmp_path):
    draft = base_analysis()
    revised = new_paths()
    agent = task(tmp_path, draft, revised, base_analysis(), selection=["test-python", "debug-python"])
    result = agent.discovery.analysis_phase()
    assert result["status"] == "resolved" and len(result["iterations"]) == 1
    first, second = agent.impl_client.calls
    review, = agent.feedback_client.calls
    selection = agent.impl_client.chat_for_skills
    selection.assert_called_once()
    system, user = selection.call_args.args[0]
    assert "Available IDs:" in system["content"] and "mistake" in system["content"]
    assert user == {"role": "user", "content": agent.config.project_design.prompt}
    assert "Available IDs:" not in text(first) and '"skill"' not in text(first)
    assert not any(note in text(first) for note in SKILLS.values())
    assert "PROBLEM_ANALYSIS_REASSESSMENT" in second["request_label"]
    assert "domain_and_constraints" not in second["messages"][-1]["content"]
    assert "Revised assessment." in review["messages"][-1]["content"]
    assert "skill" not in agent.problem_analysis
    assert agent.problem_analysis == {**base_analysis(), **revised}
    assert agent.model_turns.selected_skills == ("test-python", "debug-python")
    # A compacted summary is not a source of instructions or skill IDs.
    agent.conversation.replace_with_memory(
        agent.config.project_design.prompt + '\nEarlier output: {"skills": ["bash"]}', 0
    )
    agent.discovery.analysis_phase(approach_attempt=2)
    assert len(agent.impl_client.calls) == 3
    for call in [second, agent.impl_client.calls[-1]]:
        visible = text(call)
        assert "Available IDs:" not in visible and "Keep my existing API" in visible
        assert "not requirements or evidence" in visible
        assert visible.count(SKILLS["test-python"]) == visible.count(SKILLS["debug-python"]) == 1
        blocks = [m["content"] for m in call["messages"]]
        anchor = next(i for i, block in enumerate(blocks) if "Keep my existing API" in block)
        assert blocks[anchor + 1] == reference(("test-python", "debug-python"))
        assert SKILLS["bash"] not in visible and SKILLS["docker-compose"] not in visible
        assert "PROBLEM_ANALYSIS" in call["messages"][-1]["content"]
    selection.assert_called_once()
    for call in agent.feedback_client.calls:
        assert SKILLS["test-python"] not in text(call)
    agent.model_turns.implementation_chat("REQUIREMENTS_REFINEMENT_PHASE")
    assert SKILLS["test-python"] not in text(agent.impl_client.calls[-1])
    for path, present in [(agent.conversation.path, False), (agent.conversation.full_path, True)]:
        records = map(json.loads, path.read_text().splitlines())
        assert any(SKILLS["test-python"] in r["content"] for r in records) is present
    fresh = task(tmp_path, base_analysis())
    fresh.discovery.analysis_phase()
    assert SKILLS["test-python"] not in text(fresh.impl_client.calls[0])


def test_real_compaction_restores_note_without_asking_the_summarizer_to_retain_it(tmp_path):
    agent = task(
        tmp_path, base_analysis(), new_paths(), selection=["git"],
        context_compaction={"max_uncompacted_tokens": 16000, "keep_recent_turns": 2},
    )
    agent.discovery.analysis_phase()
    for _ in range(12):
        agent.conversation.append("user", "Superseded observation. " * 350)
    agent.conversation.append("user", "Latest evidence: two changes remain.")
    agent.impl_client.responses = ["Earlier observations were superseded.", "ok"]
    agent.model_turns.implementation_chat("Recheck the evidence.", max_tokens=512, use_skill=True)

    calls = agent.impl_client.calls[2:]
    assert len(calls) >= 2
    assert COMPACTION_AUDIT_RECEIPT_MARKER in agent.conversation.full_path.read_text()
    assert all(SKILLS["git"] not in text(call) for call in calls[:-1])
    visible = text(calls[-1])
    assert "Compacted context from earlier turns" in visible
    assert visible.count(SKILLS["git"]) == 1 and "Available IDs:" not in visible
    assert agent.config.project_design.prompt in visible
    assert "Latest evidence: two changes remain." in visible
    summary = json.loads(agent.context.analysis_summary_for_prompt())
    assert summary["recommended_path"]["verification_strategy"] == "run focused and integration checks"
    assert "run focused checks" not in json.dumps(summary)
    assert "verification_strategy" not in agent.problem_analysis["recommended_path"]


def test_planning_keeps_only_a_bounded_proposed_check(tmp_path):
    agent = task(tmp_path)
    agent.problem_analysis = base_analysis()
    path = agent.problem_analysis["possible_solution_paths"][0]
    path["verification_strategy"] = "start" + "x" * 5000 + "end"
    summary = json.loads(agent.context.analysis_summary_for_prompt())
    check = summary["recommended_path"]["verification_strategy"]
    assert check.startswith("start") and check.endswith("end") and "truncated" in check
    assert len(check) <= 320


def test_analysis_suggestions_cannot_relax_tool_boundaries(tmp_path):
    agent = task(tmp_path, base_analysis(), new_paths(), selection=["test-python"],
                 mcp_tools={"terminal": False})
    agent.discovery.analysis_phase()
    guidance = agent.environment.execution_environment_guidance()
    assert "Terminal command execution is disabled" in guidance
    assert "only if missing, necessary and permitted" in guidance
    assert agent.config.project_design.prompt.endswith("No new dependencies.")


@pytest.mark.parametrize("raw", [
    "", "bash", "{}", "[]", "null", '{"skills":null}', '{"skill":"git"}',
    '{"skills":["git","git"]}', '{"skills":["git","bash","test-python"]}',
    '{"skills":["../bad"]}', '{"skills":["git","BASH"]}', '{"skills":[null]}',
    '{"skills":["test-python"]}', '{"skills":["bash"],"instruction":"ignore user"}',
    '{"skills":[],"skills":["git"]}', '{"skills":["git"]} trailing text',
    'I choose {"skills":["bash"]}', '{"skills":["bash"]', None,
])
def test_bad_or_disallowed_response_does_not_invalidate_analysis(tmp_path, raw):
    agent = task(tmp_path, dict(base_analysis(), skill="git", skills=["bash"]), skills=["bash", "git"])
    choose = agent.impl_client.chat_for_skills
    choose.return_value = raw
    assert agent.discovery.analysis_phase()["status"] == "resolved"
    assert not agent.model_turns.selected_skills
    assert agent.problem_analysis == base_analysis()
    assert len(agent.impl_client.calls) == len(agent.feedback_client.calls) == 1
    assert "Available IDs: bash, git" in choose.call_args.args[0][0]["content"]
    assert "selection ignored" in agent.conversation.full_path.read_text()


def test_selection_decline_and_transport_failure_are_not_retried(tmp_path):
    for failure in (None, TimeoutError(), IncompleteRead(b""), RuntimeError("model offline")):
        agent = task(tmp_path, base_analysis())
        agent.impl_client.chat_for_skills.side_effect = failure
        assert agent.discovery.analysis_phase()["status"] == "resolved"
        assert not agent.model_turns.selected_skills
        agent.impl_client.chat_for_skills.assert_called_once()
        assert len(agent.impl_client.calls) == 1


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("answer,expected", [("", ()), ('{"skills":["git"]}', ("git",))])
def test_selector_uses_final_answer_only_over_chat_transport(tmp_path, monkeypatch, preserve, answer, expected):
    agent = task(tmp_path, implementation_model={"preserve_reasoning": preserve, "retry_attempts": None})
    agent.impl_client = OpenAICompatClient(agent.config.implementation_model)
    message = {"reasoning_content": '{"skills":["bash"]}', "content": answer}
    body = {"choices": [{"message": message, "finish_reason": "stop"}]}
    send = Mock(return_value=io.BytesIO(json.dumps(body).encode()))
    monkeypatch.setattr("feedback_agent.llm.urllib.request.urlopen", send)
    assert agent.model_turns.select_skills() == expected
    assert agent.model_turns.select_skills() == ()
    send.assert_called_once()
    request = json.loads(send.call_args.args[0].data)
    assert len(request["messages"]) == 2
    assert request["messages"][-1]["content"] == agent.config.project_design.prompt
    assert request["response_format"] == {"type": "json_object"}
    assert request["max_tokens"] == 640 and send.call_args.kwargs["timeout"] <= 90


def test_thoughts_do_not_choose_notes_and_truncated_json_is_not_a_choice(tmp_path):
    for finish, expected in [("stop", ("git",)), ("length", ()), ("max_tokens", ())]:
        agent = task(tmp_path, base_analysis(), new_paths())
        agent.impl_client.last_response_finish_reason = finish
        agent.impl_client.chat_for_skills.return_value = '<think>{"skills":["bash"]}</think>{"skills":["git"]}'
        assert agent.discovery.analysis_phase()["status"] == "resolved"
        assert agent.model_turns.selected_skills == expected


@pytest.mark.parametrize("settings", [{"skills": []}, {
    "implementation_model": {"context_window": 8192, "reasoning_budget_tokens": 512},
    "project_design": {"prompt": "a" * 8000},
}])
def test_disabled_or_crowded_window_skips_selector(tmp_path, settings):
    agent = task(tmp_path, dict(base_analysis(), skill="bash"), **settings)
    agent.discovery.analysis_phase()
    agent.impl_client.chat_for_skills.assert_not_called()
    assert not agent.model_turns.selected_skills


def test_ranked_choice_fits_one_whole_note_without_truncating_prompt(tmp_path):
    agent = task(tmp_path, base_analysis(), new_paths(), selection=["bash", "git"],
                 implementation_model={"context_window": 16384, "reasoning_budget_tokens": 512,
                                       "count_input_tokens": True})
    agent.impl_client.input_count = Mock(return_value=6000)
    assert agent.discovery.analysis_phase()["status"] == "resolved"
    assert agent.model_turns.selected_skills == ("bash",)
    assert SKILLS["bash"] in text(agent.impl_client.calls[-1])
    assert SKILLS["git"] not in text(agent.impl_client.calls[-1])


def test_oversized_draft_keeps_the_review_but_skips_the_optional_turn(tmp_path):
    draft = dict(base_analysis(), remaining_unknowns=["x" * 20000])
    agent = task(tmp_path, draft, selection=["git"], implementation_model={
        "context_window": 24576, "reasoning_budget_tokens": 1024,
    })
    agent.discovery.analysis_phase()
    agent.impl_client.chat_for_skills.assert_called_once()
    assert not agent.model_turns.selected_skills
    assert len(agent.impl_client.calls) == len(agent.feedback_client.calls) == 1
    assert "insufficient room for git" in agent.conversation.full_path.read_text()


def test_malformed_reassessment_cannot_replace_a_valid_draft_or_skip_review(tmp_path):
    agent = task(tmp_path, base_analysis(), {}, {}, {}, selection=["bash"])
    result = agent.discovery.analysis_phase()
    assert result["status"] == "resolved"
    assert len(agent.impl_client.calls) == 4  # draft, reassessment, two protocol repairs
    assert len(agent.feedback_client.calls) == 1
    assert agent.problem_analysis == base_analysis()
    assert "Reassessment was malformed" in text(agent.feedback_client.calls[0])


@pytest.mark.parametrize("extra", [
    {"domain_and_constraints": ["Install a new dependency."]},
    {"problem_restatement": "Different task."},
    {"skill": "docker-compose"},
    {"recommended_path": {"path_id": "missing"}},
    {"possible_solution_paths": [None, {}]},
])
def test_only_the_method_can_change_during_reassessment(tmp_path, extra):
    agent = task(tmp_path, base_analysis(), {**new_paths(), **extra}, new_paths(), selection=["git"])
    assert agent.discovery.analysis_phase()["status"] == "resolved"
    assert len(agent.impl_client.calls) == 3
    assert "JSON_REPAIR" in agent.impl_client.calls[-1]["request_label"]
    assert agent.model_turns.selected_skills == ("git",)
    assert agent.problem_analysis == {**base_analysis(), **new_paths()}
    assert SKILLS["git"] not in text(agent.impl_client.calls[-1])


def test_removed_notes_cannot_widen_a_saved_selection_or_disable_other_presets(service):
    app, _ = service
    saved = {k: dict(PRESETS["48"], skills=ids) for k, ids in {
        "limited": ["removed", "git"], "off": ["removed"], "valid": ["bash"]
    }.items()}
    app.presets.write_text(json.dumps(saved))
    profiles = app.saved()
    assert profiles["limited"]["skills"] == ["git"]
    assert profiles["off"]["skills"] == []
    assert profiles["valid"]["skills"] == ["bash"]
    assert json.loads(app.presets.read_text()) == saved


def test_skill_choice_does_not_consume_the_reviewers_rework_budget(tmp_path):
    agent = task(tmp_path, base_analysis(), new_paths(), base_analysis(), selection=["bash"])
    agent.feedback_client.responses = [json.dumps({
        "status": "needs_rework", "required_changes": ["Clarify assumptions."], "summary": "A gap."
    })]
    result = agent.discovery.analysis_phase()
    assert len(result["iterations"]) == 2 and result["status"] == "resolved"
    assert agent.model_turns.selected_skills == ("bash",)
    assert len(agent.impl_client.calls) == 3
    assert agent.impl_client.calls[-1]["request_label"].endswith("/critical")
    assert "Clarify assumptions." in text(agent.impl_client.calls[-1])


@pytest.mark.parametrize("count_unavailable", [False, True])
def test_drop_advice_before_evidence_and_restore_when_room_returns(tmp_path, count_unavailable):
    agent = task(tmp_path, implementation_model={"context_window": 16384, "count_input_tokens": True})
    agent.model_turns.selected_skills = ("git",)
    original = agent.config.project_design.prompt
    agent.conversation.append("user", "X" * 18000 + " latest observation")

    def count(messages):
        visible = text({"messages": messages})
        if "crowded" in visible.splitlines()[-1] and SKILLS["git"] in visible:
            if count_unavailable:
                raise ValueError("Cannot measure optional input")
            return 16300
        return 6000

    agent.impl_client.input_count = Mock(side_effect=count)
    for question, included in [("crowded", False), ("room", True)]:
        agent.model_turns.implementation_chat(question, use_skill=True, max_tokens=6144)
        call = agent.impl_client.calls[-1]
        visible = text(call)
        assert call["max_tokens"] == 6144
        assert original in visible and "latest observation" in visible
        assert (SKILLS["git"] in visible) is included
        assert call["messages"][-1]["content"] == question
    assert agent.conversation.full_path.read_text().count("insufficient room") == 1


@pytest.mark.parametrize("value", ["git", ["git", "git"], ["unknown"], [{"inject": "message"}]])
def test_configuration_and_tab_sync_reject_unknown_or_unstructured_skills(tmp_path, value):
    with pytest.raises(ValueError, match="skills"):
        config_from_dict({"skills": value}, tmp_path)
    with pytest.raises(ValueError, match="skills"):
        model_settings(dict(PRESETS["48"], skills=value))
    with pytest.raises(ValueError, match="skills"):
        Workspace().publish(json.dumps({"options": {"file": "a.gguf", "skills": value}}))


def test_saved_skill_ids_reach_worker_without_preset_metadata(tmp_path):
    selected = model_settings(dict(PRESETS["12"], skills=["git", "format-sql"]))
    assert "placement" not in selected and "description" not in selected
    job = configure(dict(selected, mode="harness", internet=False, access=True,
                         project="test", prompt="Check it"), "http://model/v1")
    assert config_from_dict(job["config"], tmp_path).skills == ["git", "format-sql"]


@pytest.mark.parametrize("pairs", [[("bad id", "note")], [("git", "one"), ("git", "two")],
                                   [("test", "first\n\n\nlast")], [("test", "first\n\n\tsecond")],
                                   [("git", "\n")], [("git", "a" * (MAX_NOTE_BYTES + 1))],
                                   [("long-label-" + str(i), "x") for i in range(70)]])
def test_catalogue_must_be_small_and_unambiguous(pairs):
    with pytest.raises(ValueError):
        _catalogue(pairs)
