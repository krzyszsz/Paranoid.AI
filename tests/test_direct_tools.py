"""Only an unambiguous, complete Direct + tools turn can request a command."""

import pytest

from feedback_agent.direct_tools import _action


@pytest.mark.parametrize("raw", [
    '{"cmd":["a"],"cmd":["b"]}',
    '{"cmd":["a"],"answer":"mixed"}',
    '{"cmd":["a"],"other":true}',
    '{"cmd":["a"],"timeout_seconds":-1}',
    '{"cmd":["a"],"timeout_seconds":true}',
    '{"cmd":["a"],"timeout_seconds":0.5}',
    '{"cmd":["a"],"timeout_seconds":1e400}',
    '{"cmd":["a",null]}',
    r'{"cmd":["a","\u0000"]}',
    r'{"cmd":["a","\ud800"]}',
    '{"cmd":"echo hello"}',
    '{"cmd":[]}',
    '["echo","hello"]',
    'Run this: {"cmd":["a"]}',
    '{"cmd":["a"]} trailing',
    '{"answer":""}',
    '{"partial":false}',
])
def test_invalid_response_never_becomes_an_action(raw):
    with pytest.raises(ValueError):
        _action(raw, "stop", allow_command=True)


def test_command_requires_complete_turn_and_remaining_budget():
    raw = '<think>untrusted draft</think>\n{"cmd":["echo","one argument"]}'
    assert _action(raw, "stop", allow_command=True)["cmd"] == ["echo", "one argument"]
    with pytest.raises(ValueError):
        _action(raw, "length", allow_command=True)
    with pytest.raises(ValueError):
        _action(raw, "stop", allow_command=False)
    assert _action('{"answer":"final"}', "", allow_command=False) == {"answer": "final"}
