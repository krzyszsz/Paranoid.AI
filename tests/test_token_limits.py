"""Managed inference preflights the actual formatted messages, not just text length."""
import io
import json
from unittest.mock import Mock

import pytest

from feedback_agent import cli, llm, worker
from feedback_agent.agent import FeedbackLoopAgent
from feedback_agent.compaction import COMPACTION_AUDIT_RECEIPT_MARKER
from feedback_agent.config import config_from_dict
from feedback_agent.conversation import Conversation
from feedback_agent.model_turns import ModelTurns


def configuration(tmp_path, **overrides):
    return config_from_dict({"implementation_model": {
        "count_input_tokens": True, "context_window": 16384,
        "reasoning_budget_tokens": 4096, **overrides,
    }}, tmp_path)


@pytest.mark.parametrize("window,room,thinking", [
    (131072, 40960, 8192),
    (262144, 57344, 8192),
    (131072, 12288, 2048),
    (131072, 1536, 512),
])
def test_dense_prompts_preserve_long_answers_when_possible(monkeypatch, window, room, thinking):
    used = window - room - llm.TEMPLATE_MARGIN
    monkeypatch.setattr(llm, "count_input", Mock(return_value=used))
    payload = {"max_tokens": 65536, "reasoning_budget_tokens": 16384}
    llm.fit_request(payload, window, "unused", {})
    assert payload == {"max_tokens": room, "reasoning_budget_tokens": thinking}


def recording_agent(tmp_path, monkeypatch, window, replies):
    cfg = config_from_dict({
        "implementation_model": {"context_window": window, "count_input_tokens": True, "retry_attempts": 1},
        "git_policy": {"enabled": False},
        "runtime": {"print_transcript": False, "workspace": str(tmp_path / "workspace")},
    }, tmp_path)
    sent = []
    responses = iter(replies)

    def respond(request, timeout):
        if request.full_url.endswith("/input_tokens"):
            return io.BytesIO(b'{"input_tokens":1000}')
        sent.append(json.loads(request.data))
        choice = {"finish_reason": "stop", "message": {"content": next(responses)}}
        return io.BytesIO(json.dumps({"choices": [choice]}).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", respond)
    agent = FeedbackLoopAgent(cfg)
    agent.initialize()
    return agent, sent


@pytest.mark.parametrize("window,answer", [(131072, 32768), (262144, 49152)])
def test_final_review_and_both_json_repairs_leave_room_for_the_answer(tmp_path, monkeypatch, window, answer):
    text = "\n".join(f"Finding {i}: evidence verified." for i in range(3500))
    result = json.dumps({"status": "resolved", "summary": text, "required_changes": [],
                         "validation_commands": [], "verification_evidence": ["checked"]})
    agent, sent = recording_agent(tmp_path, monkeypatch, window, ["{", "not JSON", result])
    review = agent.completion.final_project_review(1, [], _feedback_tool_evidence={})
    assert cli._final_answer({"final_review": {"iterations": [{"review": review}]}}) == text
    assert [p["reasoning_budget_tokens"] for p in sent] == [16384, 512, 512]
    assert all(p["max_tokens"] - p["reasoning_budget_tokens"] == answer + 2048 for p in sent)


@pytest.mark.parametrize("phase", ["IMPLEMENT_PLAN_STEP_PHASE", "FINAL_PROJECT_CORRECTION_PHASE"])
def test_full_file_delivery_can_be_repaired_without_a_small_retry_limit(tmp_path, monkeypatch, phase):
    files = [{"path": "report.txt", "content": "evidence\n" * 10000}]
    result = json.dumps({"files": files, "commands": [], "plan_note": "Done", "resolution_request": "none"})
    agent, sent = recording_agent(tmp_path, monkeypatch, 131072, [result])
    repaired = agent.response_repair.extract_json_or_retry("{", phase=phase, contract="Return the files as JSON.")
    assert repaired["files"] == files
    request, = sent
    assert request["max_tokens"] - request["reasoning_budget_tokens"] >= 32768


def test_output_is_bounded_by_count_and_reserves_answer_room(tmp_path, monkeypatch, capsys):
    cfg = configuration(tmp_path).implementation_model
    client = llm.OpenAICompatClient(cfg)
    answer = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    send = Mock(side_effect=[io.BytesIO(b'{"input_tokens":13320}'), io.BytesIO(json.dumps(answer).encode())])
    monkeypatch.setattr(llm.urllib.request, "urlopen", send)
    assert client.chat([{"role": "user", "content": "question"}]) == "ok"
    count, actual = [call.args[0] for call in send.call_args_list]
    assert count.full_url == actual.full_url + "/input_tokens"
    payload = json.loads(actual.data)
    assert payload["messages"] == json.loads(count.data)["messages"]
    assert payload["max_tokens"] == 3000
    assert payload["reasoning_budget_tokens"] == 2000
    assert "reasoning_budget" not in payload
    assert "input=13320 tokens" in capsys.readouterr().err


@pytest.mark.parametrize("value", [-1, True, None, "123", {}])
def test_corrupt_token_count_never_triggers_an_unbounded_request(tmp_path, monkeypatch, value):
    send = Mock(return_value=io.BytesIO(json.dumps({"input_tokens": value}).encode()))
    monkeypatch.setattr(llm.urllib.request, "urlopen", send)
    with pytest.raises(ValueError, match="measure input tokens"):
        llm.OpenAICompatClient(configuration(tmp_path).implementation_model).chat([])
    assert send.call_count == 1


def test_unavoidable_direct_overflow_is_explained_before_generation(monkeypatch):
    model = dict(model="local-gguf", max_tokens=65536, send_reasoning_budget=True,
                 reasoning_budget_tokens=4096, count_input_tokens=True,
                 context_window=131072, base_url="http://example.invalid/v1")
    config = dict(implementation_model=model, project_design={"prompt": "inspect"})
    post = Mock()
    monkeypatch.setattr(worker.requests, "post", post)
    count = Mock(return_value=131072)
    monkeypatch.setattr(llm, "count_input", count)
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    with pytest.raises(ValueError, match="Not enough answer space"):
        worker.direct(config, images=[image])
    assert count.call_args.args[0]["messages"][0]["content"][-1] == image
    post.assert_not_called()


@pytest.mark.parametrize("reviewing", [True, False])
def test_dense_input_forces_compaction_before_appending_pending_turn(tmp_path, reviewing):
    config = configuration(tmp_path)
    conversation = Conversation(tmp_path / "active", full_path=tmp_path / "audit")
    conversation.append("user", config.project_design.prompt)
    for i in range(12):
        conversation.append("assistant", f"Observation {i}: " + ("012345" * 128))
    client = Mock()
    client.input_count.return_value = 15000
    agent = Mock(config=config, conversation=conversation)
    agent.runbook.workflow_memory_snapshot.return_value = "Still verifying"
    prompt = "Pending question"
    with pytest.MonkeyPatch.context() as patch:
        compact = Mock()
        patch.setattr("feedback_agent.model_turns.maybe_compact", compact)
        ModelTurns(agent)._make_room(client, config.implementation_model, prompt, 7000, reviewing=reviewing)
    assert compact.call_args.kwargs["force"]
    measured = client.input_count.call_args.args[0]
    assert (measured[0]["role"] == "system") == reviewing
    assert measured[-1]["content"] == prompt
    assert prompt not in (tmp_path / "audit").read_text()


def test_attachment_is_counted_but_does_not_mutate_audit_messages(tmp_path):
    messages = [{"role": "user", "content": "read diagram"}]
    token = llm.task_images.set(())
    try:
        (tmp_path / "input.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        llm.attach_png(tmp_path, "input.png")
        client = llm.OpenAICompatClient(configuration(tmp_path).implementation_model)
        assert client._render_messages(messages)[0]["content"][1]["type"] == "image_url"
        assert messages[0]["content"] == "read diagram"
        with pytest.raises(ValueError):
            llm.attach_png(tmp_path, "..")
    finally:
        llm.task_images.reset(token)


@pytest.mark.parametrize("reviewing", [True, False])
@pytest.mark.parametrize("critical", [True, False])
def test_compaction_reserves_next_answer_and_thinking_once(tmp_path, reviewing, critical):
    config = configuration(tmp_path, reasoning_budget_tokens=1024, critical_reasoning_budget_tokens=4096)
    conversation = Conversation(tmp_path / "active", full_path=tmp_path / "audit")
    conversation.append("user", config.project_design.prompt)
    for i in range(24):
        conversation.append("assistant", f"Record {i}: " + "earlier evidence " * 105)
    client = Mock(last_response_finish_reason="stop", cfg=config.implementation_model)
    client.chat_for_compaction.return_value = (
        "Earlier observations agreed. The final evidence still needs independent verification."
    )
    agent = Mock(config=config, conversation=conversation)
    agent.runbook.workflow_memory_snapshot.return_value = "Verification still pending."
    model = config.implementation_model
    turns = ModelTurns(agent)
    response = (
        turns.feedback_response_tokens(model, critical_reasoning=critical)
        if reviewing else turns.structured_control_tokens(2048, critical_reasoning=critical)
    )
    assert response == 2048 + (4096 if critical else 1024)
    threshold = int(.8 * (16384 - response - llm.TEMPLATE_MARGIN))

    def check(measured):
        client.input_count.return_value = measured
        turns._make_room(client, model, "Next instruction", response, reviewing=reviewing)

    # The unfiltered transcript estimate is deliberately much larger.
    check(threshold - 1)
    client.chat_for_compaction.assert_not_called()
    agent.runbook.workflow_memory_snapshot.assert_not_called()
    check(threshold)
    client.chat_for_compaction.assert_called_once()
    receipts = [
        json.loads(turn.partition("\n")[2])
        for line in conversation.full_path.read_text().splitlines()
        if (turn := json.loads(line)["content"]).startswith(COMPACTION_AUDIT_RECEIPT_MARKER)
    ]
    receipt, = receipts
    assert receipt["input_threshold"] == receipt["input_tokens_before"] == threshold
    assert receipt["response_tokens_reserved"] == response + llm.TEMPLATE_MARGIN
    assert not receipt["context_pressure"]
    assert config.project_design.prompt in conversation.path.read_text()
    conversation.append("user", "Small follow-up.")
    check(1200)
    client.chat_for_compaction.assert_called_once()


def test_pinned_prompt_alone_is_not_resummarized_even_under_pressure(tmp_path):
    config = configuration(tmp_path)
    history = Conversation(tmp_path / "active")
    history.append("system", "HARNESS_SHARED_CONTEXT: shared rules")
    history.append("user", "PROJECT DESIGN: inspect\n\n" + "long request " * 5000)
    client = Mock()
    client.input_count.return_value = 15500
    agent = Mock(config=config, conversation=history)
    turns = ModelTurns(agent)
    for _ in range(2):
        turns._make_room(client, config.implementation_model, "Check the request", 5000)
        history.replace_with_memory("Pinned request", keep_recent_turns=0)
    client.chat_for_compaction.assert_not_called()
    agent.runbook.workflow_memory_snapshot.assert_not_called()


def test_underestimated_recent_turns_cannot_defeat_compaction(tmp_path):
    config = configuration(tmp_path)
    history = Conversation(tmp_path / "active", full_path=tmp_path / "audit")
    history.append("user", "PROJECT DESIGN: dense\n\n" + config.project_design.prompt)
    for i in range(6):
        history.append("assistant", f"Evidence {i}: " + "界" * 1500)
    agent = Mock(config=config, conversation=history)
    agent.runbook.workflow_memory_snapshot.return_value = "Review pending."
    client = Mock(cfg=config.implementation_model, last_response_finish_reason="stop")
    client.input_count.side_effect = lambda messages: sum(len(m["content"]) for m in messages)
    client.chat_for_compaction.return_value = "The older records need independent verification before sign-off."
    messages = ModelTurns(agent)._prepare(client, config.implementation_model, "Review.", 8192)
    rendered = "\n".join(m["content"] for m in messages)
    assert client.input_count(messages) < .8 * (16384 - 8192 - llm.TEMPLATE_MARGIN)
    assert rendered.count(config.project_design.prompt) == 1
    assert "Evidence 5" in rendered
    client.chat_for_compaction.assert_called_once()


def test_smaller_inherited_limits_and_explicit_rejection(tmp_path):
    config = config_from_dict({"feedback_model": {"context_window": 65536}}, tmp_path)
    assert config.feedback_model.max_tokens == 32768
    assert config.implementation_model.max_tokens == 131072
    assert config.context_compaction.max_uncompacted_tokens == 0
    with pytest.raises(ValueError, match="smaller than context_window"):
        configuration(tmp_path, max_tokens=16384)
