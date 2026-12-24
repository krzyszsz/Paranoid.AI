import threading
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, Mock

import pytest

from paranoid_ai import hub_token
from paranoid_ai.catalog import PRESETS, shards
from paranoid_ai.runtime import configure
from paranoid_ai.server import API, Controller


class Fake:
    local = Mock(container=None)
    model_phase = "loaded"
    control_dir = None
    host = "/data"
    external = False

    def validate(self, data):
        if "context" in data:
            configure(data, "")

    def interrupt(self):
        pass

    def run(self, data, log, cancel):
        self.data = data
        log("===== Assistant =====")
        log("<script>alert(1)</script>")
        if data["prompt"] == "pause":
            cancel.wait(5)


@pytest.fixture
def verified_hub(monkeypatch):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status = 200
    response.url = "https://huggingface.co/api/whoami-v2"
    verify = Mock(return_value=response)
    monkeypatch.setattr(hub_token, "urlopen", verify)
    return verify


@pytest.fixture
def http_server(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), API)
    app = server.app = Controller(tmp_path, Fake())
    for part in shards(PRESETS["48"]["file"]):
        (app.catalog.models / part).touch()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def service(http_server):
    return http_server.app, "http://127.0.0.1:" + str(http_server.server_port)
