"""Controller and CLI downloads with small, verifiable stand-ins for GGUF shards."""

import concurrent.futures
import hashlib
import json
import os
import random
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest
import requests

from paranoid_ai.catalog import DRAFT_FILES, HEAD_OWNERS, PRESETS, Catalog, model_files
from paranoid_ai.server import Controller
from web_support import Fake


class Hub:
    def __init__(self, preset, stream=None):
        self.preset = PRESETS[preset]
        self.files = {}
        self.stream = stream
        self.calls = []
        for i, part in enumerate(model_files(self.preset["file"])):
            remote = (
                DRAFT_FILES[self.preset["file"]]
                if part in HEAD_OWNERS
                else self.preset.get("folder", "") + part
            )
            self.files[remote] = b"GGUF" + bytes([i]) * 96

    def __call__(self, url, headers, **kwargs):
        response = requests.Response()
        response.status_code = 200
        if "/api/models/" in url:
            assert url.endswith("/" + self.preset["repo"] + "?blobs=true")
            response._content = json.dumps(
                {
                    "sha": "revision",
                    "siblings": [
                        dict(
                            rfilename=k,
                            lfs=dict(size=len(v), sha256=hashlib.sha256(v).hexdigest()),
                        )
                        for k, v in self.files.items()
                    ],
                }
            ).encode()
            return response
        remote = url.split("/resolve/revision/")[1]
        blob = self.files[remote]
        offset = int(headers["Range"][6:-1])
        self.calls.append((remote, offset))
        response.status_code = 206
        response.headers["Content-Range"] = (
            f"bytes {offset}-{len(blob) - 1}/{len(blob)}"
        )
        response._content = blob[offset:]
        response._content_consumed = True
        if self.stream:
            self.stream(response, len(self.calls))
        return response


@pytest.mark.parametrize("seed", range(20))
def test_corrupt_or_interrupted_transfer_never_publishes_unverified_parts(
    tmp_path, monkeypatch, seed
):
    rng = random.Random(seed)
    profile = ("8", "Original", "Glimmer", "ultra-small-simple")[seed % 4]
    preset = PRESETS[profile]
    catalog = Catalog(tmp_path)
    tmp = (catalog.models / preset["file"]).with_suffix(".partial")
    kind = seed % 5
    size = rng.randint(1, 99)
    tmp.write_bytes(b"x" * (size if kind < 3 else 100 if kind == 3 else 101))

    def interrupt(response, count):
        if count == 1:
            if kind == 0:
                response.headers["Content-Range"] = "bytes 0-99/100"
            if kind == 1:
                response.status_code = 416
            if kind == 2:
                response.status_code = (
                    200  # Range ignored; overwrite instead of appending.
                )
                response._content = next(iter(hub.files.values()))

    hub = Hub(profile, interrupt)
    monkeypatch.setattr(requests, "get", hub)
    catalog.download(catalog.required_download(preset), Mock(), threading.Event())
    assert catalog.installed() == [preset["file"]]
    assert not tmp.exists()
    for part, data in zip(model_files(preset["file"]), hub.files.values(), strict=True):
        assert (catalog.models / part).read_bytes() == data
    assert hub.calls[0][1] == (size if kind < 3 else 0)
    assert len(hub.calls) == len(hub.files) + (kind in (0, 1))


def task(preset="12"):
    return dict(
        PRESETS[preset],
        mode="direct",
        project="demo",
        prompt="hello",
        internet=False,
        access=False,
        top_k=20,
        repo="ignored/wrong",
    )


def wait_idle(app):
    until = time.monotonic() + 6
    while app.active and time.monotonic() < until:
        time.sleep(0.01)
    assert not app.active


def test_racing_tabs_one_download_one_task_and_reuse_across_tiers(
    tmp_path, monkeypatch
):
    app = Controller(tmp_path, Fake())
    app.runtime.run = Mock(return_value="result")
    started = threading.Event()
    release = threading.Event()

    def stream(response, count):
        if count == 1:
            started.set()
            assert release.wait(5)

    hub = Hub("12", stream)
    monkeypatch.setattr(requests, "get", hub)

    def start(i):
        try:
            return app.action("run", task())["id"]
        except ValueError as exc:
            assert "already running" in str(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        accepted = list(filter(None, pool.map(start, range(32))))
    assert started.wait(2)
    assert accepted == [app.active]
    assert app.info()["transfer"]["queued"]
    assert "hello" not in app.pending_download.read_text()
    with pytest.raises(ValueError, match="already running"):
        app.action("download", PRESETS["Glimmer"])
    with pytest.raises(ValueError, match="current task"):
        app.action("remove", PRESETS["12"])
    release.set()
    wait_idle(app)
    assert app.status == "Finished", app.error
    app.runtime.run.assert_called_once()
    assert not app.pending_download.exists() and not app.pending_task.exists()
    restarted = Controller(tmp_path, Fake())
    restarted.setup("auto")
    restarted.action("run", task("16"))
    wait_idle(restarted)
    assert restarted.runtime.data["vram"] == 16 and len(hub.calls) == 2


def test_pause_at_install_boundary_and_stop_cannot_dispatch_or_control_next_job(
    tmp_path, monkeypatch
):
    app = Controller(tmp_path, Fake())
    app.runtime.run = Mock()
    release = threading.Event()
    finished = threading.Event()

    def install(data, log, cancel, *, transfer):
        assert release.wait(3)
        finished.set()

    monkeypatch.setattr(app.catalog, "download", install)
    first = app.action("run", task())
    rng = random.Random(831)
    for command in [rng.choice(["pause", "resume"]) for _ in range(60)] + ["pause"]:
        app.action(command, first)
        assert app.info()["transfer"]["paused"] == (command == "pause")
    release.set()
    assert finished.wait(2)
    app.action("stop", first)
    wait_idle(app)
    assert app.status == "Stopped"
    release.clear()
    second = app.action("run", task())
    for command in ("pause", "resume"):
        with pytest.raises(ValueError, match="no longer active"):
            app.action(command, first)
    app.action("stop", first)
    assert app.active == second["id"] and not app.cancel.is_set()
    app.action("stop", second)
    release.set()
    wait_idle(app)
    app.runtime.run.assert_not_called()


def test_cli_first_prompt_resumes_after_socket_loss_and_keeps_stdout_clean(
    service, monkeypatch
):
    app, url = service
    app.runtime.run = Mock(return_value="final")

    def disconnect(response, count):
        def chunks(size):
            yield response.content[:33]
            raise requests.ConnectionError("simulated disconnect")

        if count == 1:
            response.iter_content = chunks

    hub = Hub("ultra-small-simple", disconnect)
    monkeypatch.setattr(requests, "get", hub)
    for attempt in range(2):
        result = subprocess.run(
            [sys.executable, "-m", "paranoid_ai", "--settings", "-", "hello"],
            env=dict(
                os.environ, PARANOID_KEY=app.key, PARANOID_CLI_PORT=url.split(":")[-1]
            ),
            input='{"preset":"ultra-small-simple","mode":"harness"}',
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert result.returncode == 0 and result.stdout == "final\n", result.stderr
        if attempt == 0:
            assert "Reconnecting" in result.stderr
        assert [start for _, start in hub.calls] == [0, 33, 0]
    assert app.runtime.run.call_count == 2


def test_failed_connection_retains_partial_and_no_automatic_restart(
    tmp_path, monkeypatch
):
    app = Controller(tmp_path, Fake())
    app.runtime.run = Mock()

    def drop(response, count):
        raise requests.Timeout("private transport details")

    hub = Hub("12", drop)
    tmp = (app.catalog.models / PRESETS["12"]["file"]).with_suffix(".partial")
    tmp.write_bytes(next(iter(hub.files.values()))[:12])
    monkeypatch.setattr(requests, "get", hub)
    app.action("run", task())
    wait_idle(app)
    assert "Connection lost" in app.error and len(hub.calls) == 3
    assert "private" not in app.error
    app.runtime.run.assert_not_called()
    restarted = Controller(tmp_path, Fake())
    restarted.setup("auto")
    assert restarted.download_issue and not restarted.active
    assert len(hub.calls) == 3
    assert len(tmp.read_bytes()) == 12
    hub.stream = None
    restarted.action("run", task())
    wait_idle(restarted)
    assert restarted.status == "Finished" and not restarted.download_issue
    assert [offset for _, offset in hub.calls] == [12, 12, 12, 12, 0]


def test_cancel_while_server_ignores_range_keeps_previous_bytes(tmp_path, monkeypatch):
    app = Controller(tmp_path, Fake())
    app.runtime.run = Mock()

    def cancel(response, count):
        response.status_code = 200
        app.stop(app.active)

    hub = Hub("12", cancel)
    tmp = (app.catalog.models / PRESETS["12"]["file"]).with_suffix(".partial")
    tmp.write_bytes(b"GGUF")
    monkeypatch.setattr(requests, "get", hub)
    app.action("run", task())
    wait_idle(app)
    assert app.status == "Stopped" and tmp.read_bytes() == b"GGUF"
    app.runtime.run.assert_not_called()


def test_socket_eof_and_retry_reassemble_verified_file_over_http(tmp_path, monkeypatch):
    data = b"GGUF" + bytes(range(256)) * 8000
    positions = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/"):
                metadata = dict(
                    sha="pin",
                    siblings=[
                        dict(
                            rfilename="model.gguf",
                            lfs=dict(
                                sha256=hashlib.sha256(data).hexdigest(), size=len(data)
                            ),
                        )
                    ],
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(metadata).encode())
                return
            start = int(self.headers["Range"][6:-1])
            positions.append(start)
            self.send_response(206)
            self.send_header("Content-Length", str(len(data) - start))
            self.send_header(
                "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
            )
            self.end_headers()
            # End the first response in the middle of a write unit. The client
            # can only safely request the bytes after its last persisted chunk.
            self.wfile.write(data[start:] if start else data[:1_250_000])
            self.close_connection = True

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as origin:
        real_get = requests.get

        def local(url, **kwargs):
            assert url.startswith("https://huggingface.co/")
            return real_get(
                url.replace(
                    "https://huggingface.co", f"http://127.0.0.1:{origin.server_port}"
                ),
                **kwargs,
            )

        monkeypatch.setattr(requests, "get", local)
        server = threading.Thread(target=origin.serve_forever)
        server.start()
        try:
            catalog = Catalog(tmp_path)
            catalog.download(
                dict(repo="local/model", file="model.gguf"), Mock(), threading.Event()
            )
            assert (catalog.models / "model.gguf").read_bytes() == data
            assert positions == [0, 2**20]
        finally:
            origin.shutdown()
            server.join()


def test_first_image_model_and_vision_share_one_install_and_pause(
    tmp_path, monkeypatch
):
    from paranoid_ai.catalog import projector

    app = Controller(tmp_path, Fake())
    app.runtime.run = Mock(return_value="done")
    seen = threading.Event()
    release = threading.Event()
    data = dict(task(), images=["image"], internet=True)
    _, remote, alias = projector(data["file"])
    with pytest.raises(ValueError, match="vision adapter"):
        app.catalog.required_download(dict(data, internet=False))

    def pause(response, count):
        if count == 3:
            app.action("pause", {"id": app.active})
            seen.set()
            assert release.wait(5)

    hub = Hub("12", pause)
    hub.files[remote] = b"GGUF" + bytes(44)
    monkeypatch.setattr(requests, "get", hub)
    ident = app.start("run", data)
    assert seen.wait(3)
    transfer = app.info()["transfer"]
    assert transfer["paused"] and transfer["file"] == remote
    assert transfer["part"] == transfer["parts"] == 3
    assert json.loads(app.pending_download.read_text())["vision"] is True
    app.runtime.run.assert_not_called()
    release.set()
    app.action("resume", ident)
    wait_idle(app)
    assert (app.catalog.models / alias).read_bytes() == hub.files[remote]
    assert app.catalog.required_download(dict(data, internet=False)) is None
    app.runtime.run.assert_called_once()


def test_restart_while_downloading_recovers_without_replaying_prompt(
    tmp_path, monkeypatch
):
    app = Controller(tmp_path, Fake())
    data = app.catalog.required_download(task())
    app.pending_task.write_text("interrupted")
    app.pending_download.write_text(json.dumps(dict(data, id="interrupted")))
    (app.history / "interrupted.log").write_text("===== You =====\nOriginal request\n")
    restarted = Controller(tmp_path, Fake())
    restarted.runtime.recover = Mock()
    restarted.runtime.run = Mock()
    fetch = Mock(side_effect=AssertionError("unexpected download"))
    monkeypatch.setattr(requests, "get", fetch)
    restarted.recover()
    restarted.setup("none")
    assert not restarted.active and not restarted.pending_task.exists()
    assert restarted.info()["download_issue"]["file"] == data["file"]
    assert restarted.status == "Stopped"
    restarted.runtime.run.assert_not_called()
    fetch.assert_not_called()


def test_only_saved_custom_hub_source_can_be_reinstalled(tmp_path, monkeypatch):
    app = Controller(tmp_path, Fake())
    custom = dict(task(), file="custom.gguf", repo="owner/custom", folder="Q4/")
    custom.pop("vram")
    with pytest.raises(ValueError, match="Manage models"):
        app.action("run", custom)
    app.action("preset", {"name": "mine", "settings": custom})
    for mismatch in [dict(repo="other/custom"), dict(folder="Q3/")]:
        with pytest.raises(ValueError, match="Manage models"):
            app.action("run", {**custom, **mismatch})
    source = app.catalog.required_download(custom, app.saved)
    assert source == dict(file="Q4/custom.gguf", repo="owner/custom")
    assert app.catalog.required_download(dict(custom, external=True), app.saved) is None


def test_cli_uses_sole_uploaded_model_without_fetching_an_unrelated_default(
    service, monkeypatch
):
    app, url = service
    for part in app.catalog.models.glob("*.gguf"):
        part.unlink()
    (app.catalog.models / "custom.gguf").write_bytes(b"GGUF" + bytes(40))
    app.setup("none")
    app.runtime.run = Mock(return_value="local")
    fetch = Mock(side_effect=AssertionError("unexpected download"))
    monkeypatch.setattr(requests, "get", fetch)
    result = subprocess.run(
        [sys.executable, "-m", "paranoid_ai", "--answer-only", "hello"],
        env=dict(
            os.environ, PARANOID_KEY=app.key, PARANOID_CLI_PORT=url.split(":")[-1]
        ),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0 and result.stdout == "local\n", result.stderr
    assert app.runtime.run.call_args.args[0]["file"] == "custom.gguf"
    fetch.assert_not_called()
