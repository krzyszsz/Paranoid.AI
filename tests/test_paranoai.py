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

    def interrupt(self):
        pass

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


def test_review_bounds():
    data = dict(
        **PRESETS["48"],
        top_k=20,
        retries=1,
        prompt="Example",
        mode="harness",
        internet=True,
        access=True,
        project="demo",
        critical=12000,
        repairs=3,
    )
    config = configure(data, "http://model/v1")["config"]
    assert config["implementation_model"]["critical_reasoning_budget_tokens"] == 12000
    assert config["phases"]["implementation"]["max_iterations"] == 3
    for invalid in (
        {"retries": 0},
        {"critical": 10},
        {"pushbacks": 0, "compromises": 0},
    ):
        with pytest.raises(ValueError):
            configure(data | invalid, "http://model/v1")


def test_paginated_history_preserves_multibyte_text(service):
    app, url = service
    text = "x" * (256 * 1024 - 1) + "\u20ac" + "y" * 13
    (app.history / "example.log").write_text(text)
    headers = {"X-Session": app.key}
    first = requests.get(url + "/events?id=example&offset=0", headers=headers).json()
    assert first["more"]
    second = requests.get(
        url + f"/events?id=example&offset={first['size']}", headers=headers
    ).json()
    assert not second["more"] and first["text"] + second["text"] == text


def test_model_install_verifies_before_publishing(tmp_path, monkeypatch):
    import hashlib
    from paranoai.catalog import Catalog
    from unittest.mock import MagicMock

    catalog = Catalog(tmp_path)
    payload = b"GGUF" + bytes(32)
    metadata = MagicMock()
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": "sample.gguf",
                "lfs": {"sha256": hashlib.sha256(payload).hexdigest()},
            }
        ],
    }
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = 200

    def fetch(url, **kw):
        if "/api/models/" in url:
            return metadata
        assert "/resolve/revision/sample.gguf" in url
        return response

    monkeypatch.setattr(requests, "get", fetch)
    args = (
        {"repo": "owner/model", "file": "sample.gguf"},
        lambda _: None,
        threading.Event(),
    )
    response.iter_content.return_value = [payload + b"bad"]
    with pytest.raises(ValueError, match="Checksum"):
        catalog.download(*args)
    assert not catalog.installed()
    response.iter_content.return_value = [payload]
    catalog.download(*args)
    assert catalog.installed() == ["sample.gguf"]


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


def test_model_library_and_image_permissions(service, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    app, url = service
    def download(data, log, cancel):
        assert data["file"] == "custom.gguf"
        (app.catalog.models / "custom.gguf").write_bytes(b"GGUF" + bytes(32))

    monkeypatch.setattr(app.catalog, "download", download)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page()
        page.goto(url + "/#" + app.key)
        page.click("#manage")
        expect(page.locator("#repo")).to_have_value(PRESETS["48"]["repo"])
        page.fill("#remote", "custom.gguf")
        page.click("#download")
        expect(page.locator("#file")).to_have_value("custom.gguf")
        expect(page.locator("#mtp")).not_to_be_checked()
        page.click("#new")
        paste = """() => {
          const transfer = new DataTransfer();
          transfer.items.add(new File([new Uint8Array([137,80,78,71,13,10,26,10,1])], "a.png", {type:"image/png"}));
          document.querySelector('#prompt').dispatchEvent(new ClipboardEvent('paste',{bubbles:true,clipboardData:transfer}));
        }"""
        page.uncheck("#access")
        page.evaluate(paste)
        expect(page.locator("#error")).to_contain_text("file access")
        expect(page.locator("#prompt")).to_have_value("")
        page.check("#access")
        page.evaluate(paste)
        expect(page.locator("#prompt")).not_to_have_value("")
        assert len(list((app.projects / "sandbox").glob("*.png"))) == 1
        browser.close()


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
        expect(page.locator("html")).to_have_class("dark")
        expect(page.locator("input[value=direct]")).to_be_checked()
        expect(page.locator("#preset")).to_have_value("48")
        for field in ("access", "internet", "mtp"):
            expect(page.locator("#" + field)).to_be_checked()
        expect(page.locator("#context")).to_have_value("65536")
        expect(page.locator("#cache")).to_have_value("4096")
        page.click("#hostReview")
        expect(page.locator("#review")).to_contain_text("No sandbox")
        expect(page.locator("#reviewCommand")).to_have_text("python3 -m paranoai.host")
        page.keyboard.press("Escape")
        page.click(".tools .help button")
        expect(page.locator(".tools .explanation")).to_be_visible()
        page.keyboard.press("Escape")
        page.click("#theme")
        expect(page.locator("html")).not_to_have_class("dark")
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
        for width, height in [(320, 568), (390, 844), (844, 390)]:
            page.set_viewport_size({"width": width, "height": height})
            page.click("#new")
            assert page.evaluate("""document.documentElement.scrollWidth<=innerWidth &&
                document.querySelector('#send').getBoundingClientRect().bottom<=innerHeight""")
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
        page.goto(url + "/watch/")
        page.evaluate("""async () => {
            const player=document.querySelector('video')
            player.muted=true
            player.textTracks[0].mode='showing'
            await player.play()
            player.currentTime=18
        }""")
        page.wait_for_function(
            """() => {
            const v=document.querySelector('video')
            return v.currentTime>18.1 && v.textTracks[0].activeCues.length>0
        }""",
            timeout=7000,
        )
        assert (
            requests.get(
                url + "/watch/demo.mp4", headers={"Range": "bytes=5-14"}
            ).status_code
            == 206
        )
        browser.close()
