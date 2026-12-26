"""Browser tests with the real Paranoid.AI HTTP controller and temporary storage."""

import json
import random
import re
import threading
import time
from hashlib import sha256
from unittest.mock import MagicMock, Mock

import pytest
import requests
from playwright.sync_api import expect, sync_playwright
from web_support import Fake

from paranoid_ai.catalog import PRESETS, model_files, shards
from paranoid_ai.runtime import External, Runtime, configure
from paranoid_ai.server import Controller


@pytest.fixture
def page(service, request):
    app, url = service
    if getattr(request, "param", None) == "empty-library":
        for p in app.catalog.models.glob("*.gguf"):
            p.unlink()
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"])
        tab = browser.new_context().new_page()
        tab.set_default_timeout(7000)
        tab.on("pageerror", lambda e: errors.append(str(e)))
        tab.goto(url + "/#" + app.key)
        expect(tab.locator("#status")).to_have_text("Ready")
        try:
            yield tab
        finally:
            browser.close()
        assert not errors


def test_long_history_round_trip_and_bad_archives_never_execute(
    service, page, tmp_path
):
    app, _ = service
    prefix = "===== Thinking =====\n"
    text = (
        prefix.ljust(256 * 1024 - 1, "x")
        + "\U0001f680"
        + "y" * (256 * 1024)
        + "\n===== Assistant =====\n"
        + "line \u03b1\r\n" * 500
        + "last \u20ac <script>bad()</script>\n"
    )
    data = {"version": 1, "text": text}

    def upload(blob):
        page.locator("#archive").set_input_files(
            dict(name="chat.json", mimeType="application/json", buffer=blob)
        )

    for invalid in (
        b"{",
        b"null",
        b'{"version":1,"text":""}',
        b'{"version":2,"text":"bad"}',
    ):
        upload(invalid)
        expect(page.locator("#error")).to_contain_text("exported by Paranoid.AI")
        assert not app.info()["history"]
    upload(json.dumps(data, ensure_ascii=False).encode())
    output = page.locator("#output")
    expect(output).to_contain_text("last \u20ac")
    expect(page.locator("#export")).to_be_enabled()
    initial = page.input_value("#history")
    assert initial.startswith("import-")
    assert (app.history / (initial + ".log")).read_bytes() == text.encode()
    assert output.evaluate("e => e.scrollHeight > e.clientHeight && e.scrollTop > 0")
    page.reload()
    expect(page.locator("#history")).to_have_value(initial)
    expect(output).to_contain_text("last \u20ac")
    with page.expect_download() as event:
        page.click("#export")
    archive = tmp_path / "roundtrip.json"
    event.value.save_as(archive)
    assert json.loads(archive.read_bytes()) == data
    page.click("#new")
    expect(output).to_be_empty()
    page.locator("#archive").set_input_files(archive)
    expect(output).to_contain_text("last \u20ac")
    assert initial != page.input_value("#history")
    page.select_option("#history", initial)
    expect(output).to_contain_text("last \u20ac")
    assert len(app.info()["history"]) == 2
    assert not hasattr(app.runtime, "data")


def test_markdown_and_plain_text_share_one_verbatim_transcript(service, page, tmp_path):
    app, url = service
    code = "if n < 3:\n    print(" + repr("x" * 180) + ")\n"
    response = (
        "## Results\n\n| Name | Count | Track |\n| --- | ---: | :---: |\n"
        f"| {'item' * 50} | 12 | **OK** |\n\n```python\n{code}```\n\n"
        "[More](https://example.org/) ![image](/should-not-fetch)\n"
        "<img src=/should-not-fetch onerror=alert(1)> [bad](javascript:alert(1))"
    )
    requests_seen = []
    page.on("request", lambda request: requests_seen.append(request.url))

    def reply(data, log, cancel):
        log("**literal activity**")
        log("===== Assistant =====")
        log(response)
        return response

    app.runtime.run = reply
    page.fill("#prompt", "Display `results`")
    page.click("#send")
    out = page.locator("#output")
    expect(out.locator("td strong")).to_have_text("OK")
    expect(out.locator("h2")).to_have_text("Results")
    expect(out.locator("td").nth(1)).to_have_css("text-align", "right")
    expect(out.locator("th").last).to_have_css("text-align", "center")
    expect(out.locator("a")).to_have_attribute("rel", "noopener noreferrer")
    expect(out.locator("img, script")).to_have_count(0)
    expect(out).to_contain_text("**literal activity**")
    assert out.locator("pre code").text_content() == code
    assert not any("should-not-fetch" in u for u in requests_seen)
    for width in (1280, 390, 320):
        page.set_viewport_size({"width": width, "height": 720})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert out.evaluate("el => el.scrollWidth <= el.clientWidth")
        for block in ("pre", ".table-scroll"):
            assert out.locator(block).evaluate("e => e.scrollWidth > e.clientWidth")
        expect(page.locator("#markdown")).to_be_in_viewport()

    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#markdown")).to_have_attribute("aria-pressed", "true")
    page.get_by_title("Show plain text").click()
    expect(other.locator("#markdown")).to_have_attribute("aria-pressed", "false")
    page.reload()
    expect(out.locator(".source").filter(has_text="## Results")).to_have_count(1)
    assert out.locator(".source").filter(has_text="## Results").text_content() == response
    expect(out.locator("table, pre, a, img")).to_have_count(0)
    page.get_by_title("Show Markdown preview").click()
    expect(out.locator("table")).to_be_visible()
    with page.expect_download() as event:
        page.click("#export")
    path = tmp_path / "preview.json"
    event.value.save_as(path)
    assert response in json.loads(path.read_text())["text"]


def test_live_history_reconnects_and_preserves_reading_position(service, page):
    app, _ = service
    next_chunk, finish = threading.Event(), threading.Event()

    def stream(data, log, cancel):
        log("===== Assistant =====")
        log("line\n" * 260 + "checkpoint one")
        if next_chunk.wait(20):
            log("line\n" * 130 + "checkpoint two")
        if finish.wait(20):
            log("line\n" * 130 + "checkpoint three")

    app.runtime.run = stream
    try:
        page.click("label:has([value=harness])")
        page.click("aside summary")
        page.fill("#temperature", "0.25")
        page.fill("#request_minutes", "22")
        page.fill("#prompt", "keep track")
        page.click("#send")
        output = page.locator("#output")
        expect(output).to_contain_text("checkpoint one")
        page.reload()
        expect(output).to_contain_text("checkpoint one")
        expect(page.locator("#temperature")).to_have_value("0.25")
        expect(page.locator("#request_minutes")).to_have_value("22")
        expect(page.locator("[value=harness]")).to_be_checked()
        expect(page.locator("#export")).to_be_disabled()
        page.set_viewport_size({"width": 390, "height": 844})
        output.evaluate("e => {e.scrollTop=0; e.dispatchEvent(new Event('scroll'))}")
        next_chunk.set()
        expect(output).to_contain_text("checkpoint two")
        assert output.evaluate("e => e.scrollTop") == 0
        output.evaluate(
            "e => {e.scrollTop=e.scrollHeight; e.dispatchEvent(new Event('scroll'))}"
        )
        finish.set()
        expect(output).to_contain_text("checkpoint three")
        expect(page.locator("#export")).to_be_enabled()
        assert output.evaluate("e => e.scrollHeight - e.scrollTop - e.clientHeight < 2")
        assert output.text_content().count("checkpoint one") == 1
        assert page.locator("#send").bounding_box()["y"] < 844
    finally:
        next_chunk.set()
        finish.set()


def test_preset_project_and_tab_have_distinct_lifetimes(service, page):
    app, url = service
    app.runtime.external = True
    page.click("#theme")
    page.fill("#project", "case-42")
    page.press("#project", "Enter")
    page.locator("#image").set_input_files(
        dict(name="test.gif", mimeType="image/gif", buffer=b"GIF89a...")
    )
    expect(page.locator("#prompt")).to_have_value(re.compile("/project/attachment-"))
    unsent = page.input_value("#prompt")
    page.uncheck("#access")
    page.uncheck("#internet")
    page.select_option("#preset", "12")
    page.click("aside summary")
    expect(page.locator("#engine option[value=external]")).to_be_enabled()
    page.select_option("#engine", "external")
    expect(page.locator("#file option:checked")).to_have_text("Configured server")
    for field in ("cache", "layers", "savePreset", "preset", "manage"):
        expect(page.locator("#" + field)).to_be_hidden()
    page.select_option("#engine", "local")
    values = {
        "cache": "0",
        "layers": "0",
        "temperature": "0.45",
        "top_k": "0",
        "budget": "512",
        "critical": "1024",
    }
    for field, value in values.items():
        page.fill("#" + field, value)

    def save():
        page.once("dialog", lambda d: d.accept("my-settings"))
        page.click("#savePreset")

    save()
    expect(page.locator("#preset")).to_have_value("my-settings")
    page.fill("#temperature", "1.6")
    save()
    expect(page.locator("#error")).to_contain_text("new name")
    page.reload()
    expect(page.locator("#project")).to_have_value("case-42")
    expect(page.locator("#preset")).to_have_value("my-settings")
    expect(page.locator("#prompt")).to_have_value(unsent)
    expect(page.locator("html")).not_to_have_class("dark")
    expect(page.locator("#engine")).to_have_value("local")
    for field in ("access", "internet"):
        expect(page.locator("#" + field)).not_to_be_checked()
    for field, value in {**values, "temperature": "1.6"}.items():
        expect(page.locator("#" + field)).to_have_value(value)
    restarted = Controller(app.root, Fake())
    restored = restarted.workspace.state
    assert restored == app.workspace.state
    assert restored["prompt"] == unsent and restored["options"]["temperature"] == 1.6
    assert restarted.info()["projects"] == ["case-42"]
    assert (
        next((restarted.projects / "case-42").glob("*.gif")).read_bytes()
        == b"GIF89a..."
    )
    assert restarted.saved()["my-settings"]["temperature"] == 0.45
    assert not (
        {"project", "external", "internet", "access", "token"}
        & restarted.saved()["my-settings"].keys()
    )
    fresh = page.context.new_page()
    fresh.goto(url + "/#" + app.key)
    expect(fresh.locator("#project")).to_have_value("case-42")
    expect(fresh.locator("#preset")).to_have_value("my-settings")
    expect(fresh.locator("#access")).not_to_be_checked()
    expect(fresh.locator("#temperature")).to_have_value("1.6")
    expect(fresh.locator("html")).not_to_have_class("dark")
    fresh.select_option("#preset", "my-settings")
    expect(fresh.locator("#temperature")).to_have_value("0.45")
    fresh.click("#theme")
    expect(page.locator("html")).to_have_class("dark")
    expect(page.locator("#project")).to_have_value("case-42")
    expect(page.locator("#access")).not_to_be_checked()
    fresh.close()
    app.presets.write_text("{")
    page.reload()
    expect(page.locator("#prompt")).to_have_value(unsent)
    expect(page.locator("#preset")).to_have_value("")
    expect(page.locator("#temperature")).to_have_value("0.45")
    expect(page.locator("#access")).not_to_be_checked()
    expect(page.locator("#error")).to_contain_text("Enable project access")
    page.fill("#prompt", "Without the attachment")
    expect(page.locator("#error")).to_contain_text("presets.json")


def test_all_model_controls_have_accessible_help(service, page, monkeypatch):
    app, _ = service
    app.runtime.external = True
    page.click("aside summary")
    page.click("#retryLimits summary")
    hints = {
        "context": "prompt",
        "temperature": "predictable",
        "budget": "Zero",
        "critical": "twice",
        "top_k": "Zero",
        "top_p": "probability",
        "batch": "memory",
        "layers": "CPU",
        "cache": "Zero",
        "memory": "model server",
        "analysis_attempts": "understand",
        "requirements_attempts": "first draft",
        "plan_attempts": "revisions",
        "repairs": "first",
        "pushbacks": "compromise",
        "compromises": "partial",
        "final_reviews": "original request",
        "retries": "plans",
        "repeat_limit": "progress",
        "request_attempts": "connection",
        "compaction_retries": "summary",
    }
    assert set(
        page.locator("#numbers input").evaluate_all("els=>els.map(e=>e.id)")
    ) == set(hints)
    hints.update(
        deadline_minutes="no deadline",
        request_minutes="no timeout",
        preset="billions",
        file="first prompt",
        mtp="Multi-token",
        access="temporary",
        internet="model downloads",
        engine="engine",
        thinking="depth",
        lazy="SSD",
        project="folder",
    )

    def check_help(selector, hint):
        page.locator(selector).click()
        popover = page.locator(".explanation:popover-open")
        expect(popover).to_be_visible()
        expect(popover).to_contain_text(hint)
        box = popover.bounding_box()
        assert 0 <= box["x"] and box["x"] + box["width"] <= page.viewport_size["width"]
        assert (
            0 <= box["y"] and box["y"] + box["height"] <= page.viewport_size["height"]
        )
        page.keyboard.press("Escape")
        expect(popover).to_have_count(0)

    for field, hint in hints.items():
        check_help(f"label[for='{field}'] + .help button", hint)
    expect(page.locator("#preset option[value='12']")).to_have_text(
        "12 GiB VRAM · Qwen4 35B"
    )
    expect(page.locator("#webAccess")).to_contain_text("localhost only")
    check_help("#webAccess button", "PARANOID_BIND=0.0.0.0")
    monkeypatch.setenv("PARANOID_BIND", "0.0.0.0")
    expect(page.locator("#webAccess")).to_contain_text("all IPv4")
    check_help("#webAccess button", "PARANOID_BIND=127.0.0.1")
    page.set_viewport_size({"width": 320, "height": 568})
    check_help(".tools .help button", "Direct")
    page.click("#settings")
    check_help("label[for='retries'] + .help button", "what remains")
    check_help("label[for='critical'] + .help button", "twice")
    page.click("#manage")
    check_help("label:has(#repo) .help button", "owner")
    check_help("label:has(#remote) .help button", "subfolder")
    expect(page.locator("#tokenHint")).to_contain_text("Public models")
    assert page.locator("#models").evaluate("d=>d.scrollWidth<=d.clientWidth")


def test_invalid_edits_are_local_and_restore_on_blur_across_all_settings(service, page):
    app, url = service
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    page.click("aside > details > summary")
    page.click("#retryLimits summary")
    invalid = {
        "project": "../not-a-project", "context": "8191", "budget": "260096",
        "critical": "300", "top_k": "501", "top_p": "0", "temperature": "2.1",
        "batch": "31", "layers": "1000", "memory": "3", "cache": "8193",
        "deadline_minutes": "0", "request_minutes": "10000001",
        "retries": "0", "analysis_attempts": "0", "requirements_attempts": "0",
        "plan_attempts": "0", "repairs": "0", "repeat_limit": "0",
        "request_attempts": "0", "pushbacks": "-1", "compromises": "-1",
        "compaction_retries": "-1", "final_reviews": "-1",
    }
    fields = page.locator("aside input[inputmode]").evaluate_all("els => els.map(e => e.id)")
    assert set(fields) == invalid.keys() - {"project"}
    snapshot = {key: page.input_value("#" + key) for key in invalid}
    expect(other.locator("#preset")).to_have_value("48")
    rng = random.Random(174)
    for key in rng.sample(list(invalid), len(invalid)):
        field = page.locator("#" + key)
        label = page.locator(f"label[for='{key}']").inner_text()
        samples = [invalid[key]]
        if key != "project":
            samples += ["abc", rng.choice(["-2", "1e3", " ", "12x", "0.001"])]
        for raw in samples:
            field.fill(raw)
            expect(field).to_have_value(raw)
            expect(field).to_have_attribute("aria-invalid", "true")
            field.press(rng.choice(["Tab", "Enter"]))
            expect(field).to_have_value(snapshot[key])
            expect(page.locator("#settingNotice")).to_contain_text(label + ":")
            expect(page.locator("#settingNotice")).to_contain_text("Restored")
            expect(other.locator("#" + key)).to_have_value(snapshot[key])
    assert not app.saved()
    page.fill("#repeat_limit", "0")
    page.click("#savePreset")
    expect(page.locator("#repeat_limit")).to_have_value("2")
    expect(page.locator("#settingNotice")).to_contain_text("whole number")
    page.once("dialog", lambda d: d.accept("after-validation"))
    page.click("#savePreset")
    expect(other.locator("#preset")).to_have_value("after-validation")
    saved = app.saved()["after-validation"]
    assert {key: str(saved.get(key, "")) for key in fields} == {
        key: snapshot[key] for key in fields
    }
    assert app.sessions.get(app.sessions.current.id).state["project"] == "sandbox"
    assert page.evaluate("sessionStorage.getItem('paranoid.workspace')") is None


def test_validation_feedback_fits_and_leaves_restored_value_visible_on_mobile(page):
    page.set_viewport_size({"width": 320, "height": 450})
    page.click("#settings")
    page.click("aside > details > summary")
    page.click("#retryLimits summary")
    for key, raw in (("project", "../bad"), ("repeat_limit", "0"), ("context", "")):
        field = page.locator("#" + key)
        previous = field.input_value()
        field.fill(raw)
        field.press("Enter")
        expect(field).to_have_value(previous)
        notice = page.locator("#settingNotice")
        expect(notice).to_contain_text("Restored " + previous)
        expect(notice).to_be_in_viewport(ratio=1)
        expect(field).to_be_in_viewport(ratio=1)
        box, toast = field.bounding_box(), notice.bounding_box()
        assert box["y"] + box["height"] <= toast["y"] or toast["y"] + toast["height"] <= box["y"]


def test_valid_drafts_stay_private_escape_cancels_and_related_limits_are_checked(service, page):
    app, url = service
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    page.click("aside > details > summary")
    page.click("#retryLimits summary")
    page.fill("#repeat_limit", "45")
    other.fill("#prompt", "sync without accepting settings")
    expect(page.locator("#prompt")).to_have_value("sync without accepting settings")
    expect(page.locator("#repeat_limit")).to_have_value("45")
    expect(other.locator("#repeat_limit")).to_have_value("2")
    assert app.workspace.state["options"]["repeat_limit"] == 2
    page.press("#repeat_limit", "Escape")
    expect(page.locator("#repeat_limit")).to_have_value("2")
    page.fill("#repeat_limit", "")
    page.press("#repeat_limit", "Enter")
    expect(other.locator("#repeat_limit")).to_have_value("")
    assert app.workspace.state["options"]["repeat_limit"] is None
    page.fill("#repeat_limit", "bad")
    page.press("#repeat_limit", "Tab")
    expect(page.locator("#settingNotice")).to_contain_text("Restored No limit")
    page.fill("#temperature", "0,25")
    page.fill("#pushbacks", "0")
    page.fill("#compromises", "0")
    page.press("#compromises", "Enter")
    expect(page.locator("#settingNotice")).to_contain_text("Keep at least one")
    expect(other.locator("#compromises")).to_have_value("4")
    page.fill("#critical", "24000")
    page.fill("#context", "32768")
    page.press("#context", "Enter")
    expect(page.locator("#settingNotice")).to_contain_text("16383")
    page.fill("#budget", "0")
    page.press("#budget", "Tab")
    expect(page.locator("#settingNotice")).to_contain_text("above zero")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    sent = app.runtime.data
    assert sent["temperature"] == 0.25 and sent["repeat_limit"] is None
    assert (sent["pushbacks"], sent["compromises"]) == (0, 4)
    assert (sent["critical"], sent["budget"], sent["context"]) == (24000, 8192, 262144)


def test_unlimited_retry_controls_fit_and_round_trip_without_losing_zero(service, page):
    app, url = service
    page.click("aside > details > summary")
    page.click("#retryLimits summary")
    page.click("#skills summary")
    expect(page.locator(".skillList")).to_be_visible()
    fields = page.locator("#retryLimits input").evaluate_all("els => els.map(e => e.id)")
    assert len(fields) == 11
    rng = random.Random(507)
    page.set_viewport_size({"width": 320, "height": 320})
    page.click("#settings")
    # Unlimited strict review makes the compromise limit inactive.
    fields.remove("compromises")
    for key in ["compromises", *rng.sample(fields, len(fields))]:
        page.set_viewport_size({"width": rng.choice([320, 375, 740, 741, 1150]),
                                "height": rng.choice([320, 385, 520, 680])})
        field = page.locator("#" + key)
        field.fill("")
        expect(field).to_have_attribute("placeholder", "No limit")
        expect(field).to_be_in_viewport(ratio=1)
        assert page.locator("aside").evaluate("e=>e.scrollWidth <= e.clientWidth")
        page.click(f"label[for='{key}'] + .help button")
        help_text = page.locator(".explanation:popover-open")
        expect(help_text).to_contain_text("infinite loops")
        expect(help_text).to_be_in_viewport(ratio=1)
        page.keyboard.press("Escape")
    fields.append("compromises")
    expect(page.locator("#compromises")).to_be_disabled()
    expect(page.locator("#retryLimits summary")).to_contain_text("10 unlimited")
    expect(page.locator(".limitNote .danger")).to_contain_text("Not recommended")
    page.set_viewport_size({"width": 1100, "height": 680})
    page.fill("#final_reviews", "0")
    page.once("dialog", lambda d: d.accept("long-job"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("long-job")
    expected = dict.fromkeys(fields) | {"final_reviews": 0}
    saved = app.saved()["long-job"]
    assert {key: saved[key] for key in fields} == expected
    page.reload()
    page.click("aside > details > summary")
    page.click("#retryLimits summary")
    expect(page.locator("#final_reviews")).to_have_value("0")
    expect(page.locator("#retryLimits summary")).to_contain_text("9 unlimited")
    page.fill("#prompt", "One short reply")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert {key: app.runtime.data[key] for key in fields} == expected
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    other.click("aside > details > summary")
    other.click("#retryLimits summary")
    expect(other.locator("#retries")).to_have_value("")
    other.click("#resetRetries")
    expect(page.locator("#retries")).to_have_value("1")
    expect(page.locator(".limitNote .danger")).to_have_count(0)
    assert app.saved()["long-job"]["retries"] is None


@pytest.mark.parametrize("stop", [True, False])
def test_switch_to_installed_preset_while_next_download_is_paused(
    service, page, monkeypatch, stop
):
    from test_downloads import Hub

    app, url = service
    release = threading.Event()

    def slow(response, count):
        def chunks(size):
            yield response.content[:37]
            assert release.wait(15)
            yield response.content[37:]

        if count == 1:
            response.iter_content = chunks

    hub = Hub("12", slow)
    monkeypatch.setattr(requests, "get", hub)
    app.runtime.run = Mock(return_value="complete")
    other = page.context.new_page()
    try:
        page.select_option("#preset", "12")
        expect(page.locator("#modelState")).to_contain_text("Downloads on send")
        page.fill("#prompt", "Queued for the missing model")
        page.click("#send")
        expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "37")
        other.goto(url + "/#" + app.key)
        other.click("#pauseDownload")
        expect(page.locator("#status")).to_have_text("Paused")
        release.set()
        page.select_option("#preset", "48")
        expect(other.locator("#modelLabel")).to_contain_text("Next · Swift")
        expect(other.locator("#transfer")).to_contain_text("Qwen4 35B")
        page.fill("#prompt", "Try an installed model now")
        expect(other.locator("#prompt")).to_have_value("Try an installed model now")
        page.press("#prompt", "Control+Enter")
        app.runtime.run.assert_not_called()
        other.click("#stop" if stop else "#pauseDownload")
        expect(page.locator("#status")).to_have_text("Stopped" if stop else "Finished")
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#modelLabel")).to_contain_text("Swift 35B")
        if stop:
            assert (app.catalog.models / PRESETS["12"]["file"]).with_suffix(".partial").stat().st_size == 37
            app.runtime.run.assert_not_called()
        else:
            assert app.runtime.run.call_args.args[0]["file"] == PRESETS["12"]["file"]
        calls = hub.calls.copy()
        page.click("#send")
        expect(page.locator("#output")).to_contain_text("Try an installed model now")
        expect(page.locator("#status")).to_have_text("Finished")
        assert app.runtime.run.call_args.args[0]["file"] == PRESETS["48"]["file"]
        assert app.runtime.run.call_count == (1 if stop else 2)
        assert hub.calls == calls
    finally:
        release.set()
        other.close()
        app.stop()


def test_manual_install_before_followup_preserves_chat_and_permissions(service, page, monkeypatch):
    from test_downloads import Hub

    app, url = service
    monkeypatch.setattr(requests, "get", Hub("Gemma"))
    app.runtime.run = Mock(return_value="original answer")
    page.uncheck("#internet")
    page.uncheck("#access")
    page.fill("#prompt", "First request")
    page.click("#send")
    page.click("#continue")
    parent = page.input_value("#history")
    page.fill("#prompt", "Check that answer")
    page.select_option("#preset", "Gemma")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#continue")).to_have_attribute("aria-pressed", "true")
    page.click("#manage")
    page.click("#download")
    expect(page.locator("#modelState")).to_have_text("Installed · Loads on send")
    for tab in [other, page]:
        expect(tab.locator("#history")).to_have_value(parent)
        expect(tab.locator("#continue")).to_have_attribute("aria-pressed", "true")
        expect(tab.locator("#prompt")).to_have_value("Check that answer")
    page.click("#send")
    expect(page.locator("#output")).to_contain_text("Check that answer")
    sent = app.runtime.run.call_args.args[0]
    assert sent["file"] == PRESETS["Gemma"]["file"]
    assert not sent["internet"] and not sent["access"]
    assert sent["history"] == [
        {"role": "user", "content": "First request"},
        {"role": "assistant", "content": "original answer"},
    ]


def test_late_library_install_does_not_override_a_more_recent_selection(service, page):
    app, _ = service
    finish = threading.Event()

    def download(data, log, cancel, *, transfer):
        assert finish.wait(10)
        (app.catalog.models / data["file"]).write_bytes(b"GGUF" + bytes(32))

    app.catalog.download = download
    page.select_option("#preset", "12")
    page.click("#manage")
    page.fill("#remote", "manual.gguf")
    page.click("#download")
    try:
        expect(page.locator("#transfer")).to_contain_text("manual")
        page.select_option("#preset", "16")  # Same file, different offload settings.
        expect(page.locator("#preset")).to_have_value("16")
    finally:
        finish.set()
    expect(page.locator("#status")).to_have_text("Finished")
    expect(page.locator("#file option[value='manual.gguf']")).to_have_count(1)
    expect(page.locator("#preset")).to_have_value("16")
    expect(page.locator("#file")).to_have_value(PRESETS["16"]["file"])
    expect(page.locator("#manage")).to_be_enabled()


def test_interrupted_public_model_resumes_from_correct_byte_after_reload(
    service, page, monkeypatch, verified_hub, http_server
):
    app, url = service
    payload = b"GGUF" + bytes(range(100))
    path = "Q4/example.gguf"
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": path,
                "lfs": {"sha256": sha256(payload).hexdigest(), "size": len(payload)},
            }
        ],
    }

    def response(status, chunk=b""):
        r = MagicMock(status_code=status, ok=status < 400)
        r.headers = {"Content-Range": "bytes 37-103/104"}
        r.__enter__.return_value = r
        r.iter_content.return_value = [chunk]
        return r

    fetch = Mock(
        side_effect=[
            metadata,
            response(200, payload[:37]),
            metadata,
            response(206, payload[37:]),
        ]
    )
    monkeypatch.setattr(requests, "get", fetch)
    page.click("#manage")
    page.fill("#repo", "owner/repo")
    page.fill("#remote", path)
    page.click("#download")
    expect(page.locator("#output")).to_contain_text("Incomplete download")
    expect(page.locator("#models")).not_to_be_visible()
    assert not app.active
    pending = json.loads(app.pending_download.read_text())
    assert pending == {
        "id": page.input_value("#history"),
        "repo": "owner/repo",
        "file": path,
    }
    for part in app.catalog.models.glob("*.gguf"):
        part.unlink()
    app = http_server.app = Controller(app.root, Fake())
    app.setup("auto")
    assert not app.active and fetch.call_count == 2
    expect(page.locator("#error")).to_contain_text("latest private link")
    page.goto(url + "/#" + app.key)
    expect(page.locator("#status")).to_have_text("Ready")
    assert page.url == url + "/"
    page.click("#retryDownload")
    expect(page.locator("#token")).to_have_value("")
    expect(page.locator("#repo")).to_have_value("owner/repo")
    expect(page.locator("#remote")).to_have_value(path)
    expect(page.locator("#download")).to_contain_text("Resume")
    page.click("#download")
    expect(page.locator("#file")).to_have_value("example.gguf")
    assert fetch.call_args.kwargs["headers"] == {"Range": "bytes=37-"}
    verified_hub.assert_not_called()
    assert not app.info()["unfinished"] and not app.info()["download_issue"]
    assert not app.pending_download.exists()
    assert (app.catalog.models / "example.gguf").read_bytes() == payload
    page.click("aside summary")
    page.once("dialog", lambda d: d.accept("custom-weights"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("custom-weights")
    assert app.saved()["custom-weights"]["folder"] == "Q4/"
    page.reload()
    expect(page.locator("#file")).to_have_value("example.gguf")
    expect(page.locator("#mtp")).not_to_be_checked()
    page.click("#manage")
    expect(page.locator("#remote")).to_have_value(path)
    expect(page.locator("#repo")).to_have_value("owner/repo")


def test_stop_download_run_chat_resume_and_restart(
    service, page, monkeypatch, http_server
):
    app, url = service
    path = "Q4/personal.gguf"
    payload = b"GGUF" + bytes(range(128))
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": path,
                "lfs": {"sha256": sha256(payload).hexdigest(), "size": len(payload)},
            }
        ],
    }
    paused = threading.Event()

    def stream():
        yield payload[:53]
        paused.set()
        assert app.cancel.wait(10)
        yield payload[53:]

    def response(chunks):
        r = MagicMock(status_code=206, ok=True)
        offset = 53 if isinstance(chunks, list) else 0
        r.headers = {"Content-Range": f"bytes {offset}-131/132"}
        r.__enter__.return_value = r
        r.iter_content.return_value = chunks
        return r

    fetch = Mock(
        side_effect=[metadata, response(stream()), metadata, response([payload[53:]])]
    )
    monkeypatch.setattr(requests, "get", fetch)
    page.click("#manage")
    page.fill("#repo", "owner/weights")
    page.fill("#remote", path)
    page.click("#download")
    assert paused.wait(5)
    page.click("#stop")
    expect(page.locator("#status")).to_have_text("Stopped")
    assert (app.catalog.models / "personal.partial").read_bytes() == payload[:53]
    page.click("#new")
    page.fill("#prompt", "Use the installed model meanwhile")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    expect(page.locator("#retryDownload")).to_be_visible()
    page.click("#retryDownload")
    expect(page.locator("#repo")).to_have_value("owner/weights")
    expect(page.locator("#remote")).to_have_value(path)
    page.click("#download")
    expect(page.locator("#file")).to_have_value("personal.gguf")
    assert fetch.call_args.kwargs["headers"]["Range"] == "bytes=53-"
    assert (app.catalog.models / "personal.gguf").read_bytes() == payload
    assert not app.pending_download.exists()
    for file in app.catalog.models.glob("*.gguf"):
        if file.name != "personal.gguf":
            file.unlink()
    restarted = http_server.app = Controller(app.root, Fake())
    restarted.setup("auto")
    assert not restarted.active and fetch.call_count == 4
    fresh = page.context.new_page()
    try:
        fresh.goto(url + "/#" + restarted.key)
        expect(fresh.locator("#file")).to_have_value("personal.gguf")
        fresh.fill("#prompt", "New request after restart")
        fresh.click("#send")
        expect(fresh.locator("#status")).to_have_text("Finished")
        assert restarted.runtime.data["file"] == "personal.gguf"
        assert not restarted.runtime.data["mtp"]
        assert fetch.call_count == 4
    finally:
        fresh.close()


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("page", ["empty-library"], indirect=True)
def test_first_prompt_download_owned_across_tabs_and_disconnection(
    service, page, monkeypatch, stop
):
    from test_downloads import Hub

    app, url = service
    app.runtime.run = Mock(return_value="done")
    release = threading.Event()

    def stream(response, count):
        def chunks(size):
            yield response.content[:37]
            assert release.wait(20)
            yield response.content[37:]

        if count == 1:
            response.iter_content = chunks

    hub = Hub("12", stream)
    download = Mock(side_effect=hub)
    monkeypatch.setattr(requests, "get", download)
    app.setup("auto")
    page.reload()
    page.select_option("#preset", "ultra-small-simple")
    expect(page.locator("#modelCard")).to_contain_text("simple tasks only")
    page.select_option("#preset", "12")
    page.click("#manage")
    expect(page.locator("#remote")).to_have_value(
        PRESETS["12"]["folder"] + PRESETS["12"]["file"]
    )
    page.keyboard.press("Escape")
    other = page.context.new_page()
    try:
        other.goto(url + "/#" + app.key)
        expect(other.locator("#preset")).to_have_value("12")
        download.assert_not_called()
        page.fill("#prompt", "First request")
        page.click("#send")
        expect(other.get_by_role("progressbar")).to_have_attribute(
            "aria-valuenow", "37"
        )
        expect(other.locator("#output")).to_contain_text("First request")
        expect(page.locator("#transfer")).to_contain_text("Task queued")
        for w, h in [(320, 568), (740, 360), (1280, 800)]:
            other.set_viewport_size({"width": w, "height": h})
            for locator in ("#pauseDownload", "#stop", "#transfer"):
                box = other.locator(locator).bounding_box()
                assert box["x"] >= 0 and box["x"] + box["width"] <= w
                assert box["y"] >= 0 and box["y"] + box["height"] <= h
        other.get_by_role("button", name="Pause download").click()
        expect(page.locator("#status")).to_have_text("Paused")
        release.set()
        other.close()
        page.reload()
        expect(page.locator("#status")).to_have_text("Paused")
        expect(page.locator("#send")).to_have_count(0)
        expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "37")
        assert len(hub.calls) == 1
        app.runtime.run.assert_not_called()
        if stop:
            page.click("#stop")
            expect(page.locator("#status")).to_have_text("Stopped")
            app.runtime.run.assert_not_called()
            page.fill("#prompt", "Different request")
            page.click("#send")
        else:
            page.get_by_role("button", name="Resume download").click()
        expect(page.locator("#status")).to_have_text("Finished")
        app.runtime.run.assert_called_once()
        request = app.runtime.run.call_args.args[0]
        assert request["prompt"] == ("Different request" if stop else "First request")
        assert [offset for _, offset in hub.calls] == [0, 37, 0]
        assert not app.pending_download.exists()
        expect(page.locator("#transfer")).not_to_be_visible()
        page.select_option("#preset", "16")
        page.fill("#prompt", "Same files")
        with page.expect_response("**/run"):
            page.click("#send")
        expect(page.locator("#output")).to_contain_text("Same files")
        assert [offset for _, offset in hub.calls] == [0, 37, 0]
        assert app.runtime.run.call_count == 2
    finally:
        release.set()
        app.stop()
        if not other.is_closed():
            other.close()


def test_first_install_with_revoked_token_can_return_to_anonymous_download(
    service, page, monkeypatch, verified_hub
):
    from urllib.error import HTTPError

    app, _ = service
    app.catalog.token.save("hf_revokedTest")
    verified_hub.side_effect = HTTPError(
        "https://huggingface.co/api/whoami-v2", 401, "invalid", {}, None
    )
    file = PRESETS["12"]["file"]
    gguf = b"GGUF" + bytes(42)
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": PRESETS["12"]["folder"] + part,
                "lfs": {"sha256": sha256(gguf).hexdigest()},
            }
            for part in shards(file)
        ],
    }
    content = MagicMock(status_code=200, ok=True, headers={})
    content.__enter__.return_value = content
    content.iter_content.return_value = [gguf]
    get = Mock(side_effect=[metadata, content, content])
    monkeypatch.setattr(requests, "get", get)
    page.select_option("#preset", "12")
    page.click("#manage")
    page.click("#download")
    expect(page.locator("#retryReason")).to_contain_text("rejected")
    expect(page.locator("#token")).to_be_focused()
    assert "hf_revokedTest" not in app.pending_download.read_text()
    assert not get.called
    page.once("dialog", lambda d: d.accept())
    page.click("#forgetToken")
    expect(page.locator("#notice")).to_contain_text("Token removed")
    page.click("#download")
    expect(page.locator("#status")).to_have_text("Finished")
    assert verified_hub.call_count == 1 and get.call_count == 3
    assert all(
        "Authorization" not in call.kwargs["headers"] for call in get.call_args_list
    )
    assert not app.catalog.token.path.exists()
    assert (app.catalog.models / file).read_bytes() == gguf


def test_bad_upload_can_be_corrected_and_split_model_completed(service, page):
    app, _ = service
    upload = page.locator("#gguf")

    def part(number, valid=True):
        return dict(
            name=f"local-{number:05d}-of-00002.gguf",
            mimeType="application/octet-stream",
            buffer=(b"GGUF" if valid else b"bad!") + bytes(40),
        )

    page.click("#manage")
    upload.set_input_files(part(1, False))
    expect(page.locator("#notice")).to_contain_text("Invalid GGUF")
    assert not list(app.root.glob("upload-*"))
    upload.set_input_files(part(1))
    expect(page.locator("#notice")).to_contain_text("remaining GGUF")
    assert app.info()["unfinished"] == [part(1)["name"]]
    upload.set_input_files(part(2))
    expect(page.locator("#file")).to_have_value(part(1)["name"])
    assert not app.info()["unfinished"]
    page.reload()
    expect(page.locator("#file")).to_have_value(part(1)["name"])
    expect(page.locator("#preset")).to_have_value("")
    expect(page.locator("#mtp")).not_to_be_checked()
    assert not app.info()["token_present"]
    page.fill("#prompt", "Keep the request even if the uploaded model is removed")
    page.click("#manage")
    page.once("dialog", lambda d: d.accept())
    page.click("#remove")
    expect(page.locator("#notice")).to_have_text("Removed")
    assert not list(app.catalog.models.glob("local-*"))
    page.reload()
    expect(page.locator("#prompt")).to_have_value("Keep the request even if the uploaded model is removed")
    expect(page.locator("#preset")).to_have_value("")
    expect(page.locator("#send")).to_be_disabled()
    expect(page.locator("#restoreModel")).to_contain_text("missing")
    page.click("#restoreModel button")
    upload.set_input_files([part(1), part(2)])
    expect(page.locator("#notice")).to_have_text("Installed")
    page.keyboard.press("Escape")
    expect(page.locator("#send")).to_be_enabled()
    expect(page.locator("#file")).to_have_value(part(1)["name"])


def test_file_access_denied_reopens_custom_download_without_leaking_credentials(
    service, page, monkeypatch, verified_hub
):
    app, _ = service
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [{"rfilename": "q/model.gguf", "lfs": {"sha256": "0" * 64}}],
    }
    denied = MagicMock(status_code=403, ok=False)
    denied.__enter__.return_value = denied
    monkeypatch.setattr(requests, "get", Mock(side_effect=[metadata, denied]))
    page.click("#manage")
    page.fill("#repo", "owner/gated")
    page.fill("#remote", "q/model.gguf")
    page.fill("#token", "hf_secretReplacement")
    page.click("#download")
    expect(page.locator("#retryReason")).to_contain_text("license")
    expect(page.locator("#retryReason a")).to_have_attribute(
        "href", "https://huggingface.co/owner/gated"
    )
    expect(page.locator("#token")).to_be_focused()
    expect(page.locator("#token")).to_have_value("")
    expect(page.locator("#remote")).to_have_value("q/model.gguf")
    expect(page.locator("#repo")).to_have_value("owner/gated")
    assert verified_hub.call_count == 1 and not app.info()["token_present"]
    assert "hf_secretReplacement" not in json.dumps(app.info())
    assert "hf_secretReplacement" not in page.evaluate(
        "JSON.stringify([localStorage,sessionStorage])"
    )
    page.keyboard.press("Escape")
    page.reload()
    expect(page.locator("#retryDownload")).to_be_visible()
    expect(page.locator("#models")).not_to_be_visible()
    page.click("#retryDownload")
    expect(page.locator("#remote")).to_have_value("q/model.gguf")


def test_anonymous_rejection_prompts_once_and_reuses_token(
    service, page, monkeypatch, verified_hub
):

    app, _ = service
    payload = b"GGUF" + bytes(32)
    file = PRESETS["8"]["file"]
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "revision",
        "siblings": [
            {
                "rfilename": PRESETS["8"]["folder"] + part,
                "lfs": {"sha256": sha256(payload).hexdigest()},
            }
            for part in shards(file)
        ],
    }
    content = MagicMock(status_code=200, ok=True, headers={})
    content.__enter__.return_value = content
    content.iter_content.return_value = [payload]
    get = Mock(
        side_effect=[Mock(ok=False, status_code=401)] + [metadata, content, content] * 3
    )
    monkeypatch.setattr(requests, "get", get)
    app.setup("8")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator("#models")).to_be_visible()
    expect(page.locator("#token")).to_be_focused()
    expect(page.locator("#retryReason")).to_contain_text(
        "Paste a Hugging Face read token"
    )
    expect(page.locator("#remote")).to_have_value(PRESETS["8"]["folder"] + file)
    assert not app.active and len(app.info()["history"]) == 1
    assert get.call_args_list[0].kwargs["headers"] == {}
    page.fill("#token", "wrong")
    page.click("#download")
    expect(page.locator("#notice")).to_contain_text("hf_")
    verified_hub.assert_not_called()
    page.fill("#token", "hf_privateTestValue")

    def download_and_check_selection():
        previous = page.input_value("#history")
        restoring = bool(app.info()["session"]["missing"])
        with page.expect_response("**/download") as request:
            page.click("#download")
        ident = request.value.json()["id"]
        expect(page.locator("#models")).not_to_be_visible()
        # A reinstall restores the session without replacing its selected task.
        expect(page.locator("#history")).to_have_value(previous if restoring else ident)
        expect(page.locator("#output")).to_contain_text("Installed " + file)
        expect(page.locator("#status")).to_have_text("Finished")
        expect(page.locator("#file")).to_have_value(file)
        expect(page.locator("#remove")).to_be_enabled()

    download_and_check_selection()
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
    download_and_check_selection()
    assert get.call_count == 7
    assert verified_hub.call_count == 2
    for call in get.call_args_list[1:]:
        assert call.kwargs["headers"]["Authorization"] == "Bearer hf_privateTestValue"
    for log in app.history.glob("*.log"):
        assert "hf_privateTestValue" not in log.read_text()
    if not page.locator("#manage").is_visible():
        page.click("#settings")
    page.click("#manage")
    page.once("dialog", lambda d: d.accept())
    page.click("#forgetToken")
    expect(page.locator("#notice")).to_contain_text("Token removed")
    assert not app.catalog.token.path.exists()
    page.once("dialog", lambda d: d.accept())
    page.click("#remove")
    expect(page.locator("#notice")).to_have_text("Removed")
    download_and_check_selection()
    assert get.call_count == 10
    assert verified_hub.call_count == 2
    assert all(
        "Authorization" not in call.kwargs["headers"]
        for call in get.call_args_list[-3:]
    )


def test_model_library_and_image_permissions(service, page, monkeypatch):

    app, url = service
    partial = app.catalog.models / "example.partial"
    partial.write_bytes(b"GGUF")

    def download(data, log, cancel, *, transfer):
        assert data["file"] == "custom.gguf"
        (app.catalog.models / "custom.gguf").write_bytes(b"GGUF" + bytes(32))

    monkeypatch.setattr(app.catalog, "download", download)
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
    expect(page.locator("#error")).to_contain_text("no vision adapter")
    expect(page.locator("#attach")).to_be_disabled()
    page.select_option("#preset", "48")
    page.evaluate(paste)
    expect(page.locator("#prompt")).not_to_have_value("")
    assert len(list((app.projects / "sandbox").glob("*.png"))) == 1


@pytest.mark.parametrize("head_first", [True, False])
def test_gemma_local_upload_selects_the_main_model(page, service, head_first):
    from paranoid_ai.catalog import model_files
    from paranoid_ai.presets import GEMMA

    app, _ = service
    page.click("#manage")
    files = [
        dict(name=f, mimeType="application/octet-stream", buffer=b"GGUF" + bytes(32))
        for f in model_files(GEMMA)
    ]
    page.locator("#gguf").set_input_files(files[::-1] if head_first else files)
    expect(page.locator("#file")).to_have_value(GEMMA)
    expect(page.locator("#preset")).to_have_value("Gemma")
    expect(page.locator("#mtp")).to_be_checked()
    assert not app.info()["unfinished"]


def test_host_mode_requires_separate_explicit_consent_and_exact_command(page, service):
    from paranoid_ai.handoff import review

    app, _ = service
    page.fill("#prompt", "Check a file")
    page.click("#hostReview")
    expect(page.locator("#reviewEach")).to_be_checked()
    page.check("#hostConsent")
    page.fill("#hostTask", "Check a file again")
    expect(page.locator("#hostConsent")).not_to_be_checked()
    page.check("#hostConsent")
    page.check("#unattended")
    expect(page.locator("#hostConsent")).not_to_be_checked()
    expect(page.locator("#prepareHost")).to_be_disabled()
    expect(page.locator("#review")).to_contain_text("No further prompts")
    page.check("#hostConsent")
    page.click("#prepareHost")
    command = page.locator("#reviewCommand")
    expect(command).to_have_text(
        re.compile(
            r"^python3 -m paranoid_ai\.host --request [a-f0-9]{64} --unattended$"
        )
    )
    ident = command.inner_text().split()[-2]
    with pytest.raises(ValueError, match="mode"):
        review(app.root, ident)
    assert review(app.root, ident, unattended=True)[1] == "Check a file again"
    assert not hasattr(app.runtime, "data")
    page.keyboard.press("Escape")
    page.click("#hostReview")
    expect(page.locator("#reviewEach")).to_be_checked()
    expect(page.locator("#hostConsent")).not_to_be_checked()


def test_skills_browser_retries_syncs_saves_and_sends_only_ids(page, service):
    app, url = service
    page.route("**/skills", lambda route: route.abort(), times=1)
    page.click("aside > details > summary")
    page.click("#skills summary")
    expect(page.locator("#skills [role=alert]")).to_contain_text("Cannot reach")
    page.click("#skills button:text('Retry')")
    page.click("#skills button:text('None')")
    page.fill("#skills input[type=search]", "Ubuntu")
    expect(page.locator("#skill-linux-apt")).to_be_visible()
    page.fill("#skills input[type=search]", "PYTHON")
    expect(page.locator("#skill-test-python")).not_to_be_checked()
    page.click("#skills .check:has(#skill-test-python) .help button")
    expect(page.locator(".explanation:popover-open")).to_contain_text("test runner")
    page.keyboard.press("Escape")
    page.check("#skill-test-python")
    page.click("#retryLimits summary")
    expect(page.locator("#retries")).to_have_value("1")
    page.fill("#retries", "3")
    page.fill("#plan_attempts", "4")
    page.fill("#compaction_retries", "0")
    page.once("dialog", lambda dialog: dialog.accept("focused"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("focused")
    assert app.saved()["focused"]["skills"] == ["test-python"]
    assert app.saved()["focused"]["retries"] == 3
    page.reload()
    page.click("aside > details > summary")
    page.click("#skills summary")
    expect(page.locator("#skill-test-python")).to_be_checked()
    expect(page.locator("#skill-debug-python")).not_to_be_checked()
    expect(page.locator("#compaction_retries")).to_have_value("0")
    other = page.context.new_page()
    try:
        other.goto(url + "/#" + app.key)
        other.click("aside > details > summary")
        other.click("#retryLimits summary")
        expect(other.locator("#plan_attempts")).to_have_value("4")
        other.fill("#retries", "2")
        other.press("#retries", "Tab")
        expect(page.locator("#retries")).to_have_value("2")
        other.click("#skills summary")
        expect(other.locator("#skills input:checked")).to_have_count(1)
        other.check("#skill-git")
        expect(page.locator("#skill-git")).to_be_checked()
        other.set_viewport_size({"width": 320, "height": 550})
        other.click("#settings")
        other.fill("#skills input[type=search]", "design")
        assert other.locator("aside").evaluate("el=>el.scrollWidth<=el.clientWidth")
        expect(other.locator("#skill-design-functional")).to_be_visible()
    finally:
        other.close()
    page.click("label:has([value=direct])")
    expect(page.locator("#skills")).to_have_count(0)
    expect(page.locator("#retryLimits")).to_have_count(0)
    page.click("label:has([value=harness])")
    page.fill("#prompt", "Exercise the skills setting")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["skills"] == ["test-python", "git"]
    assert app.runtime.data["retries"] == 2
    assert app.runtime.data["plan_attempts"] == 4


def test_thinking_depth_follows_preset_and_syncs_only_the_portable_choice(page, service):
    app, url = service
    for part in shards(PRESETS["Qwen38"]["file"]):
        (app.catalog.models / part).touch()
    page.click("aside > details > summary")
    depth = page.locator("#thinking")
    for key, preset in PRESETS.items():
        page.select_option("#preset", key)
        expect(depth).to_have_value("xhigh" if "xhigh" in preset["thinking_levels"] else "high")
        expect(page.locator("#budget")).to_have_value("8192")
        expect(page.locator("#critical")).to_have_value("0")
        assert depth.locator("option").evaluate_all("opts=>opts.map(o=>o.value)") == list(preset["thinking_levels"])
    page.select_option("#preset", "Gemma")
    expect(depth.locator("option:checked")).to_have_text("High (on)")
    depth.select_option("off")
    expect(page.locator("label[for=budget]")).to_contain_text("inactive")
    expect(page.locator("#budget")).to_be_disabled()
    expect(page.locator("#critical")).to_be_disabled()
    page.select_option("#preset", "Qwen38")
    expect(depth.locator("option:checked")).to_have_text("Extra high")
    expect(page.locator("label[for=budget]")).not_to_contain_text("inactive")
    depth.select_option("medium")
    page.once("dialog", lambda dialog: dialog.accept("careful"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("careful")
    saved = app.saved()["careful"]
    assert saved["thinking"] == "medium" and "thinking_levels" not in saved
    page.reload()
    page.click("aside > details > summary")
    expect(depth).to_have_value("medium")
    other = page.context.new_page()
    try:
        other.goto(url + "/#" + app.key)
        other.click("aside > details > summary")
        expect(other.locator("#thinking")).to_have_value("medium")
        other.select_option("#thinking", "low")
        expect(depth).to_have_value("low")
    finally:
        other.close()
    page.fill("#prompt", "Use the lower setting.")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["thinking"] == "low"
    assert "thinking_levels" not in app.runtime.data


@pytest.mark.parametrize("width,height", [(320, 450), (390, 680), (1280, 800)])
def test_depth_and_full_skill_notes_fit_and_scroll(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    if width < 768:
        page.click("#settings")
    page.click("aside > details > summary")
    page.select_option("#thinking", "xhigh")
    depth = page.locator("#thinking")
    expect(depth).to_have_value("xhigh")
    depth.scroll_into_view_if_needed()
    expect(depth).to_be_in_viewport(ratio=1)
    assert page.locator("aside").evaluate("e=>e.scrollWidth <= e.clientWidth")
    page.click("label[for=thinking] + .help button")
    tip = page.locator(".explanation:popover-open")
    expect(tip).to_be_in_viewport(ratio=1)
    expect(tip).to_contain_text("Token budgets")
    page.keyboard.press("Escape")
    page.click("#skills summary")
    page.click("#skills .check:has(#skill-test-python) .help button")
    expect(tip).to_contain_text("test runner")
    expect(tip).to_be_in_viewport(ratio=1)
    expect(tip).to_have_css("white-space", "pre-line")
    assert tip.evaluate("e=>e.scrollWidth <= e.clientWidth")
    tip.evaluate("e=>e.scrollTop=e.scrollHeight")
    assert tip.evaluate("e=>e.scrollHeight-e.scrollTop <= e.clientHeight+1")
    page.keyboard.press("Escape")
    page.click("#skills .check:has(#skill-test-python) .help button")
    assert tip.evaluate("e=>e.scrollTop") == 0


def test_engine_selection_layer_offload_and_isolated_preset(page, service):
    app, _ = service
    page.click("aside summary")
    expect(page.locator("#engine option[value=local]")).to_contain_text("Vulkan")
    expect(page.locator("#engine option[value=external]")).to_be_disabled()
    page.select_option("#preset", "Glimmer")
    expect(page.locator("#context")).to_have_value("1048576")
    expect(page.locator("#dflash")).to_be_checked()
    expect(page.locator("#mtp")).to_have_count(0)
    expect(page.locator("#modelLabel")).to_contain_text("DFlash2")
    page.uncheck("#dflash")
    expect(page.locator("#modelLabel")).not_to_contain_text("DFlash2")
    page.select_option("#preset", "Nano")
    expect(page.locator("#context")).to_have_value(str(PRESETS["Nano"]["context"]))
    expect(page.locator("#top_k")).to_have_value("0")
    expect(page.locator("#mtp")).to_have_count(0)
    expect(page.locator("#modelCard")).to_contain_text("2-bit")
    page.select_option("#preset", "Qwen38")
    expect(page.locator("#budget")).to_have_value("8192")
    for key in ("8", "12", "16"):
        page.select_option("#preset", key)
        expect(page.locator("#dflash")).to_have_count(0)
        expect(page.locator("#lazy")).to_be_checked()
        expect(page.locator("#modelCard")).to_contain_text("32 GiB system RAM")
        expect(page.locator("#file")).to_have_value(PRESETS["12"]["file"])
        expect(page.locator("#mtp")).to_be_checked()
    page.select_option("#preset", "Gemma12")
    expect(page.locator("#preset option:checked")).to_have_text("16 GiB RAM · Gemma 4 12B QAT")
    expect(page.locator("#memory")).to_have_value("16")
    expect(page.locator("#context")).to_have_value("262144")
    expect(page.locator("#budget")).to_have_value("8192")
    expect(page.locator("#mtp")).to_be_checked()
    expect(page.locator("#lazy")).not_to_be_checked()
    page.select_option("#preset", "ultra-small-simple")
    expect(page.locator("#memory")).to_have_value("8")
    expect(page.locator("#modelCard")).to_contain_text("simple tasks only")
    expect(page.locator("#mtp")).to_be_checked()
    assert not app.active and not app.info()["history"]
    page.select_option("#preset", "24")
    expect(page.locator("#lazy")).to_be_checked()
    expect(page.locator("#memory")).to_have_value("24")
    expect(page.locator("#context")).to_have_value("98304")
    page.fill("#layers", "23")
    page.once("dialog", lambda dialog: dialog.accept("partial-gpu"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("partial-gpu")
    page.reload()
    expect(page.locator("#layers")).to_have_value("23")
    expect(page.locator("#lazy")).to_be_checked()
    page.select_option("#preset", "Gemma")
    expect(page.locator("#top_k")).to_have_value("64")
    expect(page.locator("#mtp")).to_be_checked()
    page.select_option("#preset", "Heretic")
    for field in ("access", "internet"):
        expect(page.locator("#" + field)).not_to_be_checked()
    expect(page.locator(".riskNote")).to_contain_text("Uncensored")
    page.reload()
    expect(page.locator("#access")).not_to_be_checked()
    page.select_option("#preset", "48")
    app.runtime.external = True
    page.check("#internet")
    page.click("aside summary")
    expect(page.locator("#engine option[value=external]")).to_be_enabled()
    page.select_option("#engine", "external")
    page.fill("#prompt", "test")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["external"] is True


def test_external_api_is_tab_local_and_never_leaks_to_a_local_run(page, service):
    app, url = service
    model = page.input_value("#file")
    page.click("aside > details > summary")
    page.fill("#temperature", "0.34")
    page.click("aside > details > summary")
    page.select_option("#file", "external-api")
    expect(page.locator("#preset")).to_be_hidden()
    expect(page.locator("#hostReview")).to_be_hidden()
    expect(page.locator("#api-api_key")).to_have_attribute("type", "password")
    page.click("label[for='api-base_url'] + .help button")
    expect(page.locator(".explanation:popover-open")).to_contain_text("host.docker.internal")
    page.keyboard.press("Escape")
    page.fill("#prompt", "question")
    page.click("#send")
    expect(page.locator("#error")).to_contain_text("base URL")
    page.fill("#api-base_url", "https://first.example/v1")
    page.fill("#api-model", "team/model")
    page.fill("#api-api_key", "never-copy")
    page.fill("#api-base_url", "https://example.test/v1")
    expect(page.locator("#api-base_url")).to_have_attribute("title", "https://example.test/v1")
    expect(page.locator("#api-api_key")).to_have_value("")
    page.fill("#api-api_key", "never-copy")
    page.click(".api-header summary")
    page.fill("#api-header", "X-API-Key")
    expect(page.locator("#api-api_key")).to_have_value("")
    page.fill("#api-api_key", "test-secret")
    page.click("aside > details:not(.api-header) > summary")
    expect(page.locator("#context")).to_be_visible()
    for hidden in ("#engine", "#layers", "#budget", "#savePreset", "#mtp"):
        expect(page.locator(hidden)).to_be_hidden()
    page.uncheck("#internet")
    expect(page.locator("#send")).to_be_disabled()
    expect(page.locator("#error")).to_contain_text("Enable Internet")
    assert not hasattr(app.runtime, "data")
    assert app.workspace.state["permissions"]["internet"]
    page.check("#internet")
    expect(page.locator("#error")).to_be_empty()
    page.click("label:has([value=direct])")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    expect(page.locator("#modelLabel")).to_have_text("team/model")
    expect(page.locator("#models")).not_to_be_visible()
    assert app.runtime.data["external"] and app.runtime.data["external_api"] == {
        "base_url": "https://example.test/v1", "model": "team/model",
        "api_key": "test-secret", "header": "X-API-Key",
    }
    page.click("#stats")
    expect(page.locator(".statsModel")).to_contain_text("team/model")
    page.keyboard.press("Escape")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#history")).to_have_value(page.input_value("#history"))
    expect(other.locator("#file")).to_have_value(model)
    expect(other.locator("#api-api_key")).to_have_count(0)
    assert "test-secret" not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    assert "test-secret" not in json.dumps([app.workspace.state, app.workspace.running, app.info()])
    assert all(b"test-secret" not in f.read_bytes() for f in app.history.iterdir())
    page.select_option("#file", model)
    expect(page.locator("#temperature")).to_have_value("0.34")
    page.fill("#prompt", "local question")
    page.click("#send")
    expect(page.locator("#output")).to_contain_text("local question")
    assert not app.runtime.data["external"] and "external_api" not in app.runtime.data
    page.select_option("#file", "external-api")
    expect(page.locator("#api-api_key")).to_have_value("")


def test_api_context_is_independent_of_hidden_local_budgets(service, page):
    app, url = service
    page.select_option("#preset", "Qwen38")
    model = page.input_value("#file")
    page.select_option("#file", "external-api")
    page.click("aside > details:not(.api-header) > summary")
    page.fill("#context", "8192")
    page.press("#context", "Enter")
    page.fill("#context", "8191")
    page.press("#context", "Enter")
    expect(page.locator("#context")).to_have_value("8192")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#preset")).to_have_value("Qwen38")
    expect(other.locator("#context")).to_have_value(str(PRESETS["Qwen38"]["context"]))
    page.select_option("#file", model)
    expect(page.locator("#context")).to_have_value(str(PRESETS["Qwen38"]["context"]))
    expect(page.locator("#budget")).to_have_value(str(PRESETS["Qwen38"]["budget"]))


@pytest.mark.parametrize("page", ["empty-library"], indirect=True)
def test_external_api_small_screen_no_local_models(page, service):
    app, _ = service
    page.set_viewport_size({"width": 320, "height": 568})
    page.reload()
    page.click("#settings")
    page.select_option("#file", "external-api")
    page.fill("#api-base_url", "http://host.docker.internal:9000/v1")
    page.fill("#api-model", "long/" + "x" * 150)
    page.click(".api-header summary")
    page.locator("#api-header").scroll_into_view_if_needed()
    expect(page.locator("#api-header")).to_be_in_viewport()
    assert page.locator("aside").evaluate("e => e.scrollWidth <= e.clientWidth")
    page.click("#settings")
    page.fill("#prompt", "remote")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["mode"] == "harness"
    assert app.runtime.data["external_api"]["api_key"] == ""
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("#meta").evaluate("e => e.scrollWidth <= e.clientWidth")
    page.reload()
    expect(page.locator("#file")).not_to_have_value("external-api")


def test_stats_live_history_and_untrusted_chat(page, service):
    app, _ = service
    finish = threading.Event()

    def run(data, log, cancel):
        app.runtime.telemetry(
            {
                "kind": "live",
                "generated": 21,
                "context": 72,
                "processed": 51,
                "speed": 31.25,
            }
        )
        log("9999 tokens/s")
        finish.wait(15)
        for i in (1, 2):
            app.runtime.telemetry(
                {
                    "kind": "call",
                    "input": 100,
                    "output": 50,
                    "cached": 25,
                    "speed": 40 * i,
                    "processed": 75,
                    "decode_ms": 1000 / i,
                    "prefill_ms": 500,
                    "accepted": 30,
                    "draft": 40,
                }
            )

    app.runtime.run = run
    page.fill("#prompt", "stats test")
    page.click("#send")
    try:
        expect(page.locator("#stats")).to_contain_text("31.3 tok/s")
        page.click("#stats")
        expect(page.locator("#runDetails")).to_contain_text("21 generated")
        expect(page.locator("#runDetails")).to_contain_text(f"72 / {PRESETS['48']['context']:,}")
        page.keyboard.press("Escape")
    finally:
        finish.set()
    expect(page.locator("#stats")).to_contain_text("80.0 tok/s")
    page.reload()
    for width, height in [(1280, 850), (390, 844), (320, 568), (844, 390)]:
        page.set_viewport_size({"width": width, "height": height})
        expect(page.locator("#stats")).to_contain_text("80.0 tok/s")
        page.click("#stats")
        for value in ("53.3 tok/s", "150.0 tok/s", "75.0%", "25.0%", "200", "100"):
            expect(page.locator("#runDetails")).to_contain_text(value)
        assert page.locator("#runDetails").evaluate(
            "el=>el.scrollWidth<=el.clientWidth"
        )
        page.keyboard.press("Escape")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    ident = page.input_value("#history")
    (app.history / (ident + ".stats.json")).write_text('{"model":{},"calls":2}')
    page.reload()
    expect(page.locator("#output")).to_contain_text("stats test")
    expect(page.locator("#stats")).to_have_count(0)
    page.click("#new")
    expect(page.locator("#stats")).to_have_count(0)
    page.locator("#archive").set_input_files(
        dict(
            name="import.json",
            mimeType="application/json",
            buffer=json.dumps(
                {"version": 1, "text": "9999 tokens/s", "stats": {"speed": 9999}}
            ).encode(),
        )
    )
    expect(page.locator("#output")).to_contain_text("9999")
    expect(page.locator("#stats")).to_have_count(0)


def test_mode_engine_matrix_reaches_the_worker_with_visible_settings(page, service, tmp_path):
    from feedback_agent.config import config_from_dict

    app, _ = service
    app.runtime.external = "https://configured.example/v1"
    app.runtime.validate = lambda data: Runtime.validate(app.runtime, data)
    rng = random.Random(813)
    scenarios = [(mode, engine) for mode in ("harness", "direct", "direct-tools")
                 for engine in ("local", "external", "api")]
    rng.shuffle(scenarios)
    page.click("aside > details > summary")
    file = page.input_value("#file")
    expect(page.locator("#engine option[value=external]")).to_be_enabled()
    for index, (mode, engine) in enumerate(scenarios):
        local, tools = engine == "local", mode != "direct"
        if page.input_value("#file") == "external-api":
            page.select_option("#file", file)
        page.select_option("#engine", "local")
        page.click(f"label:has([value={mode}])")
        if engine == "api":
            page.select_option("#file", "external-api")
            page.fill("#api-base_url", "https://team.example/v1")
            page.fill("#api-model", "team/coder")
        elif not local:
            page.select_option("#engine", "external")
        for selector in ("#memory", "#layers", "#lazy", "#batch", "#cache", "#mtp",
                         "#thinking", "#manage", "#savePreset", "#modelCard"):
            assert page.locator(selector).is_visible() == local, (selector, mode, engine)
        assert page.locator("#hostReview").is_visible() == (local and mode == "harness")
        assert page.locator("#critical").is_visible() == (mode == "harness" and engine != "api")
        assert page.locator("#tool_limit").is_visible() == (mode == "direct-tools")
        assert page.locator("#internet").is_visible() == (tools or not local)
        assert page.locator("#skills").is_visible() == (mode == "harness")
        values = {"temperature": index / 10, "context": 32768 + index, "top_p": 0.88, "request_minutes": 3}
        if engine != "api":
            values.update(top_k=0, budget=1024)
        if local:
            values.update(memory=36, layers=0, cache=0, batch=384)
        if mode == "harness":
            page.locator("#retryLimits").evaluate("e => e.open=true")
            values.update(retries=4)
        if mode == "direct-tools":
            values.update(tool_limit=5)
        if tools:
            values.update(request_attempts=6, compaction_retries=0)
        for key in rng.sample(list(values), len(values)):
            page.fill("#" + key, str(values[key]))
            page.press("#" + key, rng.choice(["Tab", "Enter"]))
        access = rng.choice([False, True])
        page.locator("#access").set_checked(access)
        prompt = f"{index}: {mode} via {engine}"
        page.fill("#prompt", prompt)
        with page.expect_response("**/run") as response:
            page.click("#send")
        assert response.value.ok, response.value.text()
        expect(page.locator("#output")).to_contain_text(prompt)
        expect(page.locator("#status")).to_have_text("Finished")
        data = app.runtime.data
        assert data["prompt"] == prompt and data["mode"] == mode
        assert all(data[key] == value for key, value in values.items())
        assert ("retries" in data) == (mode == "harness")
        assert ("request_attempts" in data) == tools
        assert ("tool_limit" in data) == (mode == "direct-tools")
        if not local:
            assert not {"file", "mtp", "memory", "batch", "layers", "thinking", "lazy"}.intersection(data)
        if engine == "api":
            assert not {"file", "budget", "critical", "top_k"}.intersection(data)
        remote = None if local else External(data, app.runtime.external)
        job = configure(data, remote.endpoint if remote else "http://local/v1")
        if remote:
            remote.prepare(job)
        assert job["access"] == (access and tools)
        assert job["internet"] == (not local or tools)
        config = config_from_dict(job["config"], tmp_path)
        model = config.implementation_model
        assert model.temperature == values["temperature"] and model.top_p == 0.88
        assert model.context_window == values["context"] and model.request_timeout_seconds == 180
        assert model.top_k == (None if engine == "api" else 0)
        assert model.reasoning_budget_tokens == values.get("budget", 0)
        if tools:
            assert model.retry_attempts == 6 and config.context_compaction.model_repair_attempts == 0
        if mode == "direct-tools":
            assert job["tool_limit"] == 5
        if mode == "harness":
            assert config.loop.max_approach_reattempts == 4


def test_changes_in_another_tab_disable_stale_edits_and_restore_preferences(service, page):
    app, url = service
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    for tab in (page, other):
        tab.click("aside > details > summary")
    page.fill("#critical", "27000")
    page.press("#critical", "Enter")
    expect(other.locator("#critical")).to_have_value("27000")
    page.fill("#budget", "5000")
    other.select_option("#thinking", "off")
    expect(page.locator("#budget")).to_be_disabled()
    expect(page.locator("#budget")).to_have_value("8192")
    page.click("label[for=budget] + .help button")
    expect(page.locator(".explanation:popover-open")).to_contain_text("Thinking is off")
    page.keyboard.press("Escape")
    other.select_option("#thinking", "high")
    expect(page.locator("#critical")).to_have_value("27000")
    page.fill("#critical", "28000")
    other.click("label:has([value=direct-tools])")
    expect(page.locator("#critical")).to_have_count(0)
    page.fill("#context", "32768")
    page.press("#context", "Enter")
    expect(page.locator("#settingNotice")).to_contain_text("Reset to automatic")
    expect(other.locator("#context")).to_have_value("32768")
    other.click("label:has([value=harness])")
    expect(page.locator("#critical")).to_have_value("0")
    page.fill("#budget", "0")
    page.press("#budget", "Enter")
    expect(other.locator("#critical")).to_be_disabled()
    page.click("#retryLimits summary")
    page.fill("#repairs", "1")
    page.press("#repairs", "Enter")
    expect(other.locator("#compromises")).to_be_disabled()
    expect(page.locator("#repeat_limit")).to_be_disabled()
    page.click("#resetRetries")
    expect(other.locator("#compromises")).to_be_enabled()
    expect(other.locator("#repeat_limit")).to_be_enabled()
    other.close()


def test_image_context_and_permission_are_per_turn_not_preset_edits(page, service, monkeypatch):
    from paranoid_ai.catalog import projector

    app, _ = service
    app.runtime.validate = lambda data: Runtime.validate(app.runtime, data)
    monkeypatch.setenv("PARANOID_DEVICE", "cpu")
    preset = PRESETS["24"]
    for part in model_files(preset["file"]):
        (app.catalog.models / part).touch()
    (app.catalog.models / projector(preset["file"])[2]).touch()
    page.reload()
    page.select_option("#preset", "24")
    page.click("aside > details > summary")
    expect(page.locator("#engine option:checked")).to_contain_text("CPU")
    expect(page.locator("#layers")).to_have_count(0)
    page.fill("#critical", "32000")
    page.press("#critical", "Enter")
    page.locator("#image").set_input_files(
        dict(name="chart.gif", mimeType="image/gif", buffer=b"GIF89a...")
    )
    expect(page.locator("#imageContext")).to_contain_text("49,152")
    expect(page.locator("#modelConfig")).to_contain_text("49,152")
    expect(page.locator("#error")).to_contain_text("Critical budget")
    expect(page.locator("#send")).to_be_disabled()
    page.press("#prompt", "Control+Enter")
    assert not app.active and not app.info()["history"]
    page.click("label:has([value=direct])")
    expect(page.locator("#error")).to_be_empty()
    expect(page.locator("label[for=internet]")).to_contain_text("Vision download")
    page.uncheck("#internet")
    page.uncheck("#access")
    expect(page.locator("#send")).to_be_disabled()
    page.check("#access")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["images"] and app.runtime.data["context"] == 49152
    assert app.runtime.data["layers"] == 0 and not app.runtime.data["internet"]
    expect(page.locator("#modelConfig")).to_contain_text("98,304")
    expect(page.locator("#internet")).to_have_count(0)
    page.click("label:has([value=harness])")
    expect(page.locator("#critical")).to_have_value("32000")
    page.fill("#prompt", "Text only")
    page.click("#send")
    expect(page.locator("#output")).to_contain_text("Text only")
    assert app.runtime.data["context"] == 98304 and app.runtime.data["critical"] == 32000
    assert "images" not in app.runtime.data


def test_api_grants_do_not_enable_tools_or_network_for_a_local_preset(service, page):
    app, url = service
    page.uncheck("#internet")
    page.uncheck("#access")
    local = page.input_value("#file")
    page.select_option("#file", "external-api")
    page.check("#internet")
    page.check("#access")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#internet")).not_to_be_checked()
    expect(other.locator("#access")).not_to_be_checked()
    page.select_option("#file", local)
    page.fill("#prompt", "Still offline")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert not any(app.runtime.data[key] for key in ("internet", "access", "external"))
    other.close()


def test_direct_tools_mode_settings_and_layout(page, service):
    app, _ = service
    expect(page.locator("input[value=harness]")).to_be_checked()
    page.get_by_role("radio", name="Direct + tools").check()
    page.click(".tools .help button")
    expect(page.locator(".explanation:popover-open")).to_contain_text("without review")
    page.keyboard.press("Escape")
    page.click("aside > details > summary")
    expect(page.locator("#skills, #retryLimits")).to_have_count(0)
    limit = page.locator("#tool_limit")
    expect(limit).to_have_value("12")
    page.click(".field:has(#tool_limit) .help button")
    expect(page.locator(".explanation:popover-open")).to_contain_text("infinite loops")
    page.keyboard.press("Escape")
    for value in ("-1", "1.5", "0", "abc"):
        limit.fill(value)
        limit.blur()
        expect(limit).to_have_value("12")
    limit.fill("")
    limit.blur()
    expect(limit).to_have_value("")
    limit.fill("4")
    limit.blur()
    page.once("dialog", lambda dialog: dialog.accept("limited"))
    page.click("#savePreset")
    expect(page.locator("#preset")).to_have_value("limited")
    assert app.saved()["limited"]["tool_limit"] == 4
    page.reload()
    expect(page.locator("input[value=direct-tools]")).to_be_checked()
    expect(limit).to_have_value("4")
    page.click("label:has([value=direct])")
    expect(limit).to_have_count(0)
    page.click("label:has([value=direct-tools])")
    expect(limit).to_have_value("4")
    for w, h in [(1280, 820), (910, 650), (741, 620), (390, 844), (375, 667), (320, 568)]:
        page.set_viewport_size({"width": w, "height": h})
        assert page.locator(".tools").evaluate("el=>el.scrollWidth<=el.clientWidth"), w
        for item in (".mode", ".tools .help button", "#send"):
            expect(page.locator(item)).to_be_in_viewport(ratio=1)
    page.fill("#prompt", "Use tools if needed")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["mode"] == "direct-tools" and app.runtime.data["tool_limit"] == 4
    page.click("#stats")
    expect(page.locator("#runDetails")).to_contain_text("Direct + tools")


def close_last_tab(tab, app):
    tab.close()
    deadline = time.monotonic() + 3
    while app.workspace.clients and time.monotonic() < deadline:
        time.sleep(0.01)
    assert app.workspace.clients == 0


def test_last_tab_keeps_unsent_text_images_and_valid_settings_without_replay(service, page):
    from paranoid_ai.catalog import projector

    app, url = service
    (app.catalog.models / projector(PRESETS["48"]["file"])[2]).touch()
    browser = page.context.browser
    page.fill("#project", "restore-me")
    page.press("#project", "Enter")
    page.click("label:has([value=direct])")
    page.fill("#prompt", "unsent " + "long text " * 2000)
    page.locator("#image").set_input_files(
        dict(name="test.gif", mimeType="image/gif", buffer=b"GIF89a...")
    )
    expect(page.locator("#prompt")).to_have_value(re.compile("/project/attachment-"))
    draft = page.input_value("#prompt")
    page.click("aside > details > summary")
    page.fill("#top_k", "42")
    page.fill("#temperature", "0.34")
    # Closing a focused field need not fire a native blur.
    close_last_tab(page, app)
    assert not app.saved() and not app.info()["history"]
    for bad_edit in [True, False]:
        fresh = browser.new_page()  # no storage, opener or shared browsing context
        fresh.goto(url + "/#" + app.key)
        expect(fresh.locator("#prompt")).to_have_value(draft)
        expect(fresh.locator("#project")).to_have_value("restore-me")
        expect(fresh.locator("[value=direct]")).to_be_checked()
        expect(fresh.locator("#temperature")).to_have_value("0.34")
        expect(fresh.locator("#top_k")).to_have_value("42")
        assert "unsent" not in fresh.evaluate("JSON.stringify([localStorage,sessionStorage])")
        assert not app.info()["history"]
        if bad_edit:
            fresh.click("aside > details > summary")
            fresh.fill("#temperature", "-1")
            close_last_tab(fresh, app)
    fresh.click("#send")
    expect(fresh.locator("#status")).to_have_text("Finished")
    assert app.runtime.data["attachments"] == [draft.strip().split("/project/")[-1]]
    assert len(app.runtime.data["images"]) == 1
    assert app.runtime.data["prompt"] == draft
    expect(fresh.locator("#prompt")).to_have_value("")
    close_last_tab(fresh, app)
    assert app.workspace.state["prompt"] == "" and app.workspace.state["attachments"] == []
    assert len(app.info()["history"]) == 1


def test_rapid_edits_are_visible_without_any_websocket_acknowledgements(service, page):
    app, url = service
    page.fill("#prompt", "Ready")
    other = page.context.new_page()
    other.add_init_script("""window.WebSocket = class extends WebSocket {
      constructor(...args) {
        super(...args);
        const messages = [];
        const hold = event => {
          event.stopImmediatePropagation();
          messages.push(event.data);
        };
        window.delayReplies = () => this.addEventListener("message", hold, true);
        window.resumeReplies = () => {
          this.removeEventListener("message", hold, true);
          messages.forEach(data => this.dispatchEvent(new MessageEvent("message", {data})));
          return messages.length;
        };
      }
    }""")
    other.goto(url + "/#" + app.key)
    expect(other.locator("#prompt")).to_have_value("Ready")
    other.evaluate("delayReplies()")
    text = "Typing a complete sentence without a single server reply."
    other.fill("#prompt", "")
    other.locator("#prompt").press_sequentially(text)
    expect(other.locator("#prompt")).to_have_value(text)
    expect(page.locator("#prompt")).to_have_value(text)
    assert other.evaluate("resumeReplies()") > 0
    expect(other.locator("#prompt")).to_have_value(text)
    expect(other.locator("#draftConflict")).to_have_count(0)
    page.fill("#prompt", "Editing in the other tab now")
    expect(other.locator("#prompt")).to_have_value("Editing in the other tab now")


@pytest.mark.parametrize("competing", [False, True])
def test_interrupted_draft_reconnects_without_replaying_over_another_tab(service, page, competing):
    app, url = service
    page.fill("#prompt", "Start here")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#prompt")).to_have_value("Start here")
    other.evaluate("""() => {
      const send = WebSocket.prototype.send;
      WebSocket.prototype.send = function(message) {
        if (!("draftId" in JSON.parse(message))) return send.call(this, message);
        window.breakLink = () => {
          WebSocket.prototype.send = send;
          this.close();
        };
      };
    }""")
    other.fill("#prompt", "Lost in flight")
    if competing:
        page.fill("#prompt", "Another writer")
        page.click("label:has([value=direct])")
        expect(other.locator("[value=direct]")).to_be_checked()
    with other.expect_websocket():
        other.evaluate("breakLink()")
    if competing:
        expect(other.locator("#draftConflict")).to_contain_text("Another writer")
        expect(page.locator("#prompt")).to_have_value("Another writer")
    else:
        expect(page.locator("#prompt")).to_have_value("Lost in flight")
        expect(other.locator("#draftConflict")).to_have_count(0)
    expect(other.locator("#prompt")).to_have_value("Lost in flight")
    assert not app.info()["history"]


@pytest.mark.parametrize("keep_mine", [False, True])
def test_simultaneous_edits_require_a_choice_and_never_silently_overwrite(service, page, keep_mine):
    app, url = service
    page.fill("#prompt", "Same starting point")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#prompt")).to_have_value("Same starting point")
    other.evaluate("""() => {
      const send = WebSocket.prototype.send, held = [];
      WebSocket.prototype.send = function(message) {
        if ("prompt" in JSON.parse(message)) held.push([this,message]);
        else send.call(this,message);
      };
      window.releaseFirst = () => {
        const [socket, message] = held.shift();
        socket.addEventListener("message", event => {
          if (JSON.parse(event.data).draftConflict) document.body.dataset.rejected = "yes";
        });
        send.call(socket, message);
      };
      window.releaseDraft = () => {
        WebSocket.prototype.send = send;
        held.forEach(([s,msg]) => send.call(s,msg));
      };
    }""")
    other.fill("#prompt", "My draft")
    other.locator("#prompt").press_sequentially(" in progress")
    page.fill("#prompt", "The shared draft")
    page.click("label:has([value=direct])")
    expect(other.locator("[value=direct]")).to_be_checked()
    expect(other.locator("#prompt")).to_have_value("My draft in progress")
    other.evaluate("releaseFirst()")
    expect(other.locator("body")).to_have_attribute("data-rejected", "yes")
    expect(other.locator("#draftConflict")).to_have_count(0)
    expect(other.locator("#prompt")).to_have_value("My draft in progress")
    other.evaluate("releaseDraft()")
    warning = other.locator("#draftConflict")
    expect(warning).to_contain_text("The shared draft")
    expect(other.locator("#prompt")).to_have_value("My draft in progress")
    expect(page.locator("#prompt")).to_have_value("The shared draft")
    expect(page.locator("#draftConflict")).to_have_count(0)
    expect(other.locator("#send")).to_be_disabled()
    other.press("#prompt", "Control+Enter")
    other.fill("#prompt", "Revised mine")
    page.fill("#prompt", "Shared " + "z" * 1000)
    expect(warning).to_contain_text("Shared " + "z" * 1000)
    expect(other.locator("#prompt")).to_have_value("Revised mine")
    for width, height in [(320, 568), (844, 390), (1250, 820)]:
        other.set_viewport_size(dict(width=width, height=height))
        assert other.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for action in ("Keep mine", "Use shared"):
            expect(warning.get_by_role("button", name=action)).to_be_in_viewport(ratio=1)
    warning.get_by_role("button", name="Keep mine" if keep_mine else "Use shared").click()
    for tab in page, other:
        expect(tab.locator("#draftConflict")).to_have_count(0)
        expect(tab.locator("#prompt")).to_have_value("Revised mine" if keep_mine else "Shared " + "z" * 1000)
    other.fill("#prompt", "Editing normally again")
    expect(page.locator("#prompt")).to_have_value("Editing normally again")
    assert not app.info()["history"]


@pytest.mark.parametrize("mode", ["direct", "direct-tools"])
def test_shared_tabs_reconnect_rehydrate_stop_and_follow_up(service, page, mode):
    app, url = service

    def run(data, log, cancel):
        log("===== Assistant =====")
        log("answer to " + data["prompt"])
        if data["prompt"] == "running":
            cancel.wait(25)
        return "answer to " + data["prompt"]

    app.runtime.run = Mock(side_effect=run)
    page.fill("#project", "shared")
    page.click("aside summary")
    page.fill("#top_k", "35")
    page.click(f"label:has([value={mode}])")
    page.fill("#prompt", "shared unsent draft")
    second = page.context.new_page()
    second.add_init_script("""window.sockets=[];window.WebSocket=class extends WebSocket {
      constructor(...args){ super(...args); window.sockets.push(this) }
    }""")
    try:
        second.goto(url + "/#" + app.key)
        expect(second.locator("#prompt")).to_have_value("shared unsent draft")
        expect(second.locator("#project")).to_have_value("shared")
        expect(second.locator("#top_k")).to_have_value("35")
        expect(second.locator(f"[value={mode}]")).to_be_checked()
        with second.expect_websocket(timeout=5000) as connection:
            second.evaluate("sockets[0].close()")
            page.fill("#prompt", "running")
        assert connection.value.url.endswith("/sync")
        expect(second.locator("#prompt")).to_have_value("running")
        second.click("#send")
        for tab in [page, second]:
            expect(tab.locator("#stop")).to_be_visible()
            expect(tab.locator("#working")).to_be_visible()
            expect(tab.locator("#output")).to_contain_text("answer to running")
        ident = app.active
        second.reload()
        expect(second.locator("#history")).to_have_value(ident)
        expect(second.locator("#output")).to_contain_text("answer to running")
        page.set_viewport_size({"width": 320, "height": 568})
        page.click("#settings")
        expect(page.locator("#stopDrawer")).to_be_visible()
        page.click("#stopDrawer")
        page.click("#settings")
        for tab in [page, second]:
            expect(tab.locator("#status")).to_have_text("Stopped", timeout=3000)
            expect(tab.locator("#working")).to_have_count(0)
        second.click("#continue")
        expect(page.locator("#continue")).to_have_attribute("aria-pressed", "true")
        second.fill("#prompt", "one more request")
        second.click("#send")
        expect(page.locator("#output")).to_contain_text("answer to one more request")
        expect(page.locator("#output")).to_contain_text("Earlier user")
        assert app.runtime.run.call_count == 2
        assert app.runtime.run.call_args.args[0]["mode"] == mode
        assert app.runtime.run.call_args.args[0]["history"] == [
            {"role": "user", "content": "running"},
            {"role": "assistant", "content": "answer to running"},
        ]
        expect(page.locator("#history")).not_to_have_value(ident)
        page.click("#new")
        expect(second.locator("#history")).to_have_value("")
        expect(second.locator("#prompt")).to_have_value("")
    finally:
        app.stop()
        second.close()


def test_delayed_poll_double_send_and_stop_during_inflight_pause(service, page):
    app, _ = service

    def run(data, log, cancel):
        cancel.wait(20)

    app.runtime.run = Mock(side_effect=run)
    page.evaluate("""() => {
        // Hold responses after the controller has handled each request.
        const original = window.fetch;
        const delayed = new Set(['/info', '/pause-task']);
        window.releases = {};
        window.posts = [];
        window.states = [];
        new MutationObserver(() => states.push(document.querySelector('#status').textContent))
          .observe(document.querySelector('#status'), {subtree:true, childList:true, characterData:true});
        window.fetch = async (path, opts) => {
            if (opts.method === 'POST') posts.push(path);
            const reply = await original(path, opts);
            if (delayed.delete(path))
                await new Promise(resolve => {
                    releases[path] = resolve;
                    document.body.setAttribute("data-held", path);
                });
            return reply;
        };
    }""")
    try:
        expect(page.locator("body")).to_have_attribute("data-held", "/info")
        page.fill("#prompt", "Please start only once")
        page.evaluate("""() => {
            const send = document.querySelector('#send');
            send.click();
            send.click();
        }""")
        expect(page.locator("#stop")).to_be_visible()
        page.evaluate("releases['/info']()")
        expect(page.locator("#pauseTask")).to_be_visible()
        assert "Ready" not in page.evaluate("states")
        page.click("#pauseTask")
        expect(page.locator("body")).to_have_attribute("data-held", "/pause-task")
        expect(page.locator("#stop")).to_be_enabled()
        page.click("#stop")
        expect(page.locator("#status")).to_have_text("Stopped")
        page.evaluate("releases['/pause-task']()")
        expect(page.locator("#send")).to_be_enabled()
        expect(page.locator("#error")).to_be_empty()
        assert page.evaluate("posts") == ["/run", "/pause-task", "/stop"]
        app.runtime.run.assert_called_once()
    finally:
        app.stop()


def test_pause_task_acknowledgement_reload_resume_and_stop_across_tabs(service, page):
    app, url = service
    checkpoint = threading.Event()
    resumed = threading.Event()

    def run(data, log, cancel):
        marker = app.runtime.control_dir / "pause"
        assert checkpoint.wait(15)
        for index in range(2):
            while not marker.exists():
                if cancel.wait(0.02):
                    return
            app.runtime.telemetry(dict(kind="paused", generation=int(marker.read_text())))
            while marker.exists():
                if cancel.wait(0.02):
                    return
            resumed.set()
        return "finished"

    app.runtime.run = Mock(side_effect=run)
    app.runtime.interrupt = Mock()
    other = page.context.new_page()
    try:
        page.fill("#prompt", "Pause safely")
        page.click("#send")
        page.click("#pauseTask")
        expect(page.locator("#status")).to_have_text("Pausing")
        other.goto(url + "/#" + app.key)
        expect(other.locator("#working")).to_contain_text("Pausing")
        checkpoint.set()
        expect(other.locator("#status")).to_have_text("Paused")
        expect(page.locator("#working .spin")).to_have_count(0)
        other.reload()
        expect(other.locator("#pauseTask")).to_have_attribute("aria-label", "Resume task")
        ident = app.active
        with pytest.raises(ValueError, match="already running"):
            app.action("download", {"repo": "unused/mock", "file": "other.gguf"})
        other.click("#pauseTask")
        assert resumed.wait(3)
        expect(page.locator("#status")).to_have_text("Running")
        page.click("#pauseTask")
        expect(other.locator("#status")).to_have_text("Paused")
        other.click("#stop")
        expect(page.locator("#status")).to_have_text("Stopped")
        expect(page.locator("#send")).to_be_enabled()
        app.runtime.interrupt.assert_called_once()
        app.runtime.run.assert_called_once()
        assert app.runtime.control_dir is None
        with pytest.raises(ValueError, match="cannot be paused"):
            app.action("resume-task", {"id": ident})
    finally:
        checkpoint.set()
        other.close()
        app.stop()


def test_first_edit_from_a_tab_joining_a_cli_task_is_not_a_conflict(service):
    app, url = service
    running, release = threading.Event(), threading.Event()

    def run(data, log, cancel):
        running.set()
        assert release.wait(15)

    app.runtime.run = run
    try:
        app.action("run", dict(PRESETS["48"], project="cli", prompt="request",
                               mode="harness", internet=True, access=True))
        assert running.wait(3)
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox"])
            tab = browser.new_page()
            tab.goto(url + "/#" + app.key)
            expect(tab.locator("#project")).to_have_value("cli")
            tab.click("aside > details > summary")
            expect(tab.locator("#thinking")).to_have_value("xhigh")
            expect(tab.locator("#budget")).to_have_value("8192")
            tab.fill("#temperature", "0.33")
            tab.press("#temperature", "Enter")
            tab.fill("#prompt", "queued")
            other = browser.new_page()
            other.goto(url + "/#" + app.key)
            expect(other.locator("#prompt")).to_have_value("queued")
            expect(other.locator("#temperature")).to_have_value("0.33")
            assert app.workspace.running["options"]["temperature"] != 0.33
            browser.close()
    finally:
        release.set()


def test_preset_switch_cancels_same_file_draft_and_wins_over_late_save(service, page):
    app, url = service
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    page.click("aside > details > summary")
    page.select_option("#preset", "12")
    expect(other.locator("#preset")).to_have_value("12")
    page.fill("#temperature", "0.11")
    other.select_option("#preset", "16")
    expect(page.locator("#preset")).to_have_value("16")
    expect(page.locator("#settingNotice")).to_contain_text("Draft discarded")
    page.press("#temperature", "Tab")
    expect(page.locator("#temperature")).to_have_value("1")
    assert app.workspace.state["options"]["vram"] == 16
    page.evaluate("""() => {
      const original = window.fetch;
      window.fetch = async (...args) => {
        const reply = await original(...args);
        if (args[0] === '/preset') await new Promise(resolve => {
          window.releaseSave = resolve;
          document.body.dataset.saving = 'true';
        });
        return reply;
      };
    }""")
    page.fill("#temperature", "0.44")
    page.once("dialog", lambda d: d.accept("shared-file"))
    page.click("#savePreset")
    expect(page.locator("body")).to_have_attribute("data-saving", "true")
    other.select_option("#preset", "Heretic")
    expect(page.locator("#preset")).to_have_value("Heretic")
    page.evaluate("releaseSave()")
    expect(page.locator("#settingNotice")).to_contain_text("Preset saved")
    for tab in (page, other):
        expect(tab.locator("#preset")).to_have_value("Heretic")
        expect(tab.locator("#file")).to_have_value(PRESETS["Heretic"]["file"])
        expect(tab.locator("#internet")).not_to_be_checked()
        expect(tab.locator("#access")).not_to_be_checked()
    saved = app.saved()["shared-file"]
    assert saved["temperature"] == 0.44 and saved["vram"] == 16
    page.select_option("#preset", "shared-file")
    expect(other.locator("#preset")).to_have_value("shared-file")
    expect(other.locator("#temperature")).to_have_value("0.44")
    assert app.workspace.state["options"]["vram"] == 16
    assert not app.active


@pytest.mark.parametrize("switch", [True, False], ids=["same-file", "same-preset"])
def test_preset_race_drops_a_delayed_edit_and_preserves_the_winning_selection(service, page, switch):
    app, url = service
    page.select_option("#preset", "12")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    expect(other.locator("#preset")).to_have_value("12")
    other.click("aside > details > summary")
    other.evaluate("""() => {
      const send = WebSocket.prototype.send;
      WebSocket.prototype.send = function(message) {
        if (JSON.parse(message).options?.retries === 17) {
          window.releaseEdit = () => send.call(this, message);
          document.body.dataset.edit = "held";
        } else send.call(this, message);
      };
    }""")
    other.click("#retryLimits summary")
    other.fill("#retries", "17")
    other.press("#retries", "Enter")
    expect(other.locator("body")).to_have_attribute("data-edit", "held")
    if switch:
        page.select_option("#preset", "16")
    else:
        page.uncheck("#internet")
    page.fill("#prompt", "switched")
    expect(other.locator("#prompt")).to_have_value("switched")
    other.evaluate("releaseEdit()")
    tier = "16" if switch else "12"
    expect(other.locator("#preset")).to_have_value(tier)
    expect(other.locator("#settingNotice")).to_contain_text("not applied")
    expect(page.locator("#settingNotice")).to_have_count(0)
    expect(other.locator("#retries")).to_have_value("1")
    assert app.workspace.state["options"]["vram"] == int(tier)
    assert app.workspace.state["preset"] == tier
    assert app.workspace.state["permissions"]["internet"] is switch
    assert not app.active


def test_switch_while_loading_keeps_one_live_model_and_stages_next_task(service, page):
    app, url = service
    for part in model_files(PRESETS["Gemma"]["file"]):
        (app.catalog.models / part).touch()
    loaded, finish, release = (threading.Event() for _ in range(3))
    calls = []

    def run(data, log, cancel):
        calls.append(data)
        if len(calls) == 1:
            app.runtime.model_phase = "loading"
            assert loaded.wait(20)
            app.runtime.model_phase = "loaded"
            app.runtime.telemetry(dict(kind="live", generated=3, context=7))
            assert finish.wait(20)
            app.runtime.model_phase = "unloading"
            assert release.wait(20)
        return "First answer"

    app.runtime.run = run
    other = page.context.new_page()
    try:
        page.fill("#prompt", "Use the first model")
        page.click("#send")
        expect(page.locator("#working")).to_contain_text("Loading")
        expect(page.locator("#pauseTask")).to_have_count(0)
        other.goto(url + "/#" + app.key)
        expect(other.locator("#staged")).to_contain_text("next task")
        # Fire changes without waiting for socket acknowledgements. Include
        # presets with identical files and different GPU placement policies.
        rng = random.Random(195)
        for tab in [other, page] * 3:
            tab.evaluate("""async keys => {
                const menu = document.querySelector('#preset');
                for (const key of keys) {
                    menu.value = key;
                    menu.dispatchEvent(new Event('change', {bubbles: true}));
                    await Promise.resolve();
                }
            }""", rng.sample(["12", "16", "8", "48", "24"], 5))
        page.fill("#prompt", "last choice pending")
        expect(other.locator("#prompt")).to_have_value("last choice pending")
        other.select_option("#preset", "Gemma")
        other.click("aside > details > summary")
        other.fill("#temperature", "0.31")
        other.press("#temperature", "Enter")
        expect(page.locator("#temperature")).to_have_value("0.31")
        expect(page.locator("#modelLabel")).to_contain_text("Next · Gemma")
        expect(page.locator("#working")).to_contain_text(PRESETS["48"]["label"])
        expect(page.locator("#manage")).to_be_disabled()
        expect(page.locator("#hostReview")).to_be_disabled()
        loaded.set()
        expect(other.locator("#working")).to_contain_text("Loaded")
        expect(other.locator("#working")).to_contain_text("Generating")
        expect(other.locator("#working [role=status]")).to_have_attribute("title", PRESETS["48"]["file"])
        assert calls[0]["temperature"] != 0.31
        assert calls[0]["file"] == PRESETS["48"]["file"]
        assert "vram" not in app.workspace.state["options"]
        assert len(calls) == 1
        other.close()
        page.reload()
        expect(page.locator("#working")).to_contain_text("Loaded")
        expect(page.locator("#preset")).to_have_value("Gemma")
        expect(page.locator("#file")).to_have_value(PRESETS["Gemma"]["file"])
        expect(page.locator("#temperature")).to_have_value("0.31")
        finish.set()
        expect(page.locator("#working")).to_contain_text("Unloading")
        expect(page.locator("#pauseTask")).to_have_count(0)
        page.fill("#prompt", "Use the next model")
        page.press("#prompt", "Control+Enter")
        expect(page.locator("#send")).to_have_count(0)
        release.set()
        expect(page.locator("#status")).to_have_text("Finished")
        expect(page.locator("#working")).to_have_count(0)
        expect(page.locator("#modelState")).to_have_text("Installed · Loads on send")
        page.click("#continue")
        page.click("#send")
        expect(page.locator("#output")).to_contain_text("Use the next model")
        assert len(calls) == 2
        assert calls[1]["temperature"] == 0.31
        assert calls[1]["file"] == PRESETS["Gemma"]["file"]
        assert calls[1]["history"][-1]["content"] == "First answer"
    finally:
        loaded.set()
        finish.set()
        release.set()
        app.stop()


def test_stop_and_replace_prompt_then_reopen_history(service, page):
    app, _ = service
    calls = []

    def run(data, log, cancel):
        calls.append(data)
        log("===== Assistant =====")
        log("Response " + str(len(calls)))
        if len(calls) == 1:
            cancel.wait(20)
        return "Response " + str(len(calls))

    app.runtime.run = run
    page.click("label:has([value=direct])")
    page.fill("#prompt", "first request")
    page.click("#send")
    try:
        expect(page.locator("#output")).to_contain_text("Response 1")
        first = page.input_value("#history")
        page.fill("#prompt", "replacement request")
        page.click("#stop")
        expect(page.locator("#status")).to_have_text("Stopped", timeout=3000)
        expect(page.locator("#prompt")).to_have_value("replacement request")
        page.click("#send")
        expect(page.locator("#output")).to_contain_text("Response 2")
        expect(page.locator("#status")).to_have_text("Finished")
        second = page.input_value("#history")
        assert first and second and first != second
        assert [c["prompt"] for c in calls] == ["first request", "replacement request"]
        assert not calls[1].get("history")
        page.reload()
        expect(page.locator("#history")).to_have_value(second)
        expect(page.locator("#output")).to_contain_text("replacement request")
        expect(page.locator("#output")).not_to_contain_text("first request")
        expect(page.locator("input[value=direct]")).to_be_checked()
        page.select_option("#history", first)
        expect(page.locator("#output")).to_contain_text("first request")
        expect(page.locator("#output")).to_contain_text("Stopped")
        expect(page.locator("#output")).not_to_contain_text("Response 2")
        assert len(calls) == 2
    finally:
        app.stop()


def test_task_finishes_while_tab_disconnected_no_resubmit(service, page):
    app, url = service
    app.runtime.run = Mock(return_value="one answer")
    second = page.context.new_page()
    try:
        second.goto(url + "/#" + app.key)
        page.fill("#prompt", "shared before disconnect")
        expect(second.locator("#prompt")).to_have_value("shared before disconnect")
        second.goto("about:blank")
        page.click("#send")
        expect(page.locator("#status")).to_have_text("Finished")
        ident = app.latest
        page.fill("#prompt", "my next question")
        second.goto(url + "/")
        expect(second.locator("#history")).to_have_value(ident)
        expect(second.locator("#output")).to_contain_text("shared before disconnect")
        expect(second.locator("#prompt")).to_have_value("my next question")
        assert app.runtime.run.call_count == 1
    finally:
        second.close()


def test_short_viewports_keep_chat_and_actions_in_reach(service, page):
    app, _ = service
    rng = random.Random(134)
    sizes = [(568, 320), (741, 481), (741, 640), (844, 390), (320, 480), (375, 667)]
    sizes.extend((rng.randint(320, 1280), rng.randint(320, 720)) for _ in range(12))

    def check(action):
        for width, height in sizes:
            page.set_viewport_size({"width": width, "height": height})
            bounds = page.evaluate(
                """action => {
                    const rect = id => document.querySelector(id).getBoundingClientRect();
                    return [document.documentElement.scrollWidth,
                        rect(action).bottom, rect("footer").bottom, rect("#output").height];
                }""",
                action,
            )
            assert bounds[0] <= width and max(bounds[1:3]) <= height + 1, (
                width,
                height,
                bounds,
            )
            if app.latest:
                assert bounds[3] >= 48, (width, height, bounds)

    def run(data, log, cancel):
        log("line\n" * 100)
        cancel.wait(20)

    app.runtime.run = run
    check("#send")
    page.fill("#prompt", "Watch the output")
    page.click("#send")
    try:
        expect(page.locator("#stats")).to_be_visible()
        check("#stop")
        page.click("#stop")
        expect(page.locator("#continue")).to_be_visible()
        page.fill("#prompt", "x" * 262145)
        expect(page.locator("#error")).to_contain_text("too large")
        check("#send")
    finally:
        app.stop()


def test_small_screen_advanced_deadlines_and_model_card(service, page):
    app, _ = service
    for field in ("deadline_minutes", "request_minutes"):
        expect(page.locator("#" + field)).to_have_value("")
    expect(page.locator("#modelCard a")).to_have_attribute(
        "href", "https://huggingface.co/" + PRESETS["48"]["repo"]
    )
    page.set_viewport_size({"width": 320, "height": 568})
    page.click("#settings")
    page.click("aside summary")
    page.fill("#deadline_minutes", "90")
    page.fill("#request_minutes", "12")
    expect(page.locator("#timeWarning")).to_contain_text("stop work")
    for width, height in [(320, 568), (375, 640), (700, 320), (844, 390), (1280, 720)]:
        page.set_viewport_size({"width": width, "height": height})
        assert page.locator("aside").evaluate("el=>el.scrollWidth<=el.clientWidth")
        for selector in (
            "#project",
            "#deadline_minutes",
            "#thinking",
            "#layers",
            "#savePreset",
            "#hostReview",
        ):
            control = page.locator(selector)
            control.scroll_into_view_if_needed()
            box = control.bounding_box()
            assert (
                0 <= box["x"]
                and box["x"] + box["width"] <= width
                and 0 <= box["y"]
                and box["y"] + box["height"] <= height
            )
    page.fill("#prompt", "deadline")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    assert (
        app.runtime.data["deadline_minutes"] == 90
        and app.runtime.data["request_minutes"] == 12
    )


def test_paste_reaches_controller_with_only_referenced_image(
    service, page, monkeypatch
):
    from test_downloads import Hub
    from paranoid_ai.catalog import projector

    app, _ = service
    hub = Hub("48")
    _, remote, alias = projector(PRESETS["48"]["file"])
    hub.files[remote] = b"GGUF" + bytes(44)
    monkeypatch.setattr(requests, "get", hub)
    page.evaluate("""async () => {
        const canvas=document.createElement('canvas');
        canvas.width=canvas.height=2;
        const blob=await new Promise(resolve=>canvas.toBlob(resolve));
        const dt=new DataTransfer();
        dt.items.add(new File([blob],"screenshot.png",{type:"image/png"}));
        document.querySelector('#prompt').dispatchEvent(new ClipboardEvent("paste",{bubbles:true,clipboardData:dt}));
    }""")
    expect(page.locator("#prompt")).to_have_value(re.compile("/project/attachment-"))
    file = page.input_value("#prompt").strip().split("/")[-1]
    assert (app.root / "attachments" / "sandbox" / file).read_bytes() == (
        app.projects / "sandbox" / file
    ).read_bytes()
    page.click("#send")
    expect(page.locator("#output")).to_contain_text(file)
    expect(page.locator("#output .turn").first).not_to_contain_text("Activity")
    expect(page.locator("#output")).to_contain_text("Activity")
    expect(page.locator("#status")).to_have_text("Finished")
    assert (app.catalog.models / alias).read_bytes() == hub.files[remote]
    assert hub.calls == [(remote, 0)]
    assert app.runtime.data["images"][0]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    assert "base64" not in page.inner_text("#output")


def test_browser(service, page, tmp_path):

    app, url = service
    expect(page.locator("#status")).to_have_text("Ready")
    expect(page.locator("html")).to_have_class("dark")
    expect(page.locator("input[value=harness]")).to_be_checked()
    expect(page.locator("#preset")).to_have_value("48")
    for field in ("access", "internet", "mtp"):
        expect(page.locator("#" + field)).to_be_checked()
    expect(page.locator("#context")).to_have_value("262144")
    expect(page.locator("#cache")).to_have_value("1024")
    page.fill("#prompt", "Keep this prompt")
    page.click("aside summary")
    page.fill("#budget", "5000")
    page.fill("#critical", "1000")
    page.click("#send")
    expect(page.locator("#error")).to_contain_text("Critical budget")
    expect(page.locator("#settingNotice")).to_have_count(0)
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
        prompt == "Describe a local project" and model["file"] == PRESETS["48"]["file"]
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
    page.uncheck("#internet")
    page.click("#send")
    expect(page.locator("#output")).to_contain_text("<script>")
    assert app.runtime.data["mode"] == "harness" and not app.runtime.data["internet"]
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
