"""Use real HTTP transports without sending prompts or test keys off-machine."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from feedback_agent import cli, telemetry, worker
from paranoid_ai.catalog import PRESETS
from paranoid_ai.runtime import External, Runtime, configure


@pytest.fixture
def endpoint():
    class API(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, body=None):
            self.server.received.append((self.path, self.headers, body))
            self.send_response(self.server.code)
            if self.server.code == 302:
                self.send_header("Location", "/untrusted")
            self.end_headers()
            if self.server.code == 200:
                self.wfile.write(b'{"choices":[{"message":{"content":"received"}}]}')
            else:
                self.wfile.write(b'{"error":"do not log test-secret"}')

        def do_POST(self):
            self.respond(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def do_GET(self):
            self.respond()

    with ThreadingHTTPServer(("127.0.0.1", 0), API) as server:
        server.url = f"http://127.0.0.1:{server.server_port}/v1"
        server.received = []
        server.code = 200
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def job_for(server, mode, **auth):
    data = dict(
        PRESETS["48"], external=True, internet=True, access=False,
        prompt="Check", mode=mode, project="example",
        external_api=dict(base_url=server.url + "/chat/completions/", model="lab/code:9b", **auth),
    )
    engine = External(data, "http://unused")
    job = configure(data, engine.endpoint)
    engine.prepare(job)
    assert "test-secret" not in json.dumps(job["config"])
    return job


@pytest.mark.parametrize("mode", ["direct", "harness"])
@pytest.mark.parametrize("header", [None, "Authorization", "X-Api-Key"])
def test_real_chat_transports_share_auth_and_omit_local_parameters(
    endpoint, mode, header, tmp_path, monkeypatch, capsys
):
    auth = dict(header=header, api_key="test-secret") if header else {}
    job = job_for(endpoint, mode, **auth)
    monkeypatch.setattr(telemetry, "_tag", "")
    job["config"]["runtime"]["workspace"] = str(tmp_path)

    def exercise(agent):
        agent.initialize()
        assert agent.impl_client.health_status() == "health=ok http=200"
        agent.model_turns.implementation_chat("inspect")
        agent.model_turns.feedback_chat("review")
        agent.impl_client.chat_for_compaction([{"role": "user", "content": "compact"}])
        return {"final_status": "resolved"}

    monkeypatch.setattr(cli.FeedbackLoopAgent, "run", exercise)
    assert not worker.execute(job)
    assert len(endpoint.received) == (1 if mode == "direct" else 4)
    for path, headers, payload in endpoint.received:
        assert headers.get("Authorization") == (
            "Bearer test-secret" if header == "Authorization" else None
        )
        assert headers.get("X-Api-Key") == ("test-secret" if header == "X-Api-Key" else None)
        if payload is None:
            assert path == "/v1/models"
            continue
        assert path == "/v1/chat/completions"
        assert payload["model"] == "lab/code:9b"
        assert set(payload) <= {
            "model", "messages", "temperature", "top_p", "max_tokens", "response_format",
        }
        assert "test-secret" not in json.dumps(payload)
    capture = capsys.readouterr()
    assert "test-secret" not in capture.out + capture.err
    for file in tmp_path.rglob("*"):
        if file.is_file():
            assert b"test-secret" not in file.read_bytes()


@pytest.mark.parametrize("mode", ["direct", "harness"])
@pytest.mark.parametrize("code", [401, 302])
def test_external_errors_never_follow_redirects_or_echo_credentials(
    mode, code, endpoint, tmp_path, monkeypatch, capsys
):
    endpoint.code = code
    job = job_for(endpoint, mode, header="X-Api-Key", api_key="test-secret")
    job["config"]["runtime"]["workspace"] = str(tmp_path)
    monkeypatch.setattr(telemetry, "_tag", "")
    job["telemetry"] = "[events]"
    assert worker.execute(job) == 1
    assert len(endpoint.received) == 1
    capture = capsys.readouterr()
    assert "test-secret" not in capture.out + capture.err
    assert f"HTTP {code}" in capture.out


def test_worker_override_must_not_receive_api_credentials(endpoint, tmp_path, monkeypatch, capsys):
    job = job_for(endpoint, "harness", api_key="test-secret")
    job["telemetry"] = "[events]"
    job["config"]["runtime"]["workspace"] = str(tmp_path)
    monkeypatch.setattr(telemetry, "_tag", "")
    monkeypatch.setenv("AGENT_IMPLEMENTATION_BASE_URL", endpoint.url + "/override")
    assert worker.execute(job) == 1
    assert not endpoint.received
    capture = capsys.readouterr()
    assert "worker override" in capture.out
    assert "test-secret" not in capture.out + capture.err


@pytest.mark.parametrize("bad", [
    {"base_url": "file:///etc/passwd"}, {"base_url": "https://key@server/v1"},
    {"base_url": "https://server/v1?token=key"}, {"base_url": "http://bad:port"},
    {"base_url": "http://bad\n.host"}, {"model": " "}, {"header": "X-Key\r\nHost"},
    {"header": "Content-Length"}, {"header": "HOST"}, {"api_key": "bad\r\nvalue"},
    {"api_key": 1}, {"typo": "test-secret"},
])
def test_invalid_api_settings_fail_before_dispatch(bad):
    conn = {"base_url": "https://example.test/v1", "model": "provider/model", **bad}
    with pytest.raises(ValueError):
        External({"internet": True, "external_api": conn}, "")


@pytest.mark.parametrize("mode", ["direct", "harness"])
def test_cli_settings_run_without_an_installed_model(service, tmp_path, mode):
    app, url = service
    for p in app.catalog.models.glob("*.gguf"):
        p.unlink()
    app.runtime.validate = lambda data: Runtime.validate(app.runtime, data)
    app.runtime.run = Mock(return_value="delivered")
    settings = tmp_path / "settings.json"
    conn = dict(base_url="http://host.docker.internal:8000/v1", model="coder", api_key="test-secret")
    settings.write_text(json.dumps(dict(mode=mode, external_api=conn)))

    def send(*args):
        return subprocess.run(
            [sys.executable, "-m", "paranoid_ai", "--settings", str(settings), *args, "hello"],
            env=dict(os.environ, PARANOID_KEY=app.key, PARANOID_CLI_PORT=url.split(":")[-1]),
            text=True, capture_output=True, timeout=10,
        )

    result = send("--offline")
    assert result.returncode and "Internet" in result.stderr
    app.runtime.run.assert_not_called()
    result = send()
    assert result.returncode == 0 and result.stdout == "delivered\n"
    data = app.runtime.run.call_args.args[0]
    assert data["mode"] == mode and data["external"] and data["external_api"] == conn
    assert "test-secret" not in json.dumps(app.info()) + result.stderr
    assert all(b"test-secret" not in f.read_bytes() for f in app.history.iterdir())
