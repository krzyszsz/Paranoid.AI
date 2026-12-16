import json
import threading
from http.server import ThreadingHTTPServer

import pytest
import requests

from paranoai.catalog import PRESETS, name, shards
from paranoai.runtime import configure
from paranoai.server import API, Controller


class Fake:
    host = "/data"
    external = False

    def run(self, data, log, cancel):
        self.data = data
        log("===== Assistant =====")
        log("<script>alert(1)</script>")
        if data["prompt"] == "pause":
            cancel.wait(5)


@pytest.fixture
def service(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), API)
    app = server.app = Controller(tmp_path, Fake())
    for part in shards(PRESETS["48"]["file"]):
        (app.catalog.models / part).touch()
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield app, "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.parametrize("value", ["..", "/etc", "./x", "x:ro", "a/b", "-v"])
def test_path(value):
    with pytest.raises(ValueError):
        name(value)


def test_shards():
    assert shards(PRESETS["48"]["file"])[1].endswith("00002-of-00002.gguf")
    with pytest.raises(ValueError):
        shards("x-00002-of-00002.gguf")


@pytest.mark.parametrize("preset", PRESETS.values())
def test_config(preset, tmp_path):
    from feedback_agent.config import load_config

    job = configure(
        dict(
            **preset,
            top_k=20,
            retries=1,
            prompt="Example",
            mode="harness",
            internet=False,
            access=False,
            project="demo",
        ),
        "http://model/v1",
    )
    path = tmp_path / "config.json"
    path.write_text(json.dumps(job["config"]))
    config = load_config(path, repo_root=tmp_path)
    assert not config.git_policy.enabled
    assert config.implementation_model.reasoning_budget_tokens == preset["budget"]


def test_api(service):
    app, url = service
    assert requests.get(url + "/info").status_code == 403
    headers = {"X-Session": app.key}
    assert (
        requests.post(
            url + "/upload?file=bad.gguf", data=b"oops", headers=headers
        ).status_code
        == 400
    )
    assert requests.post(url + "/run", json=dict(prompt="pause"), headers=headers).ok
    assert (
        requests.post(
            url + "/run", json=dict(prompt="pause"), headers=headers
        ).status_code
        == 400
    )
    app.cancel.set()


def test_browser(service, tmp_path):
    from playwright.sync_api import expect, sync_playwright

    app, url = service
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url + "/#" + app.key)
        expect(page.locator("#status")).to_have_text("Ready")
        page.click("#theme")
        page.locator("#image").set_input_files(
            dict(name="test.png", mimeType="image/png", buffer=b"\x89PNG\r\n\x1a\n...")
        )
        expect(page.locator("#prompt")).not_to_have_value("")
        assert list((app.projects / "sandbox").glob("*.png"))
        page.fill("#prompt", "test task")
        page.click("label:has([value=harness])")
        page.uncheck("#internet")
        page.click("#send")
        expect(page.locator("#output")).to_contain_text("<script>")
        assert (
            app.runtime.data["mode"] == "harness" and not app.runtime.data["internet"]
        )
        with page.expect_download() as d:
            page.click("#export")
        path = tmp_path / "save.json"
        d.value.save_as(path)
        page.click("#new")
        page.locator("#archive").set_input_files(path)
        expect(page.locator("#output")).to_contain_text("test task")
        page.set_viewport_size({"width": 375, "height": 760})
        page.click("#settings")
        page.select_option("#preset", "12")
        page.click("summary")
        page.once("dialog", lambda d: d.accept("mine"))
        page.click("#savePreset")
        expect(page.locator("#preset")).to_have_value("mine")
        page.click("#manage")
        expect(page.locator("#models")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not errors
        browser.close()
