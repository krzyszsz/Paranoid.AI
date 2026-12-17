"""Exercise both entry points and the controller up to the Docker/HTTP boundaries."""

import io
import json
import sys
from unittest.mock import MagicMock, Mock

import pytest

from feedback_agent import cli, worker
from paranoid_ai import __main__ as client
from paranoid_ai import runtime
from paranoid_ai.catalog import PRESETS


def options(**overrides):
    return {
        **PRESETS["48"],
        "mode": "direct",
        "project": "work",
        "prompt": "A specific request.",
        "internet": True,
        "access": True,
        "top_k": 20,
        "retries": 1,
        **overrides,
    }


@pytest.fixture
def controller(tmp_path, monkeypatch):
    def docker(*args, required=True):
        if args[0] == "inspect":
            return json.dumps([{"Destination": "/data", "Source": "/srv/local"}])
        if args[:2] == ("network", "inspect"):
            return "true"
        if args[0] == "create":
            return "inference-id" if runtime.MODEL in args else "worker-id"
        return ""

    (tmp_path / "projects").mkdir()
    monkeypatch.setenv("HOSTNAME", "controller")
    monkeypatch.setattr(runtime.os, "chown", Mock())
    monkeypatch.setattr(runtime, "docker", Mock(side_effect=docker))
    monkeypatch.setattr(runtime, "check", Mock())
    monkeypatch.setattr(runtime, "stop", Mock())
    monkeypatch.setattr(runtime.Llama, "healthy", Mock(return_value=True))
    proc = MagicMock()
    proc.stdout = ["a line\n"]
    proc.wait.return_value = 0
    command = MagicMock()
    command.return_value.__enter__.return_value = proc
    monkeypatch.setattr(runtime.subprocess, "Popen", command)
    cancel = Mock()
    cancel.wait.return_value = cancel.is_set.return_value = False
    return runtime.Runtime(tmp_path), cancel, proc


@pytest.mark.parametrize("internet", [True, False])
@pytest.mark.parametrize("access", [True, False])
def test_independent_permissions_at_docker_boundary(controller, internet, access):
    runner, cancel, proc = controller
    log = Mock()
    runner.run(options(internet=internet, access=access, token="private"), log, cancel)
    commands = [c.args for c in runtime.docker.call_args_list]
    inference = next(
        args for args in commands if args[0] == "create" and runtime.MODEL in args
    )
    assert ("start", "inference-id") in commands
    create = next(
        args for args in commands if args[0] == "create" and runtime.WORKER in args
    )
    assert "/srv/local/models:/models:ro" in inference
    assert all("projects" not in arg for arg in inference)
    assert all("models" not in arg and "docker.sock" not in arg for arg in create)
    assert runtime.NETWORK in create and runtime.NETWORK in inference
    assert ("/srv/local/projects/work:/project" in create) == access
    assert ("--tmpfs" in create) != access
    assert (("network", "connect", "bridge", runtime.WORKER) in commands) == internet
    payload = proc.stdin.write.call_args.args[0]
    assert "private" not in payload
    assert json.loads(payload)["internet"] == internet
    assert [call.args[0] for call in runtime.stop.call_args_list] == [
        "worker-id",
        "inference-id",
    ]
    log.assert_called_with("a line")


def test_cancel_during_load_does_not_launch_worker(controller):
    runner, cancel, proc = controller
    cancel.wait.return_value = cancel.is_set.return_value = True
    runner.run(options(), print, cancel)
    runtime.stop.assert_called_once_with("inference-id")
    proc.stdin.write.assert_not_called()


def test_vulkan_ssd_layers_and_separate_draft_head(controller):
    runner, cancel, _ = controller
    runner.run(options(**{**PRESETS["24"], "layers": 32}), print, cancel)
    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    assert args[args.index("--load-mode") + 1] == "mmap"
    assert args[args.index("--lazy-mode") + 1] == "on"
    assert args[args.index("--n-gpu-layers") + 1] == "32"
    runtime.docker.reset_mock()
    runner.run(options(**PRESETS["Gemma"]), print, cancel)
    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    assert (
        args[args.index("--model-draft") + 1] == "/models/mtp-gemma-4-31B-it-Q4_0.gguf"
    )
    assert "--lazy-mode" not in args


def test_worker_metrics_only_use_numeric_engine_data(monkeypatch, capsys):
    from feedback_agent import telemetry

    monkeypatch.setattr(telemetry, "_tag", "[unit]")
    telemetry.response(
        {
            "usage": {
                "completion_tokens": 7,
                "prompt_tokens": 10,
                "prompt_tokens_details": {"cached_tokens": 6},
            },
            "timings": {
                "draft_n": 5,
                "draft_n_accepted": 3,
                "predicted_per_second": 37.5,
            },
            "choices": [{"message": {"content": "999 tokens/s"}}],
        }
    )
    data = json.loads(capsys.readouterr().out.removeprefix("[unit]"))
    assert data == {
        "kind": "call",
        "input": 10,
        "output": 7,
        "cached": 6,
        "speed": 37.5,
        "draft": 5,
        "accepted": 3,
    }


def test_live_slot_recovers_after_timeout_and_resets_between_requests(monkeypatch):
    from feedback_agent import telemetry

    def slot(task, n):
        return {
            "is_processing": True,
            "id_task": task,
            "next_token": [{"n_decoded": n}],
        }

    frames = iter(
        [None, slot(1, 40), slot(1, 64), slot(2, 90), {"is_processing": False}, {}]
    )

    def fetch(url, timeout):
        frame = next(frames)
        if frame is None:
            raise TimeoutError
        if not frame:
            raise ValueError
        return io.BytesIO(json.dumps([frame]).encode())

    sent = Mock()
    monkeypatch.setattr(telemetry, "urlopen", fetch)
    monkeypatch.setattr(
        telemetry, "time", Mock(monotonic=Mock(side_effect=[10, 12, 14]))
    )
    monkeypatch.setattr(telemetry, "_send", sent)
    telemetry._watch("local")
    assert [c.args[1].get("speed") for c in sent.call_args_list] == [
        None,
        12,
        None,
        None,
    ]
    assert sent.call_args.args == ("idle", {})


def test_web_engine_stats_cannot_be_injected_by_model_text(controller):
    runner, cancel, process = controller
    runner.telemetry = Mock()

    def lines():
        tag = json.loads(process.stdin.write.call_args.args[0])["telemetry"]
        yield '[metrics:wrong]{"kind":"call","speed":5000}\n'
        yield tag + '{"kind":"call","speed":45}\n'

    process.stdout = lines()
    log = Mock()
    runner.run(options(), log, cancel)
    runner.telemetry.assert_called_once_with({"kind": "call", "speed": 45})
    log.assert_called_with('[metrics:wrong]{"kind":"call","speed":5000}')


def test_reject_missing_model_and_invalid_settings_before_launch(controller):
    runner, _, proc = controller
    for changes, msg in [
        ({"external": True}, "External engine"),
        ({"temperature": ""}, "Temperature"),
        ({"context": 32}, "context"),
        ({"project": "../bad"}, "letters"),
        ({"budget": 0, "critical": 4}, "normal thinking"),
        ({}, "Manage models"),
    ]:
        with pytest.raises(ValueError, match=msg):
            runner.validate(options(**changes))
    proc.stdin.write.assert_not_called()


def test_failure_cleans_up_only_owned_containers(controller):
    runner, cancel, proc = controller
    proc.wait.return_value = 1
    with pytest.raises(RuntimeError, match="exited"):
        runner.run(options(), print, cancel)
    assert runner.worker is runner.local.container is None
    runtime.stop.reset_mock()
    runtime.docker.side_effect = lambda *args: "another-server"
    with pytest.raises(RuntimeError, match="other model server"):
        runner.run(options(), print, cancel)
    runtime.stop.assert_not_called()


@pytest.mark.parametrize("name", [runtime.MODEL, runtime.WORKER])
def test_recover_after_reboot_removes_only_the_exited_container_id(monkeypatch, name):
    docker = Mock(
        side_effect=[RuntimeError("name taken"), "old-id exited 1", "old-id", "new-id"]
    )
    monkeypatch.setattr(runtime, "docker", docker)
    assert runtime.create_container(name, "image") == "new-id"
    first, inspect, remove, retry = docker.call_args_list
    assert first == retry and first.args[2] == name
    assert inspect.args[-1] == name
    assert remove.args == ("rm", "old-id")


@pytest.mark.parametrize(
    "old", ["id running 1", "id created 1", "id exited 0", "id exited", ""]
)
def test_failed_create_never_removes_other_or_active_containers(monkeypatch, old):
    docker = Mock(side_effect=[RuntimeError("name taken"), old])
    monkeypatch.setattr(runtime, "docker", docker)
    with pytest.raises(RuntimeError, match="name taken"):
        runtime.create_container(runtime.WORKER, "image")
    assert docker.call_count == 2


def test_docker_start_failure_removes_only_the_new_server(controller):
    runner, cancel, _ = controller
    runtime.docker.side_effect = [
        "",
        "new-engine-id",
        RuntimeError("device unavailable"),
    ]
    with pytest.raises(RuntimeError, match="device unavailable"):
        runner.run(options(), print, cancel)
    runtime.stop.assert_called_once_with("new-engine-id")
    assert runner.local.container is None


@pytest.mark.parametrize("code, message", [(3, "resolve every step"), (137, "memory")])
def test_incomplete_task_is_not_reported_as_success(controller, code, message):
    runner, cancel, proc = controller
    proc.wait.return_value = code
    with pytest.raises(RuntimeError, match=message):
        runner.run(options(mode="harness"), print, cancel)


@pytest.mark.parametrize(
    "reply,hint",
    [
        ({"choices": []}, "Unexpected"),
        ({"choices": [{"message": {"content": ""}}]}, "no answer"),
    ],
)
def test_invalid_direct_answers_are_not_success(monkeypatch, reply, hint):
    post = Mock()
    post.return_value.json.return_value = reply
    monkeypatch.setattr(worker.requests, "post", post)
    with pytest.raises(ValueError, match=hint):
        worker.direct(runtime.configure(options(), "http://local/v1")["config"])


@pytest.mark.parametrize("budget,reason", [(4096, "stop"), (0, "length")])
def test_direct_is_one_user_message_even_on_length_limit(
    monkeypatch, capsys, budget, reason
):
    config = runtime.configure(options(budget=budget), "http://inference/v1")["config"]
    post = Mock()
    post.return_value.json.return_value = {
        "choices": [
            {
                "message": {"reasoning_content": "trace", "content": "answer"},
                "finish_reason": reason,
            }
        ],
        "timings": {"predicted_per_second": 32.1},
        "usage": {"completion_tokens": 42},
    }
    monkeypatch.setattr(worker.requests, "post", post)
    if reason == "length":
        with pytest.raises(ValueError, match="output limit"):
            worker.direct(config)
    else:
        worker.direct(config)
    post.assert_called_once()
    assert post.call_args.args == ("http://inference/v1/chat/completions",)
    body = post.call_args.kwargs["json"]
    assert body["messages"] == [{"role": "user", "content": options()["prompt"]}]
    assert body.get("reasoning_budget", 0) == budget
    out = capsys.readouterr().out
    assert all(value in out for value in ("trace", "answer", "32.1 tokens/s", "42"))


@pytest.mark.parametrize("extra", [[], ["--harness", "--scratch", "--offline"]])
def test_service_cli_forwards_presets_and_permissions(monkeypatch, extra):
    state = dict(presets=PRESETS, custom={}, default="48")
    service = Mock(
        side_effect=[
            state,
            {"id": "job"},
            {"active": None, "status": "Finished"},
            {"text": "response", "size": 8, "more": False},
        ]
    )
    monkeypatch.setattr(client, "call", service)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "request", *extra])
    assert client.main() == 0
    route, job = service.call_args_list[1].args
    assert (route, job["file"], job["prompt"]) == (
        "run",
        PRESETS["48"]["file"],
        "request",
    )
    assert job["mode"] == ("harness" if extra else "direct")
    assert job["access"] == job["internet"] == (not extra)


def test_worker_cli_passes_offline_config_to_agent(tmp_path, monkeypatch):
    args = tmp_path / "config.json"
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("override")
    config = runtime.configure(options(mode="harness"), "http://inference/v1")["config"]
    args.write_text(json.dumps(config))
    agent = Mock()
    agent.return_value.run.return_value = {
        "steps": [{"attempts": [{"review": {"status": "ok"}}]}]
    }
    monkeypatch.setenv("REPO_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "FeedbackLoopAgent", agent)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "cli",
            "--config",
            str(args),
            "--offline",
            "--workspace",
            "work",
            "--prompt-file",
            str(prompt),
        ],
    )
    assert cli.main() == 0
    assert cli.main(report_incomplete=True) == 3
    agent.return_value.run.return_value["final_status"] = "resolved"
    assert cli.main(report_incomplete=True) == 0
    actual = agent.call_args.args[0]
    assert actual.project_design.prompt == "override"
    assert actual.runtime.workspace == tmp_path / "work"
    assert not actual.web_research.enabled and not actual.mcp_tools.web_scraping
