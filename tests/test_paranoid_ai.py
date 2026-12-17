import errno
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError
from urllib.request import Request

import pytest
import requests

from paranoid_ai import __main__ as cli
from paranoid_ai import hub_token
from paranoid_ai.catalog import PRESETS, name, shards
from paranoid_ai.runtime import configure
from paranoid_ai.server import API, Controller


class Fake:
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


@pytest.mark.parametrize(
    "install,selected",
    [("auto", "48"), ("8", "8"), ("Original", "Original"), ("none", None)],
)
def test_first_launch_and_restart(tmp_path, install, selected):
    app = Controller(tmp_path, Fake())
    app.start = Mock()
    app.setup(install)
    app.start.assert_not_called()
    assert app.info()["prompt_for_token"] is bool(selected)
    assert not app.info()["token_saved"] and not app.info()["history"]
    app.catalog.token.path.write_text("hf_example\n")
    app.setup(install)
    assert not app.info()["prompt_for_token"]
    if selected:
        preset = PRESETS[selected]
        assert app.info()["default"] == selected
        app.start.assert_called_once_with(
            "download",
            {"repo": preset["repo"], "file": preset.get("folder", "") + preset["file"]},
        )
        for part in shards(preset["file"]):
            (app.catalog.models / part).touch()
        app.start.reset_mock()
        app.setup(install)
        app.setup("auto")
        assert app.info()["default"] == selected
    app.start.assert_not_called()


@pytest.mark.parametrize(
    "contents",
    [None, "", "  ", "hf_first\nhf_second", "HF_TOKEN=hf_test", '"hf_token"', "hf_"],
)
def test_token_is_required_before_network_or_job_creation(
    tmp_path, contents, verified_hub, monkeypatch
):
    app = Controller(tmp_path, Fake())
    if contents is not None:
        app.catalog.token.path.write_text(contents)
    fetch = Mock()
    monkeypatch.setattr(requests, "get", fetch)
    with pytest.raises(
        hub_token.TokenRequired, match=r"/data/\.huggingface.*one line.*hf_"
    ):
        app.action("download", PRESETS["48"])
    with pytest.raises(hub_token.TokenRequired):
        app.catalog.download(PRESETS["48"], print, threading.Event())
    assert not app.info()["token_saved"] and not app.info()["history"]
    verified_hub.assert_not_called()
    fetch.assert_not_called()


@pytest.mark.parametrize(
    "args", [["--download", "--preset", "12"], ["--preset", "12", "A task"]]
)
def test_cli_missing_credentials_fails_without_prompting(service, monkeypatch, args):
    app, url = service
    monkeypatch.setenv("PARANOID_KEY", app.key)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", *args])
    monkeypatch.setattr(
        cli,
        "Request",
        lambda endpoint, **kwargs: Request(
            endpoint.replace("http://localhost:8090", url), **kwargs
        ),
    )
    with pytest.raises(SystemExit, match=r"/data/\.huggingface.*one line.*hf_"):
        cli.main()
    assert not app.active and not app.info()["history"]


def test_invalid_replacement_does_not_leak_or_overwrite_token(
    tmp_path, monkeypatch, verified_hub
):
    app = Controller(tmp_path, Fake())
    app.catalog.token.path.write_text("hf_existing\n")
    verified_hub.side_effect = HTTPError(
        "https://huggingface.co/api/whoami-v2", 401, "invalid", {}, None
    )
    fetch = Mock()
    monkeypatch.setattr(requests, "get", fetch)
    app.execute("download", dict(PRESETS["8"], token="hf_bad"), "rejected")
    assert app.status == "Error" and "rejected" in app.error
    assert app.catalog.token.require() == "hf_existing"
    for secret in ("hf_bad", "hf_existing"):
        assert secret not in json.dumps(app.info())
        assert secret not in (app.history / "rejected.log").read_text()
    fetch.assert_not_called()


def test_revoked_saved_token_requires_replacement_not_restart(tmp_path, verified_hub):
    app = Controller(tmp_path, Fake())
    app.catalog.token.path.write_text("hf_revoked")
    app.start = Mock()
    app.setup("auto")
    verified_hub.side_effect = HTTPError(
        "https://huggingface.co/api/whoami-v2", 401, "invalid", {}, None
    )
    app.execute("download", PRESETS["8"], "rejected")
    assert app.info()["prompt_for_token"] and not app.info()["token_saved"]
    assert (
        verified_hub.call_args.args[0].get_header("Authorization")
        == "Bearer hf_revoked"
    )
    app.catalog.token.path.write_text("hf_new\n")
    assert app.info()["token_saved"] and not app.info()["prompt_for_token"]


def test_cli_download_uses_preset_without_sending_a_prompt_or_secret(monkeypatch):
    state = dict(presets=PRESETS, custom={}, default="48", models=[])
    call = Mock(
        side_effect=[
            state,
            {"id": "download"},
            {"active": "", "status": "Finished"},
            {"text": "installed", "size": 9, "more": False},
        ]
    )
    monkeypatch.setattr(cli, "call", call)
    monkeypatch.setattr(
        sys, "argv", ["paranoid_ai", "--download", "--preset", "Original"]
    )
    assert cli.main() == 0
    original = PRESETS["Original"]
    assert call.call_args_list[1].args == (
        "download",
        {"repo": original["repo"], "file": original["folder"] + original["file"]},
    )


def test_helper_uses_saved_token_without_exposing_it_in_process_list(
    tmp_path, monkeypatch, verified_hub
):
    monkeypatch.setenv("PARANOID_DATA", str(tmp_path))
    curl = Mock()
    monkeypatch.setattr(hub_token.subprocess, "run", curl)
    url = "https://huggingface.co/owner/repo/resolve/main/file.gguf"
    with pytest.raises(hub_token.TokenRequired):
        hub_token.download(url, "file.partial")
    curl.assert_not_called()
    (tmp_path / ".huggingface").write_text("hf_local\n")
    hub_token.download(url, "file.partial")
    assert "hf_local" not in str(curl.call_args.args)
    assert curl.call_args.kwargs["input"] == "Authorization: Bearer hf_local\n"


def test_recovery_after_disk_failure(tmp_path, monkeypatch):
    app = Controller(tmp_path, Fake())
    app.active = "job"
    with monkeypatch.context() as m:
        m.setattr(
            type(tmp_path), "open", Mock(side_effect=OSError(errno.ENOSPC, "full"))
        )
        app.execute("run", {"prompt": "test"}, "job")
    assert not app.active and app.status == "Error" and "Storage full" in app.error
    app.execute("run", {"prompt": "retry"}, "job2")
    assert app.status == "Finished" and not app.error


@pytest.mark.parametrize("contents", ["{", "[]", '{"myprofile":null}'])
def test_invalid_presets_do_not_block_startup_or_get_overwritten(tmp_path, contents):
    app = Controller(tmp_path, Fake())
    app.presets.write_text(contents)
    assert app.info()["presets"] == PRESETS
    assert "presets.json" in app.info()["warning"]
    with pytest.raises(ValueError, match="presets.json"):
        app.action("preset", {"name": "other", "settings": PRESETS["48"]})
    assert app.presets.read_text() == contents


@pytest.mark.parametrize(
    "status,hint",
    [
        (401, "token"),
        (403, "license"),
        (404, "filename"),
        (429, "Wait"),
        (503, "retry"),
    ],
)
def test_download_instructions_match_http_failure(
    tmp_path, monkeypatch, status, hint, verified_hub
):
    app = Controller(tmp_path, Fake())
    response = Mock(ok=False, status_code=status)
    monkeypatch.setattr(requests, "get", Mock(return_value=response))
    app.execute("download", dict(PRESETS["8"], token="hf_sensitive"), "download")
    assert app.status == "Error" and hint in app.error and str(status) in app.error
    assert "sensitive" not in (app.history / "download.log").read_text()


def test_restart_after_last_byte_rechecks_hash_without_fetching_again(
    tmp_path, monkeypatch, verified_hub
):
    from hashlib import sha256

    app = Controller(tmp_path, Fake())
    payload = b"GGUF" + bytes(40)
    (app.catalog.models / "example.partial").write_bytes(payload)
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": "example.gguf",
                "lfs": {"sha256": sha256(payload).hexdigest(), "size": len(payload)},
            }
        ],
    }
    fetch = Mock(return_value=metadata)
    monkeypatch.setattr(requests, "get", fetch)
    app.execute(
        "download",
        {"repo": "local/example", "file": "example.gguf", "token": "hf_local"},
        "complete",
    )
    fetch.assert_called_once()
    assert app.status == "Finished" and app.catalog.installed() == ["example.gguf"]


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


def test_model_install_verifies_before_publishing(tmp_path, monkeypatch, verified_hub):
    import hashlib

    from paranoid_ai.catalog import Catalog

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
        assert kw["headers"]["Authorization"] == "Bearer hf_user"
        if "/api/models/" in url:
            return metadata
        assert "/resolve/revision/sample.gguf" in url
        return response

    monkeypatch.setattr(requests, "get", fetch)
    args = (
        {"repo": "owner/model", "file": "sample.gguf", "token": "hf_user"},
        lambda _: None,
        threading.Event(),
    )
    response.iter_content.return_value = [payload + b"bad"]
    with pytest.raises(ValueError, match="Checksum"):
        catalog.download(*args)
    assert not catalog.installed()
    assert catalog.token.path.stat().st_mode & 0o777 == 0o600
    assert catalog.token.path.read_text() == "hf_user"
    args[0].pop("token")
    response.iter_content.return_value = [payload]
    catalog.download(*args)
    assert catalog.installed() == ["sample.gguf"]


def test_api(service):
    app, url = service
    assert requests.get(url + "/info").status_code == 403
    headers = {"X-Session": app.key}
    assert requests.post(url + "/run", json=[], headers=headers).status_code == 400
    assert (
        requests.post(
            url + "/host-request", json={"settings": PRESETS["48"], "prompt": "test"}
        ).status_code
        == 403
    )
    assert (
        requests.post(
            url + "/preset",
            json={"name": "bad", "settings": dict(PRESETS["48"], temperature=99)},
            headers=headers,
        ).status_code
        == 400
    )
    assert requests.get(url + "/info", headers=headers).ok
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


def test_first_download_prompts_once_and_reuses_token(
    service, monkeypatch, verified_hub
):
    import hashlib

    from playwright.sync_api import expect, sync_playwright

    app, url = service
    app.setup("8")
    payload = b"GGUF" + bytes(32)
    file = PRESETS["8"]["file"]
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {"rfilename": file, "lfs": {"sha256": hashlib.sha256(payload).hexdigest()}}
        ],
    }
    content = MagicMock(status_code=200, ok=True)
    content.__enter__.return_value = content
    content.iter_content.return_value = [payload]
    get = Mock(side_effect=[metadata, content, metadata, content])
    monkeypatch.setattr(requests, "get", get)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.goto(url + "/#" + app.key)
        expect(page.locator("#models")).to_be_visible()
        expect(page.locator("#token")).to_be_focused()
        expect(page.locator("#remote")).to_have_value(file)
        page.click("#download")
        assert not app.active and not app.info()["history"]
        page.fill("#token", "wrong")
        page.click("#download")
        expect(page.locator("#notice")).to_contain_text("hf_")
        verified_hub.assert_not_called()
        page.fill("#token", "hf_privateTestValue")
        page.click("#download")
        expect(page.locator("#status")).to_have_text("Finished")
        assert app.info()["token_saved"] and file in app.info()["models"]
        assert "hf_privateTestValue" not in json.dumps(app.info())
        page.reload()
        expect(page.locator("#status")).to_have_text("Finished")
        page.click("#settings")
        expect(page.locator("#models")).not_to_be_visible()
        page.click("#manage")
        expect(page.locator("#token")).to_have_value("")
        expect(page.locator("#models")).to_contain_text("token saved")
        page.once("dialog", lambda d: d.accept())
        page.click("#remove")
        expect(page.locator("#notice")).to_have_text("Removed")
        page.click("#download")
        expect(page.locator("#remove")).to_be_enabled()
        assert get.call_count == 4
        assert verified_hub.call_count == 2
        for call in get.call_args_list:
            assert (
                call.kwargs["headers"]["Authorization"] == "Bearer hf_privateTestValue"
            )
        for log in app.history.glob("*.log"):
            assert "hf_privateTestValue" not in log.read_text()
        browser.close()


def test_model_library_and_image_permissions(service, monkeypatch):
    from playwright.sync_api import expect, sync_playwright

    app, url = service
    partial = app.catalog.models / "example.partial"
    partial.write_bytes(b"GGUF")

    def download(data, log, cancel):
        assert data["file"] == "custom.gguf"
        (app.catalog.models / "custom.gguf").write_bytes(b"GGUF" + bytes(32))

    monkeypatch.setattr(app.catalog, "download", download)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page()
        page.goto(url + "/#" + app.key)
        page.select_option("#file", "example.gguf")
        page.click("#manage")
        expect(page.locator("#download")).to_contain_text("Resume")
        page.once("dialog", lambda d: d.accept())
        page.click("#remove")
        expect(page.locator("#notice")).to_have_text("Removed")
        assert not partial.exists()
        page.keyboard.press("Escape")
        page.select_option("#preset", "48")
        page.click("#manage")
        expect(page.locator("#repo")).to_have_value(PRESETS["48"]["repo"])
        page.fill("#remote", "custom.gguf")
        page.fill("#token", "hf_example")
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
        page.fill("#prompt", "Keep this prompt")
        page.click("aside summary")
        page.fill("#budget", "5000")
        page.fill("#critical", "1000")
        page.click("#send")
        expect(page.locator("#error")).to_contain_text("Critical budget")
        expect(page.locator("#prompt")).to_have_value("Keep this prompt")
        page.fill("#critical", "12000")
        page.fill("#temperature", "0.6")
        page.fill("#context", "32768")
        page.click("aside summary")
        page.click("#hostReview")
        expect(page.locator("#review")).to_contain_text("No sandbox")
        expect(page.locator("#hostTask")).to_have_value("Keep this prompt")
        expect(page.locator("#prepareHost")).to_be_disabled()
        page.fill("#hostTask", "Describe a local project")
        expect(page.locator("#prepareHost")).to_be_disabled()
        page.check("#hostConsent")
        page.click("#prepareHost")
        expect(page.locator("#reviewCommand")).to_contain_text(
            "python3 -m paranoid_ai.host --request "
        )
        ident = page.locator("#reviewCommand").inner_text().split()[-1]
        from paranoid_ai.handoff import review

        _, prompt, model = review(app.root, ident)
        assert (
            prompt == "Describe a local project"
            and model["file"] == PRESETS["48"]["file"]
        )
        assert (
            model["temperature"],
            model["context"],
            model["budget"],
            model["critical"],
        ) == (0.6, 32768, 5000, 12000)
        assert not app.active and not hasattr(app.runtime, "data")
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
