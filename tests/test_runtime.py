"""Exercise both entry points and the controller up to the Docker/HTTP boundaries."""

import io
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from feedback_agent import cli, worker
from feedback_agent.agent import FeedbackLoopAgent
from feedback_agent.config import config_from_dict
from paranoid_ai import __main__ as client
from paranoid_ai import runtime
from paranoid_ai.catalog import PRESETS
from paranoid_ai.server import Controller
from paranoid_ai.stats import RunStats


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
@pytest.mark.parametrize("mode", ["harness", "direct-tools", "direct"])
def test_independent_permissions_at_docker_boundary(controller, internet, access, mode):
    runner, cancel, proc = controller
    log = Mock()
    runner.run(options(mode=mode, internet=internet, access=access, token="private"), log, cancel)
    mount = access and mode != "direct"
    bridge = internet and mode != "direct"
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
    assert ("/srv/local/projects/work:/project" in create) == mount
    assert ("--tmpfs" in create) != mount
    assert (("network", "connect", "bridge", "worker-id") in commands) == bridge
    payload = proc.stdin.write.call_args.args[0]
    assert "private" not in payload
    assert json.loads(payload)["internet"] == bridge
    assert json.loads(payload)["access"] == mount
    assert [call.args[0] for call in runtime.stop.call_args_list] == [
        "worker-id",
        "inference-id",
    ]
    log.assert_called_with("a line")


def test_external_api_only_starts_worker_with_auth_on_stdin(controller):
    runner, cancel, proc = controller
    conn = dict(base_url="http://host.docker.internal:8000/v1", model="coder", api_key="test-secret")
    data = options(external=True, external_api=conn)
    log = Mock()
    runner.validate(data)
    runner.run(data, log, cancel)
    commands = [c.args for c in runtime.docker.call_args_list]
    [worker_args] = [args for args in commands if args[0] == "create"]
    assert runtime.WORKER in worker_args
    assert "--add-host=host.docker.internal:host-gateway" in worker_args
    assert "test-secret" not in str((commands, log.call_args_list, runtime.subprocess.Popen.call_args))
    job = json.loads(proc.stdin.write.call_args.args[0])
    assert job.pop("api_headers") == {"Authorization": "Bearer test-secret"}
    assert "test-secret" not in json.dumps(job)
    assert job["config"]["implementation_model"]["model"] == "coder"
    assert not job["access"] and job["internet"]
    assert "--tmpfs" in worker_args
    assert ("network", "connect", "bridge", "worker-id") in commands
    assert not job["watch_slot"]


@pytest.mark.parametrize("key", PRESETS)
def test_thinking_defaults_survive_settings_and_use_native_model_spelling(controller, key):
    from feedback_agent.model_profiles import MODEL_PROFILES, PUBLICATION

    runner, cancel, _ = controller
    data = options(**PRESETS[key])
    settings = runtime.model_settings(data)
    expected = "high" if key in {"Nano", "Gemma", "Gemma12", "ultra-small-simple"} else "xhigh"
    assert settings["thinking"] == expected
    assert "default_thinking" not in settings
    assert "thinking_levels" not in settings
    runner.run(data, Mock(), cancel)
    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    assert args[args.index("--reasoning") + 1] == "on"
    native = None if key in {"Gemma", "Gemma12", "ultra-small-simple"} else expected
    if native:
        assert args[args.index("--reasoning-effort") + 1] == native
    else:
        assert "--reasoning-effort" not in args
    for name, (preset, *_) in PUBLICATION.items():
        if preset == key:
            flags = MODEL_PROFILES[name].server_extra_args
            assert (f"--reasoning-effort {native}" in flags if native else "--reasoning-effort" not in flags)


def test_gemma12_keeps_its_memory_target_and_drafter_after_settings_round_trip(controller):
    runner, cancel, proc = controller
    settings = runtime.model_settings(PRESETS["Gemma12"])
    runner.run(dict(settings, mode="harness", project="demo", prompt="Review", access=True, internet=False),
               Mock(), cancel)

    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    assert "--memory=16g" in args and "--memory-swap=16g" in args
    assert args[args.index("--model-draft") + 1] == "/models/mtp-gemma-4-12B-it-Q4_0.gguf"
    assert args[args.index("--spec-draft-n-max") + 1] == "4"
    model = json.loads(proc.stdin.write.call_args.args[0])["config"]["implementation_model"]
    assert model["context_window"] == 262144
    assert model["reasoning_budget_tokens"] == 8192
    assert model["critical_reasoning_budget_tokens"] == 16384


def test_saved_high_depth_is_only_an_alias_when_high_is_not_a_native_level():
    for key, expected in (("Qwen38", "xhigh"), ("Glimmer", "high"), ("Original", "high")):
        saved = runtime.model_settings({**PRESETS[key], "thinking": "high", "budget": 2048, "critical": 7000})
        assert (saved["thinking"], saved["budget"], saved["critical"]) == (expected, 2048, 7000)
        assert runtime.thinking_level(saved) == expected


@pytest.mark.parametrize("key,level", [
    ("48", "xhigh"), ("Gemma", "off"), ("Qwen38", "medium"), ("Glimmer", "low"), ("Nano", "max"),
])
def test_custom_depth_applies_to_server_without_changing_saved_budgets(controller, key, level):
    runner, cancel, proc = controller
    data = options(**PRESETS[key], thinking=level, mode="harness")
    assert runtime.model_settings(data)["budget"] == data["budget"]
    runner.run(data, Mock(), cancel)
    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    config = json.loads(proc.stdin.write.call_args.args[0])["config"]
    model = config["implementation_model"]
    if level == "off":
        assert args[args.index("--reasoning") + 1] == "off"
        assert "--reasoning-effort" not in args and not model["send_reasoning_budget"]
        assert model["reasoning_budget_tokens"] == model["critical_reasoning_budget_tokens"] == 0
    else:
        assert args[args.index("--reasoning-effort") + 1] == level
        assert model["reasoning_budget_tokens"] == data["budget"]
    config_from_dict(config, runner.root)


@pytest.mark.parametrize("key,invalid", [
    ("Gemma", "low"), ("48", "medium"), ("Nano", "off"), ("Glimmer", "max"),
    ("Qwen38", "max"), ("Gemma", "xhigh"), ("Nano", "xhigh"), ("48", []), ("Gemma", None),
])
def test_invalid_or_spoofed_depth_is_rejected(key, invalid):
    with pytest.raises(ValueError, match="thinking depth"):
        runtime.model_settings({**PRESETS[key], "thinking": invalid, "thinking_levels": {"low": "low"}})
    assert "thinking" not in runtime.model_settings(options(file="custom.gguf", mtp=False))


@pytest.mark.parametrize("mode", ["harness", "direct-tools"])
def test_pause_channel_is_read_only_and_scoped_to_its_task(controller, mode):
    from test_workspace import wait_idle

    runner, cancel, proc = controller
    app = Controller(runner.root, runner)
    for part in runtime.shards(PRESETS["48"]["file"]):
        (app.catalog.models / part).touch()
    seen = []

    def replies():
        path = runner.control_dir
        tag = json.loads(proc.stdin.write.call_args.args[0])["telemetry"]
        ident = {"id": app.active}
        app.action("pause-task", ident)
        first = int((path / "pause").read_text())
        app.action("resume-task", ident)
        app.action("pause-task", ident)
        current = int((path / "pause").read_text())
        for generation in (first, current):
            yield tag + json.dumps(dict(kind="paused", generation=generation)) + "\n"
            seen.append(app.info()["status"])
        app.action("resume-task", ident)
        seen.append((path / "pause").exists())
        yield tag + '{"kind":"answer","text":"done"}\n'

    proc.stdout = replies()
    app.action("run", options(mode=mode))
    wait_idle(app)
    assert app.status == "Finished", app.error
    assert seen == ["Pausing", "Paused", False]
    creates = [c.args for c in runtime.docker.call_args_list if c.args[0] == "create"]
    [mount] = [arg for args in creates for arg in args if "/run/paranoid-task" in arg]
    assert mount.startswith("/srv/local/.control-") and mount.endswith(":/run/paranoid-task:ro")
    assert mount in creates[1] and runner.control_dir is None
    assert not list(runner.root.glob(".control-*"))


def test_worker_acknowledges_each_pause_once_and_does_not_block_monitor(tmp_path, monkeypatch):
    from feedback_agent import telemetry

    marker = tmp_path / "pause"
    marker.write_text("1")
    sent = Mock()
    monkeypatch.setattr(telemetry, "_tag", "tag")
    monkeypatch.setattr(telemetry, "_pause", marker)
    monkeypatch.setattr(telemetry, "_send", sent)
    sleep = Mock(side_effect=[None, None, None])

    def resume(_):
        sleep()
        if sleep.call_count == 2:
            marker.write_text("2")

    monkeypatch.setattr(telemetry, "time", Mock(sleep=resume))
    with ThreadPoolExecutor(1) as pool:
        pool.submit(telemetry.checkpoint).result(timeout=1)
    sent.assert_not_called()
    sent.side_effect = lambda _, data: marker.unlink() if data["generation"] == 2 else None
    telemetry.checkpoint()
    assert [call.args for call in sent.call_args_list] == [
        ("paused", {"generation": 1}), ("paused", {"generation": 2}),
    ]


def test_cancel_during_load_does_not_launch_worker(controller):
    runner, cancel, proc = controller
    cancel.wait.return_value = cancel.is_set.return_value = True
    runner.run(options(), print, cancel)
    runtime.stop.assert_called_once_with("inference-id", graceful=True)
    proc.stdin.write.assert_not_called()


def test_model_slot_from_load_through_cleanup_cannot_be_reentered(controller):
    runner, cancel, proc = controller
    loading = threading.Event()
    loaded = threading.Event()
    unloading = threading.Event()
    ready, finish, release = (threading.Event() for _ in range(3))

    def health():
        loading.set()
        return ready.wait(5)

    def output():
        loaded.set()
        assert finish.wait(5)
        yield "Done"

    def remove(ident, *, graceful=False):
        if ident == "inference-id":
            assert graceful
            unloading.set()
            assert release.wait(5)

    runner.local.healthy = health
    runtime.stop.side_effect = remove
    proc.stdout = output()
    other = options(**PRESETS["Gemma"])
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(runner.run, options(), Mock(), cancel)
        try:
            for gate, phase, proceed in [(loading, "loading", ready), (loaded, "loaded", finish),
                                         (unloading, "unloading", release)]:
                assert gate.wait(2) and runner.model_phase == phase
                with pytest.raises(RuntimeError, match="still using"):
                    runner.run(other, Mock(), cancel)
                assert runner.local.container == "inference-id"
                proceed.set()
        finally:
            ready.set()
            finish.set()
            release.set()
        first.result(timeout=3)
    assert runner.model_phase == "idle" and not runner.local.container
    runner.run(other, Mock(), cancel)
    models = [call.args for call in runtime.docker.call_args_list
              if call.args[:3] == ("create", "--name", runtime.MODEL)]
    assert [args[args.index("--model") + 1] for args in models] == [
        "/models/" + p["file"] for p in (PRESETS["48"], other)
    ]


def test_health_failure_and_failed_unload_do_not_free_a_still_owned_model(controller):
    runner, cancel, proc = controller
    runner.local.healthy.side_effect = RuntimeError("health failed")
    runtime.stop.side_effect = RuntimeError("cannot unload")
    with pytest.raises(runtime.CleanupError, match="cannot unload"):
        runner.run(options(), Mock(), cancel)
    assert runner.model_phase == "unknown" and runner.local.container == "inference-id"
    with pytest.raises(runtime.CleanupError, match="cleaned up"):
        runner.run(options(), Mock(), cancel)
    proc.stdin.write.assert_not_called()
    runtime.stop.side_effect = None
    runner.interrupt()
    runner.local.healthy.side_effect = None
    runner.run(options(), Mock(), cancel)
    assert runner.model_phase == "idle"


def test_graceful_unload_only_after_ownership_check(monkeypatch):
    call = Mock(side_effect=["1", "owned", "owned"])
    monkeypatch.setattr(runtime, "docker", call)
    runtime.stop("owned", graceful=True)
    assert [entry.args[0] for entry in call.call_args_list] == ["inspect", "stop", "rm"]
    assert call.call_args_list[1].kwargs == {"required": False}
    assert all(entry.args[-1] == "owned" for entry in call.call_args_list)


@pytest.mark.parametrize("fail", [False, True])
def test_host_key_is_only_mounted_during_engine_startup(tmp_path, monkeypatch, fail):
    key = "test-inference-credential"
    engine = runtime.Llama(tmp_path, tmp_path, local_api_key=key)
    mounted = []

    def docker(*args):
        assert key not in str(args)
        if args[0] == "create":
            assert "--api-key" not in args
            location = args[args.index("--api-key-file") + 1]
            assert args[args.index("--publish") + 1] == "127.0.0.1::8080"
            mount = next(arg for arg in args if arg.endswith(f":{location}:ro"))
            path = Path(mount.split(":")[0])
            assert path.parent.stat().st_mode & 0o077 == 0
            mounted.append(path)
            return "inference-id"
        if args[0] == "start":
            assert mounted[0].read_text().strip() == key
            if fail:
                raise RuntimeError("cannot start")
        if args[0] == "port":
            return "127.0.0.1:12345"

    monkeypatch.setattr(runtime, "docker", docker)
    monkeypatch.setattr(runtime, "check", Mock())
    monkeypatch.setattr(engine, "healthy", lambda: True)
    cancel = Mock()
    cancel.wait.return_value = cancel.is_set.return_value = False
    if fail:
        with pytest.raises(RuntimeError, match="cannot start"):
            engine.start(options(), print, cancel)
    else:
        engine.start(options(), print, cancel)
        assert engine.endpoint == "http://127.0.0.1:12345/v1"
    assert not mounted[0].parent.exists()


def test_model_cleanup_still_runs_if_worker_removal_fails(controller):
    runner, cancel, _ = controller
    runtime.stop.side_effect = [RuntimeError("Docker temporarily unavailable"), None]
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        runner.run(options(), print, cancel)
    assert [c.args for c in runtime.stop.call_args_list] == [
        ("worker-id",),
        ("inference-id",),
    ]
    assert runner.worker == "worker-id" and runner.local.container is None
    runtime.stop.side_effect = None
    runner.interrupt()
    assert runner.worker is None


def test_recover_only_own_managed_task_containers(controller):
    runner, _, _ = controller
    runtime.docker.side_effect = None
    runtime.docker.return_value = "worker-id\nmodel-id"
    runtime.docker.reset_mock()
    runner.recover("interrupted")
    runtime.docker.assert_called_once_with(
        "ps",
        "-aq",
        "--filter",
        "label=paranoid-ai.managed=1",
        "--filter",
        "label=paranoid-ai.task=interrupted",
    )
    assert [c.args for c in runtime.stop.call_args_list] == [
        ("worker-id",),
        ("model-id",),
    ]


@pytest.mark.parametrize("failure", ["inspect", "rm"])
def test_recovery_keeps_marker_on_docker_cli_failure(tmp_path, monkeypatch, failure):
    runner = runtime.Runtime.__new__(runtime.Runtime)
    runner.host = str(tmp_path)
    app = Controller(tmp_path, runner)
    app.pending_task.write_text("interrupted")
    present = {"worker-id", "model-id"}
    blocked = True

    def command(args, **kwargs):
        assert args[0] == "docker"
        if args[1] == "ps":
            ident = next((a[3:] for a in args if a.startswith("id=")), None)
            output = "\n".join(sorted(item for item in present if not ident or item == ident))
        elif args[1] == failure and args[-1] == "model-id" and blocked:
            return subprocess.CompletedProcess(args, 1, "", "daemon refused cleanup")
        elif args[1] == "inspect":
            output = "1"
        else:
            assert args[1:3] == ["rm", "-f"]
            present.remove(args[-1])
            output = args[-1]
        return subprocess.CompletedProcess(args, 0, output, "")

    monkeypatch.setattr(runtime.subprocess, "run", command)
    app.recover()
    assert app.status == "Error" and "daemon refused cleanup" in app.error
    assert app.pending_task.read_text() == "interrupted"
    assert present == {"model-id"}
    with pytest.raises(ValueError, match="recover"):
        app.start("run", options())
    blocked = False
    app.recover()
    assert not present and not app.pending_task.exists()
    assert app.status == "Stopped"


def test_cleanup_accepts_only_confirmed_absence_and_never_removes_foreign_id(monkeypatch):
    call = Mock(side_effect=[RuntimeError("gone"), ""])
    monkeypatch.setattr(runtime, "docker", call)
    runtime.stop("owned-id")
    assert "id=owned-id" in call.call_args.args
    call.side_effect = ["1", RuntimeError("concurrent removal"), ""]
    runtime.stop("owned-id")
    call.reset_mock()
    call.side_effect = ["0"]
    with pytest.raises(RuntimeError, match="unmanaged"):
        runtime.stop("foreign-id")
    assert call.call_count == 1


@pytest.mark.parametrize("mode", ["direct", "direct-tools", "harness"])
def test_job_wires_followup_projector_and_final_answer(controller, mode, monkeypatch):
    runner, cancel, proc = controller
    monkeypatch.setattr(
        runtime.Catalog, "ensure_projector", Mock(return_value="adapter.gguf")
    )
    history = [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "answer"},
    ]
    images = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]

    def replies():
        tag = json.loads(proc.stdin.write.call_args.args[0])["telemetry"]
        yield tag + '{"kind":"answer","text":"actual answer"}\n'

    proc.stdout = replies()
    assert (
        runner.run(
            options(images=images, mode=mode, history=history, _task_id="abc"),
            print,
            cancel,
        )
        == "actual answer"
    )
    job = json.loads(proc.stdin.write.call_args.args[0])
    assert job["images"] == images
    if mode == "direct":
        assert job["history"] == history
    else:
        assert "earlier" in job["config"]["project_design"]["prompt"]
        assert job["config"]["project_design"]["prompt"].endswith(options()["prompt"])
    model, worker = [
        c.args for c in runtime.docker.call_args_list if c.args[0] == "create"
    ]
    assert all("paranoid-ai.task=abc" in args for args in (model, worker))
    assert model[model.index("--mmproj") + 1] == "/models/adapter.gguf"


@pytest.mark.parametrize("external", [False, True])
def test_worker_reuses_project_but_not_its_private_transcripts(controller, external):
    runner, cancel, proc = controller
    runner.external = "https://external.test/v1"
    project = runner.root / "projects" / "work"
    project.mkdir()
    (project / "source.txt").write_text("persistent artifact")
    legacy = project / ".agent_state" / "conversation.jsonl"
    legacy.parent.mkdir()
    legacy.write_text('{"role":"system","content":"legacy instruction"}\n')
    (project / "alias.txt").symlink_to(legacy)

    def invoke(**changes):
        runner.run(options(mode="harness", **changes), print, cancel)
        config = json.loads(proc.stdin.write.call_args.args[0])["config"]
        config["runtime"].update(workspace=str(project), print_transcript=False)
        agent = FeedbackLoopAgent(config_from_dict(config, runner.root))
        agent.initialize()
        snapshot = agent.context.initial_workspace_context_for_prompt()
        agent.impl_client = Mock(spec=["chat"])
        agent.impl_client.chat.return_value = "current implementation"
        agent.feedback_client = Mock(spec=["chat"])
        agent.feedback_client.chat.return_value = "current review"
        agent.model_turns.implementation_chat(json.dumps(snapshot))
        agent.model_turns.feedback_chat("review this work: " + json.dumps(snapshot))
        return agent

    previous = invoke(prompt="private local prompt")
    previous.conversation.append("user", "private tool output")
    earlier_audit = previous.conversation.full_path.read_bytes()
    fresh = invoke(prompt="new request", external=external)
    assert (fresh.config.implementation_model.base_url == runner.external) == external
    followup = invoke(
        prompt="explicit follow-up",
        external=external,
        history=[{"role": "user", "content": "selected prior turn"}],
    )
    for agent in (fresh, followup):
        for model_client in (agent.impl_client, agent.feedback_client):
            messages = json.dumps(model_client.chat.call_args.args[0])
            assert "legacy instruction" not in messages
            assert "private local prompt" not in messages
            assert "private tool output" not in messages
            assert "persistent artifact" in messages
            assert ("new request" in messages) == (agent is fresh)
            assert ("selected prior turn" in messages) == (agent is followup)
    assert previous.conversation.full_path.read_bytes() == earlier_audit


def test_cuda_only_grants_gpu_to_the_managed_model(controller, monkeypatch):
    runner, cancel, _ = controller
    monkeypatch.setenv("PARANOID_DEVICE", "nvidia")
    monkeypatch.setenv("PARANOID_ENGINE", "test-cuda-image")
    runner.run(options(**PRESETS["12"]), print, cancel)
    model, worker = [
        c.args for c in runtime.docker.call_args_list if c.args[0] == "create"
    ]
    assert model[model.index("--gpus") + 1] == "all"
    assert "test-cuda-image" in model and "--memory=28g" in model
    assert model[model.index("--moe-cache-mib") + 1] == "5120"
    assert "--cpu-moe" in model and "--n-cpu-moe" not in model
    assert not any(arg.startswith("--device") for arg in model)
    assert "--gpus" not in worker


@pytest.mark.parametrize(
    "tier,cache,count", [(8, 3072, 36), (12, 5120, 28), (16, 8704, 20)]
)
def test_hybrid_tiers_share_weights_but_split_experts_by_backend(tier, cache, count):
    preset = PRESETS[str(tier)]
    assert preset["file"] == PRESETS["12"]["file"] and preset["lazy"]
    assert preset["mtp"]
    for device in ("cpu", "amd", "nvidia"):
        args = runtime.placement_args(preset, device)
        assert "per_layer_token_embd=CPU" in args and "--lazy-mode" in args
        if device == "nvidia":
            assert args[args.index("--moe-cache-mib") + 1] == str(cache)
            assert "--cpu-moe" in args
        elif device == "amd":
            assert "--moe-cache-mib" not in args
            assert args[args.index("--n-cpu-moe") + 1] == str(count)
        else:
            assert not any("moe" in arg for arg in args)


def test_cuda_stats_share_bounded_samples_and_survive_teardown(monkeypatch):
    monkeypatch.setenv("PARANOID_DEVICE", "nvidia")
    probe = Mock(return_value="78, 4096, 16380\n")
    monkeypatch.setattr(subprocess, "check_output", probe)
    stats = RunStats({}, "nvidia")
    for reading in (
        stats.snapshot(container="model-id"),
        stats.snapshot(container="model-id"),
        stats.snapshot(finished=True),
    ):
        assert reading["machine"]["gpu"] == 78
        assert reading["machine"]["vram_used"] == 4 * 1024**3
        assert reading["machine"]["vram_total"] == 16380 * 1024**2
    RunStats({}, "amd").snapshot(container="other")
    RunStats({"external": True}, "nvidia").snapshot(container="other")
    probe.assert_called_once()
    assert probe.call_args.args[0][:4] == ["docker", "exec", "model-id", "nvidia-smi"]
    assert probe.call_args.kwargs["timeout"] == 1
    stats.next_sample = 0
    probe.side_effect = subprocess.CalledProcessError(1, "exec")
    stats.snapshot(container="disappearing-model-id")
    assert stats.snapshot(finished=True)["machine"]["gpu"] == 78


@pytest.mark.parametrize("missing", ["N/A", "", "110, 1, 3", subprocess.TimeoutExpired("gpu", 1)])
def test_missing_gpu_readings_are_not_zero_or_fatal(monkeypatch, missing):
    monkeypatch.setenv("PARANOID_DEVICE", "nvidia")
    monkeypatch.setattr(subprocess, "check_output", Mock(side_effect=[missing]))
    stats = RunStats({}, "nvidia")
    assert "gpu" not in stats.snapshot(container="model-id")["machine"]


def test_vulkan_ssd_layers_and_separate_draft_head(controller):
    runner, cancel, _ = controller
    runner.run(options(**{**PRESETS["24"], "layers": 32}), print, cancel)
    args = next(c.args for c in runtime.docker.call_args_list if c.args[0] == "create")
    assert args[args.index("--load-mode") + 1] == "mmap"
    assert args[args.index("--lazy-mode") + 1] == "on"
    assert args[args.index("--n-gpu-layers") + 1] == "32"
    runtime.docker.reset_mock()
    runner.run(options(**PRESETS["Gemma"], lazy=False), print, cancel)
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
        ({"mode": "direct-tools", "tool_limit": 0}, "tool_limit"),
        ({"mode": "direct-tools", "tool_limit": False}, "tool_limit"),
        ({"mode": "direct-tools", "tool_limit": 1.2}, "tool_limit"),
        ({"mode": "tools-typo"}, "Unknown mode"),
    ]:
        with pytest.raises(ValueError, match=msg):
            runner.validate(options(**changes))
    with pytest.raises(ValueError, match="Manage models"):
        Controller(runner.root, runner).action("run", options(file="unknown.gguf"))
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
    runtime.stop.assert_called_once_with("new-engine-id", graceful=True)
    assert runner.local.container is None


@pytest.mark.parametrize("code, message", [(3, "resolve every step"), (137, "memory")])
def test_incomplete_task_is_not_reported_as_success(controller, code, message):
    runner, cancel, proc = controller
    proc.wait.return_value = code
    with pytest.raises(RuntimeError, match=message):
        runner.run(options(mode="harness"), print, cancel)


def test_last_approach_preserves_completed_work_and_the_gap(controller, monkeypatch, tmp_path, capsys):
    from test_feedback_agent import ScriptedClient

    runner, cancel, proc = controller
    data = options(mode="harness", retries=1)
    config = runtime.configure(data, "http://local/v1")["config"]
    config["runtime"].update(workspace=str(tmp_path / "project"), print_transcript=False)
    reviewer = ScriptedClient([json.dumps({
        "decision": "retry_with_new_approach",
        "summary": "The offline case is unverified.",
        "recommended_next_approach": "Repeat with the network disconnected.",
        "evidence_reviewed": ["a1:final_review:summary"],
    })])
    agent = FeedbackLoopAgent(config_from_dict(config, tmp_path), feedback_client=reviewer)
    agent.plan_steps = [{"id": "S1", "title": "Build the client", "status": "pending"}]
    passed = Mock(return_value={"status": "resolved"})
    agent.discovery.web_research_phase = agent.discovery.analysis_phase = passed
    agent.planning.requirements_refinement_phase = agent.planning.plan_validation_phase = passed

    def implement(step, **kwargs):
        step["status"] = "resolved"
        return {"step_id": step["id"], "status": "resolved", "attempts": []}

    agent.implementation.implementation_loop_for_step = implement
    agent.completion.final_review_phase = Mock(return_value={
        "status": "resolved", "iterations": [{"review": {"summary": "Build passed."}}],
    })
    summary = agent.run()
    assert len(reviewer.calls) == 1
    prompt = reviewer.calls[0]["messages"][-1]["content"]
    assert "No attempts remain" in prompt and "retry_with_new_approach" not in prompt
    assert len(summary["approach_history"]) == 1
    assert summary["final_status"] == "partial"
    assert summary["approach_review"]["decision"] == "stop_unresolved"
    report = cli._final_answer(summary)
    assert "limit" in report and "Build the client" in report and "Build passed." in report
    assert "offline case is unverified" in report and "network disconnected" in report
    assert report in (agent.workspace / "PLAN.md").read_text()
    assert "approach_limit" in agent.conversation.full_path.read_text()

    # Replay the worker output through the controller and the answer-only CLI.
    monkeypatch.setattr(cli, "FeedbackLoopAgent", Mock(return_value=Mock(run=lambda: summary)))
    from feedback_agent import telemetry
    monkeypatch.setattr(telemetry, "_tag", "[metrics:test]")
    monkeypatch.setattr(runtime.secrets, "token_hex", lambda _: "test")
    proc.wait.return_value = cli.run(agent.config, report_incomplete=True)
    proc.stdout = capsys.readouterr().out.splitlines(keepends=True)
    app = Controller(runner.root, runner)
    app.execute("run", data, "last")
    result = app.conversations.read("last")
    assert app.status == result["status"] == "Partial"
    assert report == result["answer"]
    assert report in (app.history / "last.log").read_text()
    assert app.conversations.prior_turns("last", data)[-1]["content"] == report
    monkeypatch.setattr(client, "call", Mock(side_effect=[
        {"id": "last"},
        {"active": "", "status": "Partial"}, result,
    ]))
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "--harness", "--answer-only", "check"])
    assert client.main() == 3
    assert capsys.readouterr().out.strip() == report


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
    assert "reasoning_budget" not in body
    if budget:
        assert body["reasoning_budget_tokens"] == budget
    else:
        assert "reasoning_budget_tokens" not in body
    out = capsys.readouterr().out
    assert all(value in out for value in ("trace", "answer", "32.1 tokens/s", "42"))


def test_conflicting_cli_modes_cannot_dispatch(monkeypatch):
    service = Mock()
    monkeypatch.setattr(client, "call", service)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "--harness", "--direct-tools", "request"])
    with pytest.raises(SystemExit) as error:
        client.main()
    assert error.value.code == 2
    service.assert_not_called()


@pytest.mark.parametrize("mode", ["direct", "harness", "direct-tools"])
def test_service_cli_forwards_presets_and_permissions(monkeypatch, mode, controller):
    extra = [] if mode == "direct" else ["--" + mode, "--scratch", "--offline"]
    service = Mock(
        side_effect=[
            {"id": "job"},
            {"active": None, "status": "Finished"},
            {"text": "response", "size": 8, "more": False},
        ]
    )
    monkeypatch.setattr(client, "call", service)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "request", *extra])
    assert client.main() == 0
    app = Controller(controller[0].root, controller[0])
    app.start = Mock()
    app.action(*service.call_args_list[0].args)
    route, job = app.start.call_args.args
    assert (route, job["file"], job["prompt"]) == (
        "run",
        PRESETS["48"]["file"],
        "request",
    )
    assert job["mode"] == mode
    assert job["access"] == job["internet"] == (not extra)
    assert runtime.thinking_level(job) == "xhigh"
    configured = runtime.configure(job, "http://inference/v1")["config"]["implementation_model"]
    assert configured["reasoning_budget_tokens"] == 8192
    assert configured["critical_reasoning_budget_tokens"] == 16384


def test_trusted_capabilities_follow_new_weights_not_a_model_name(monkeypatch):
    from paranoid_ai.catalog import drafts, image_context, min_p, projector

    preset = dict(PRESETS["48"], file="unknown.gguf", repo="org/new", mtp=False,
                  dflash=True, drafts=6, projector="camera.gguf", min_p=0.012,
                  image_context=98304, isolated=True)
    monkeypatch.setitem(PRESETS, "custom-label", preset)
    saved = runtime.model_settings(preset)
    assert image_context(saved["file"], 200000) == 98304
    assert projector(saved["file"])[:2] == ("org/new", "camera.gguf")
    assert min_p(saved["file"]) == 0.012 and drafts(saved) == 6
    with pytest.raises(ValueError, match="MTP"):
        runtime.model_settings(dict(saved, mtp=True))
    with pytest.raises(ValueError, match="DFlash"):
        runtime.model_settings(dict(saved, file="untrusted.gguf"))
    with pytest.raises(ValueError, match="memory tier"):
        runtime.model_settings(dict(saved, vram=12, placement={"cpu_moe": 3}))


def test_cli_applies_builtin_isolation_to_saved_alias_and_sends_skill_ids(monkeypatch, controller):
    controller = Controller(controller[0].root, controller[0])
    preset = dict(PRESETS["48"], file="restricted.gguf", isolated=True)
    monkeypatch.setitem(PRESETS, "restricted", preset)
    controller.action("preset", {"name": "alias", "settings": preset})
    service = Mock(side_effect=[{"id": "job"}, {"active": None, "status": "Finished"},
                                {"answer": "ok", "status": "Finished"}])
    monkeypatch.setattr(client, "call", service)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "test", "--harness", "--preset", "alias", "--settings", "-"])
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"skills": ["test-dotnet"], "thinking": "low"}'))
    assert client.main() == 0
    controller.start = Mock()
    controller.action(*service.call_args_list[0].args)
    job = controller.start.call_args.args[1]
    assert not job["access"] and not job["internet"]
    assert job["skills"] == ["test-dotnet"]
    assert job["thinking"] == "low"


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
