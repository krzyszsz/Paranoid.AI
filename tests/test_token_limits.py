"""Managed inference preflights the actual formatted messages, not just text length."""
import io
import json
from unittest.mock import Mock

import pytest

from feedback_agent import llm, worker
from feedback_agent.config import config_from_dict
from feedback_agent.conversation import Conversation
from feedback_agent.model_turns import ModelTurns


def configuration(tmp_path, **overrides):
    return config_from_dict({"implementation_model": {
        "count_input_tokens": True, "context_window": 16384,
        "reasoning_budget_tokens": 4096, **overrides,
    }}, tmp_path)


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


def test_smaller_inherited_limits_and_explicit_rejection(tmp_path):
    config = config_from_dict({"feedback_model": {"context_window": 65536}}, tmp_path)
    assert config.feedback_model.max_tokens == 32768
    assert config.implementation_model.max_tokens == 131072
    assert config.context_compaction.max_uncompacted_tokens == 0
    with pytest.raises(ValueError, match="smaller than context_window"):
        configuration(tmp_path, max_tokens=16384)
