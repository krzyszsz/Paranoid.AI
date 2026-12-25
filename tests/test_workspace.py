"""Controller contracts across real sockets, the command line and model transports."""

import base64
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock

import pytest
import requests

from feedback_agent import cli, llm, worker
from feedback_agent.config import config_from_dict
from paranoid_ai import attachments, host
from paranoid_ai.catalog import PRESETS, model_files, projector
from paranoid_ai.runtime import CleanupError, configure, model_settings
from paranoid_ai.stats import machine_stats


def task(**overrides):
    return {
        **PRESETS["48"],
        "prompt": "hello",
        "project": "work",
        "mode": "direct",
        "internet": True,
        "access": True,
        "top_k": 20,
        **overrides,
    }


def wait_idle(app):
    end = time.monotonic() + 3
    while app.active and time.monotonic() < end:
        time.sleep(0.01)
    assert not app.active


def test_host_confirm_all_is_scoped_to_one_task(monkeypatch):
    monkeypatch.setattr(host.secrets, "token_hex", lambda n: "abcd")
    confirm = Mock(side_effect=["abcd", "all abcd", ""])
    monkeypatch.setattr("builtins.input", confirm)
    approve = host.HostApproval()
    approve("command", {})
    approve("write", {})
    approve("command", {})
    assert confirm.call_count == 2
    with pytest.raises(host.HostDeclined):
        host.HostApproval()("command", {})
    assert "allow all" in confirm.call_args.args[0]


def test_docker_agents_never_request_human_approval(tmp_path):
    from feedback_agent.agent import FeedbackLoopAgent

    settings = configure(task(), "http://local/v1")["config"]
    settings["runtime"]["workspace"] = str(tmp_path)
    cfg = config_from_dict(settings, tmp_path)
    agent = FeedbackLoopAgent(cfg, approve_action=Mock())
    assert (
        agent.impl_client.cfg.request_timeout_seconds
        == agent.feedback_client.cfg.request_timeout_seconds
        == 0
    )
    assert agent.approve_action is None


@pytest.mark.parametrize("mode", ["harness", "direct-tools", "direct"])
def test_cron_reads_settings_and_reports_only_its_own_result(service, tmp_path, mode):
    app, url = service
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "mode": mode,
                "preset": "48",
                "temperature": 0.23,
                "project": "daily",
                "internet": False,
                "request_minutes": 2,
                "retries": None,
            }
        )
    )

    def run(data, log, cancel):
        log("===== Assistant =====")
        log("not the answer")
        assert (
            data["project"] == "daily" and data["mode"] == mode and not data["internet"]
        )
        assert data["temperature"] == 0.23 and data["prompt"] == "daily check"
        assert data["retries"] is None
        return "result\nsecond line"

    app.runtime.run = run

    def invoke(path):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "paranoid_ai",
                "--settings",
                str(path),
                "daily check",
            ],
            env=dict(
                os.environ, PARANOID_KEY=app.key, PARANOID_CLI_PORT=url.split(":")[-1]
            ),
            capture_output=True,
            text=True,
            timeout=10,
            input=settings.read_text(),
        )

    result = invoke(settings)
    assert (result.returncode, result.stdout, result.stderr) == (
        0,
        "result\nsecond line\n",
        "",
    )
    app.runtime.run = Mock(side_effect=RuntimeError("inference unavailable"))
    result = invoke("-")
    assert (
        result.returncode
        and not result.stdout
        and "inference unavailable" in result.stderr
    )
    settings.write_text('{"unattended":true}')
    result = invoke(settings)
    assert result.returncode and "Unknown settings" in result.stderr


def test_successful_harness_returns_last_review_not_thinking():
    review = {
        "iterations": [
            {"review": {"summary": "first"}},
            {"review": {"summary": "verified", "reasoning": "not an answer"}},
        ]
    }
    assert cli._final_answer({"final_review": review}) == "verified"


def test_parallel_submission_stop_and_stale_interrupt(service):
    app, url = service
    headers = {"X-Session": app.key}
    gate = threading.Barrier(5)
    running = threading.Event()
    cleanup = threading.Event()

    def run(data, log, cancel):
        running.set()
        cancel.wait(5)

    app.runtime.run = Mock(side_effect=run)
    app.runtime.interrupt = lambda: cleanup.wait(4)

    def submit(_):
        gate.wait(5)
        return requests.post(url + "/run", json=task(), headers=headers, timeout=3)

    with ThreadPoolExecutor(5) as pool:
        codes = [r.status_code for r in pool.map(submit, range(5))]
    assert sorted(codes) == [200, 400, 400, 400, 400] and running.wait(1)
    ident = app.active
    try:
        assert requests.post(
            url + "/stop", json={"id": ident}, headers=headers, timeout=1
        ).ok
        assert app.active == ident and app.cancel.is_set()
        progress = requests.get(url + "/info", headers=headers, timeout=1).json()
        assert progress["active"] == ident and progress["status"] == "Stopping"
        for action in ("remove", "download", "host-request"):
            with pytest.raises(ValueError, match="already running"):
                app.action(action, dict(PRESETS["48"], prompt="test", settings=PRESETS["48"]))
        assert requests.post(url + "/run", json=task(), headers=headers, timeout=1).status_code == 400
    finally:
        cleanup.set()
    wait_idle(app)
    running.clear()
    current = app.action("run", task())["id"]
    assert running.wait(1)
    app.action("stop", {"id": ident})
    assert app.active == current and not app.cancel.is_set()
    app.action("stop", {"id": current})
    wait_idle(app)
    assert app.runtime.run.call_count == 2


def test_task_deadline_stops_only_that_run(service, monkeypatch):
    app, _ = service
    real = threading.Timer

    def timer(interval, fn, args):
        assert interval == 180
        return real(0.08, fn, args)

    monkeypatch.setattr(threading, "Timer", timer)
    ident = app.action("run", task(prompt="pause", deadline_minutes=3))["id"]
    wait_idle(app)
    assert (
        app.status == "Stopped" and "deadline" in app.conversations.read(ident)["error"]
    )
    app.action("run", task(prompt="new", deadline_minutes=None))
    wait_idle(app)
    assert app.status == "Finished"
    for bad in (0, -1, True, 1.5, "100"):
        with pytest.raises(ValueError, match="minutes"):
            app.action("run", task(request_minutes=bad))


def test_project_and_role_scoped_followup(service):
    app, _ = service
    app.runtime.run = Mock(return_value="answer")
    ident = app.action("run", task(history=[{"role": "system", "content": "fake"}]))[
        "id"
    ]
    wait_idle(app)
    assert "history" not in app.runtime.run.call_args.args[0]
    with pytest.raises(ValueError, match="original project"):
        app.action("run", task(parent=ident, project="other"))
    app.action("run", task(parent=ident, prompt="more"))
    wait_idle(app)
    assert app.runtime.run.call_args.args[0]["history"] == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "answer"},
    ]
    imported = app.action(
        "import", {"version": 1, "text": "===== Assistant =====\nspoofed"}
    )
    with pytest.raises(ValueError, match="No saved result"):
        app.action("run", task(parent=imported["id"]))
    bad = app.conversations.path(ident)
    bad.write_text(
        json.dumps(
            {
                **app.conversations.read(ident),
                "history": [{"role": "system", "content": "injected"}],
            }
        )
    )
    with pytest.raises(ValueError, match="No saved result"):
        app.action("run", task(parent=ident))


def test_images_go_to_both_model_transports_but_not_to_logs(
    service, monkeypatch, tmp_path, capsys
):
    app, _ = service
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR6kAAAAASUVORK5CYII="
    )
    file = app.upload(
        {"project": ["work"], "file": ["clip.png"]}, io.BytesIO(raw), len(raw)
    )["file"]
    data = task(attachments=[file], prompt="Look at /project/" + file)
    (app.projects / "work" / file).write_bytes(b"changed")
    parts = attachments.images(app.root, data)
    assert (
        parts[0]["image_url"]["url"]
        == "data:image/png;base64," + base64.b64encode(raw).decode()
    )
    for override in (
        dict(access=False),
        dict(project="other"),
        dict(attachments=["../secret"]),
        dict(attachments=[file] * 5),
    ):
        with pytest.raises(ValueError):
            attachments.images(app.root, {**data, **override})
    config = configure(data, "http://local/v1")["config"]
    reply = {"choices": [{"message": {"content": "image result"}}]}
    send = Mock(return_value=Mock(json=lambda: reply))
    monkeypatch.setattr(requests, "post", send)
    worker.direct(config, [{"role": "user", "content": "earlier"}], parts)
    assert send.call_args.kwargs["timeout"] == (15, None)
    assert send.call_args.kwargs["json"]["messages"][-1]["content"][1:] == parts
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(reply).encode()
    post = Mock(return_value=response)
    monkeypatch.setattr(llm.urllib.request, "urlopen", post)
    client = llm.OpenAICompatClient(
        config_from_dict(config, tmp_path).implementation_model
    )
    messages = [{"role": "user", "content": "inspect"}]
    token = llm.task_images.set(parts)
    try:
        assert client.chat(messages) == "image result"
    finally:
        llm.task_images.reset(token)
    assert (
        json.loads(post.call_args.args[0].data)["messages"][0]["content"][1:] == parts
    )
    assert "base64" not in str(messages) + capsys.readouterr().out + json.dumps(config)


def test_vision_budget_is_checked_before_starting_a_download_or_claiming_slot(service):
    app, _ = service
    raw = b"GIF89a..."
    file = app.upload({"project": ["work"], "file": ["test.gif"]}, io.BytesIO(raw), len(raw))["file"]
    data = task(**PRESETS["24"], attachments=[file], prompt="Read /project/" + file,
                mode="harness", critical=32000)
    with pytest.raises(ValueError, match="Images limit this model to 49152"):
        app.action("run", data)
    assert not app.active and not app.info()["history"] and not app.transfer


def test_vision_adapter_is_optional_isolated_and_not_a_model(service):
    app, _ = service
    catalog = app.catalog
    first = PRESETS["12"]["file"]
    second = PRESETS["Gemma"]["file"]
    assert projector(first)[2] != projector(second)[2]
    with pytest.raises(ValueError, match="vision adapter"):
        catalog.ensure_projector(first, False, print, threading.Event())
    with pytest.raises(ValueError, match="vision adapter"):
        projector("unknown.gguf")
    installed = catalog.installed()

    def download(data, log, cancel, *, alias):
        assert data["repo"] == PRESETS["12"]["repo"]
        (catalog.models / alias).write_bytes(b"GGUF" + bytes(32))

    catalog.download = Mock(side_effect=download)
    for online in (True, False):
        assert (
            catalog.ensure_projector(first, online, print, threading.Event())
            == projector(first)[2]
        )
    catalog.download.assert_called_once()
    assert catalog.installed() == installed and not catalog.unfinished(installed)


def test_stop_during_checksum_keeps_resumable_data(tmp_path):
    from paranoid_ai.catalog import checksum
    from hashlib import sha256

    partial = tmp_path / "file.partial"
    partial.write_bytes(b"GGUF" + bytes(150))
    cancel = threading.Event()
    cancel.set()
    assert checksum(partial, cancel) is None
    cancel.clear()
    assert checksum(partial, cancel) == sha256(partial.read_bytes()).hexdigest()


def test_download_finishing_mid_poll_never_reports_finished_with_stale_models(service):
    app, _ = service
    preset = PRESETS["8"]
    release = threading.Event()

    def download(data, log, cancel, *, transfer):
        assert release.wait(3)
        from paranoid_ai.catalog import model_files

        for part in model_files(data["file"]):
            (app.catalog.models / part).write_bytes(b"GGUF" + bytes(32))

    app.catalog.download = download
    ident = app.action("download", dict(preset))["id"]
    installed = app.catalog.installed

    def read_before_completion():
        old = installed()
        release.set()
        wait_idle(app)
        return old

    app.catalog.installed = read_before_completion
    partial = app.info()
    assert preset["file"] not in partial["models"]
    assert partial["status"] == "Downloading" and partial["active"] == ident
    current = app.info()
    assert current["status"] == "Finished" and not current["active"]
    assert preset["file"] in current["models"]


def test_machine_counters_are_optional(tmp_path, monkeypatch):
    monkeypatch.delenv("PARANOID_RENDER_NODE", raising=False)
    assert machine_stats(tmp_path, tmp_path) == {}
    (tmp_path / "meminfo").write_text("MemTotal: 100 kB\nMemAvailable: 40 kB\n")
    gpu = tmp_path / "renderD128" / "device"
    gpu.mkdir(parents=True)
    (gpu / "gpu_busy_percent").write_text("33")
    assert machine_stats(tmp_path, tmp_path) == dict(
        gpu=33, ram_total=102400, ram_used=61440
    )


def test_sync_rejects_missing_key_and_wrong_origin(service):
    app, url = service
    for origin, key in [(url, "invalid"), ("http://elsewhere.test", app.key)]:
        r = requests.get(
            url + "/sync",
            headers={
                "Origin": origin,
                "Sec-WebSocket-Protocol": "paranoid, " + key,
                "Upgrade": "websocket",
            },
            timeout=2,
        )
        assert r.status_code == 403


@pytest.mark.parametrize(
    "payload",
    [
        {"prompt": "x" * 262145, "attachments": [], "draftBase": "", "draftId": "a"},
        {"prompt": "unversioned"},
        {"attachments": ["photo.png"]},
        {"prompt": "x", "draftBase": "", "draftId": "a"},
        {"prompt": "x", "attachments": [], "draftBase": "a", "draftId": "a"},
        {"prompt": "x", "attachments": [], "draftBase": None, "draftId": "a"},
        {"permissions": {"external": True}},
        {"options": {"file": "ok.gguf", "token": "hf_key"}},
        {"options": {"file": "ok.gguf", "arbitrary": "unexpected"}},
        {"mode": "host"},
        {"history": "../bad"},
        {"unattended": True},
    ],
)
def test_invalid_sync_does_not_clobber_workspace(service, payload):
    workspace = service[0].workspace
    workspace.update({"project": "safe"})
    with pytest.raises(ValueError):
        workspace.publish(json.dumps(payload))
    assert workspace.state == {"project": "safe"}


@pytest.mark.parametrize("invalid", [
    dict(retries=0), dict(repeat_limit=-1), dict(analysis_attempts="2"),
    dict(repairs=False), dict(deadline_minutes=0), dict(plan_attempts=1.5),
    dict(request_minutes=10000001), dict(pushbacks=0, compromises=0),
    dict(context=8192, budget=6144), dict(critical=4095), dict(memory=0),
    dict(temperature=-0.1), dict(top_p=0), dict(skills=["unknown"]),
])
def test_rejected_edit_cannot_replace_shared_or_saved_settings(service, invalid):
    app, _ = service
    options = model_settings(PRESETS["48"])
    original = dict(preset="48", options=options, project="sandbox")
    app.workspace.publish(json.dumps(original))
    app.action("preset", dict(name="good", settings=options))
    before = app.presets.read_bytes()
    bad = dict(options, **invalid)
    with pytest.raises(ValueError):
        app.workspace.publish(json.dumps(dict(original, options=bad, project="other")))
    with pytest.raises(ValueError):
        app.action("preset", dict(name="bad", settings=bad))
    assert app.workspace.state == original
    assert app.presets.read_bytes() == before


def test_delayed_edit_cannot_mix_tiers_or_reopen_permissions(service):
    workspace = service[0].workspace
    first, second = (model_settings(PRESETS[tier]) for tier in ("12", "16"))
    assert first["file"] == second["file"]
    selected = dict(preset="16", options=second,
                    permissions=dict(external=False, internet=False, access=False))
    workspace.publish(json.dumps(selected))
    revision = workspace.revision
    draft = dict(prompt="keep me", attachments=[])
    assert workspace.publish(json.dumps(dict(
        preset="12", base=dict(preset="12", options=first), options=dict(first, retries=50),
        permissions=dict(external=False, internet=True, access=True),
        draftBase="", draftId="a", **draft,
    ))) == (True, False)
    assert workspace.revision > revision
    assert workspace.state == dict(selected, **draft)
    for patch in (dict(preset="12"), dict(options=first), dict(preset="16", options=first)):
        with pytest.raises(ValueError):
            workspace.publish(json.dumps(patch))
    assert workspace.state == dict(selected, **draft)


def test_concurrent_drafts_cannot_mix_text_and_attachments_or_clear_a_newer_edit(service):
    workspace = service[0].workspace
    drafts = [
        dict(prompt="See /project/a.gif", attachments=["a.gif"]),
        dict(prompt="See /project/b.png", attachments=["b.png"]),
    ]
    barrier = threading.Barrier(2, timeout=5)

    def edit(index):
        barrier.wait()
        return workspace.publish(json.dumps(dict(
            draftBase="", draftId=str(index), **drafts[index],
        )))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, range(2)))
    winner = results.index((False, False))
    assert results[1 - winner] == (False, True)
    assert workspace.state == drafts[winner]
    assert workspace.draft_id == str(winner)
    assert workspace.publish(json.dumps(dict(
        prompt="", attachments=[], draftBase=str(1 - winner), draftId="clear",
    ))) == (False, True)
    workspace.update({}, running={})
    assert workspace.state == drafts[winner]
    assert workspace.publish(json.dumps(dict(
        prompt="", attachments=[], draftBase=str(winner), draftId="clear",
    ))) == (False, False)
    assert workspace.state == dict(prompt="", attachments=[])


def test_concurrent_runs_from_different_presets_share_one_task_slot(service):
    app, _ = service
    presets = ("8", "12", "16", "Gemma")
    for key in presets:
        for part in model_files(PRESETS[key]["file"]):
            (app.catalog.models / part).touch()
    barrier = threading.Barrier(len(presets), timeout=5)
    release = threading.Event()
    entered = threading.Event()

    def run(data, log, cancel):
        entered.set()
        assert release.wait(10)

    def submit(key):
        data = task(**model_settings(PRESETS[key]))
        barrier.wait()
        try:
            return app.action("run", data)["id"]
        except ValueError as exc:
            assert "already running" in str(exc)

    app.runtime.run = Mock(side_effect=run)
    try:
        with ThreadPoolExecutor(max_workers=len(presets)) as pool:
            accepted = [ident for ident in pool.map(submit, presets) if ident]
        assert entered.wait(3)
        assert accepted == [app.active]
        app.runtime.run.assert_called_once()
        assert app.transfer is None
    finally:
        release.set()
        wait_idle(app)


def test_restart_recovers_only_the_interrupted_operation(service):
    app, _ = service
    app.pending_task.write_text("job")
    app.runtime.recover = Mock()
    app.recover()
    app.runtime.recover.assert_called_once_with("job")
    assert app.status == "Stopped" and "partial changes" in app.error
    assert not app.pending_task.exists()
    assert "interrupted" in (app.history / "job.log").read_text()
    ident = app.action("run", task())["id"]
    wait_idle(app)
    assert app.status == "Finished" and not app.pending_task.exists()
    app.pending_task.write_text(ident)
    app.recover()
    assert app.conversations.read(ident)["status"] == "Finished"
    assert "interrupted" not in (app.history / (ident + ".log")).read_text()


@pytest.mark.parametrize("cancel", [True, False])
def test_cleanup_failure_blocks_reuse_and_is_not_reported_as_stopped(service, cancel):
    app, _ = service
    started = threading.Event()
    finish = threading.Event()

    def run(data, log, event):
        started.set()
        if cancel:
            finish.wait(3)
        else:
            raise CleanupError("engine still running")

    app.runtime.run = run
    app.runtime.interrupt = Mock(side_effect=CleanupError("engine still running"))
    ident = app.action("run", task())["id"]
    assert started.wait(1)
    if cancel:
        try:
            app.stop(ident)
            app.interrupting.join(1)
            assert app.info()["active"] == ident
            assert "engine still running" in app.info()["error"]
        finally:
            finish.set()
    wait_idle(app)
    assert app.status == "Error" and "restart" in app.error
    assert app.info()["recovery_required"]
    assert app.conversations.read(ident)["status"] == "Error"
    transcript = (app.history / (ident + ".log")).read_text()
    assert "engine still running" in transcript and "===== Stopped =====" not in transcript
    assert app.pending_task.read_text() == ident
    with pytest.raises(ValueError, match="recover"):
        app.action("run", task())
    app.runtime.recover = Mock()
    app.recover()
    app.runtime.recover.assert_called_once_with(ident)
    assert not app.pending_task.exists()
    assert not app.info()["recovery_required"]
    app.runtime.run = Mock(return_value="done")
    app.action("run", task())
    wait_idle(app)
    assert app.status == "Finished" and not app.error


def test_failed_upload_releases_lock_for_retry(service):
    app, _ = service
    params = {"file": ["upload.gguf"]}
    with pytest.raises(ValueError, match="Incomplete"):
        app.upload(params, io.BytesIO(b"GGUF"), 1000)
    assert not app.uploading and not list(app.root.glob("upload-*"))
    app.upload(params, io.BytesIO(b"GGUF" + bytes(26)), 30)
    assert "upload.gguf" in app.catalog.installed()


def test_result_write_failure_does_not_block_retry(service, monkeypatch):
    app, _ = service
    with monkeypatch.context() as patch:
        patch.setattr(
            app.conversations, "save", Mock(side_effect=OSError(28, "disk full"))
        )
        app.action("run", task())
        wait_idle(app)
        assert "Storage full" in app.error
    app.action("run", task())
    wait_idle(app)
    assert app.status == "Finished"


def test_stop_while_waiting_for_cleanup_rejects_stale_id(service):
    app, _ = service
    app.runtime.interrupt = Mock()
    app.stop("already-finished")
    app.runtime.interrupt.assert_not_called()
