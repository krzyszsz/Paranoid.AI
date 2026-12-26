"""Session ownership and recovery across the controller, CLI, and browser."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
import requests
from playwright.sync_api import expect
from test_web_ui import page  # noqa: F401 - shared Chromium fixture
from web_support import Fake

from paranoid_ai.catalog import PRESETS, model_files
from paranoid_ai.server import Controller
from paranoid_ai.sessions import session_name


def cli(service, *args, success=True):
    app, url = service
    result = subprocess.run(
        [sys.executable, "-m", "paranoid_ai", "--answer-only", *args],
        text=True, capture_output=True, timeout=12,
        env=dict(os.environ, PARANOID_KEY=app.key, PARANOID_CLI_PORT=url.split(":")[-1]),
    )
    assert (result.returncode == 0) == success, result
    return result.stdout.strip() if success else result.stderr


def install(app, preset):
    for name in model_files(PRESETS[preset]["file"]):
        (app.catalog.models / name).touch()


def change(app, kind, **data):
    app.action("session-" + kind, dict(scope=app.sessions.scope, **data))
    return app.sessions.current.id


@pytest.mark.parametrize("value", [" ", "a\nb", "x" * 81, None, {}, "\x00", "\u202e"])
def test_names_reject_empty_oversized_and_hidden_controls(value):
    with pytest.raises(ValueError):
        session_name(value)


def test_migration_identity_and_confirmed_deletion(tmp_path):
    folder = tmp_path / "history"
    folder.mkdir()
    (folder / "older.log").write_text("Old transcript")
    app = Controller(tmp_path, Fake())
    main = app.sessions.current.id
    assert app.info()["history"] == ["older"]
    second = change(app, "new", name=" Notes / R&D ")
    assert app.sessions.current.name == "Notes / R&D"
    assert not app.info()["history"]
    with pytest.raises(ValueError, match="already in use"):
        change(app, "new", name="notes / r&d")
    with pytest.raises(ValueError, match="different session"):
        change(app, "delete", id=second, confirm="Notes / R&D")
    change(app, "rename", id=main, name="Before")
    assert app.sessions.find("before").id == main
    with pytest.raises(ValueError, match="Confirm"):
        change(app, "delete", id=main, confirm="Main")
    assert (folder / "older.log").exists()
    change(app, "delete", id=main, confirm="Before")
    assert not (folder / "older.log").exists()
    (folder / "unowned.log").touch()
    restarted = Controller(tmp_path, Fake())
    assert restarted.sessions.current.id == second
    assert not restarted.sessions.find("Before") and not restarted.info()["history"]


def test_stale_scope_cannot_write_even_after_round_trip(service):
    app, _ = service
    original = app.sessions.current.id
    old = app.sessions.scope
    tid = app.action("import", {"version": 1, "text": "private"})["id"]
    change(app, "new", name="Second")
    with pytest.raises(ValueError, match="not part"):
        app.workspace.publish(json.dumps({"history": tid}))
    change(app, "open", id=original)
    assert old != app.sessions.scope
    with pytest.raises(ValueError, match="changed"):
        app.workspace.publish(json.dumps({"scope": old, "project": "stale"}), socket=True)
    with pytest.raises(ValueError, match="changed"):
        app.action("run", {"scope": old})
    with pytest.raises(ValueError, match="changed"):
        app.upload({"scope": [old]}, None, 0)
    assert app.workspace.state["project"] == "sandbox"
    assert app.workspace.state["history"] == tid


def test_cli_uses_active_editor_and_continues_only_the_target_session(service, tmp_path):
    app, _ = service
    install(app, "Gemma12")
    app.runtime.run = Mock(side_effect=lambda data, *_: "reply to " + data["prompt"])
    config = tmp_path / "cli.json"
    config.write_text(json.dumps(dict(temperature=0.37, retries=None, project="code", mode="direct")))
    assert cli(service, "--session", "A", "--settings", str(config), "first") == "reply to first"
    saved = app.sessions.current
    assert saved.state["preset"] == "Gemma12"
    assert cli(service, "--session", "Beta", "other") == "reply to other"
    assert "history" not in app.runtime.run.call_args.args[0]
    assert cli(service, "--session", "a", "second") == "reply to second"
    sent = app.runtime.run.call_args.args[0]
    assert sent["file"] == PRESETS["Gemma12"]["file"]
    assert sent["temperature"] == 0.37 and sent["retries"] is None
    assert sent["project"] == "code" and sent["mode"] == "direct"
    assert sent["history"] == [
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "reply to first"},
    ]
    cli(service, "third")
    assert app.runtime.run.call_args.args[0]["history"][-1]["content"] == "reply to second"
    assert app.sessions.current.id == saved.id and len(app.info()["history"]) == 3
    cli(service, "--project", "elsewhere", "new")
    assert "history" not in app.runtime.run.call_args.args[0]
    assert "preset" in cli(service, "--session", "Oops", "--preset", "no", "invalid", success=False)
    assert not app.sessions.find("Oops") and app.sessions.current.id == saved.id


def test_remote_continuation_never_copies_to_another_endpoint_or_saves_credentials(service):
    app, _ = service
    app.runtime.run = Mock(return_value="ok")
    for endpoint, expected in [("one", False), ("one", True), ("two", False)]:
        api = dict(base_url="http://" + endpoint + "/v1", model="model", api_key="private-key")
        app.action("cli-run", dict(prompt="check", settings={"external_api": api}))
        wait_idle(app)
        assert bool(app.runtime.run.call_args.args[0].get("history")) == expected
    assert "private-key" not in " ".join(app.sessions.db.iterdump())
    assert "http://two" not in " ".join(app.sessions.db.iterdump())


def wait_idle(app):
    end = time.monotonic() + 5
    while app.active and time.monotonic() < end:
        time.sleep(0.01)
    assert not app.active


def test_parallel_named_submissions_have_one_winner_and_no_ghost_sessions(service):
    app, url = service
    install(app, "Gemma12")
    release = threading.Event()
    app.runtime.run = Mock(side_effect=lambda *_: release.wait(10))

    def submit(index):
        return requests.post(url + "/cli-run", headers={"X-Session": app.key}, timeout=5,
                             json={"session": f"job{index}", "prompt": f"task{index}"})
    try:
        with ThreadPoolExecutor(6) as pool:
            replies = list(pool.map(submit, range(6)))
        (winner,) = [n for n, reply in enumerate(replies) if reply.ok]
        assert all(r.ok or "already running" in r.json()["error"] for r in replies)
        assert app.sessions.current.name == f"job{winner}"
        assert len(app.sessions.listing()) == 2
        assert app.info()["history"] == [replies[winner].json()["id"]]
        with pytest.raises(ValueError, match="already running"):
            change(app, "new", name="Blocked")
        assert "already running" in cli(service, "--session", "Wrong", "busy", success=False)
        assert app.runtime.run.call_args.args[0]["prompt"] == f"task{winner}"
    finally:
        release.set()
        wait_idle(app)


def test_transaction_failure_does_not_publish_a_switch_or_reserve_worker(service):
    app, _ = service
    before = app.sessions.current
    app.sessions.db.execute("PRAGMA query_only=ON")
    try:
        with pytest.raises(sqlite3.Error):
            change(app, "new", name="Error")
        with pytest.raises(sqlite3.Error):
            app.action("cli-run", {"session": "Not started", "prompt": "Check"})
        assert app.sessions.current == before
        assert app.workspace.state == before.state
        assert not app.active and not app.pending_task.exists()
        assert not app.info()["history"] and len(app.sessions.listing()) == 1
    finally:
        app.sessions.db.execute("PRAGMA query_only=OFF")
    change(app, "new", name="Success")
    assert app.sessions.current.name == "Success"


def create_session(tab, title):
    tab.click("#browseSessions")
    tab.click("#newSession")
    tab.fill("#sessionName", title)
    tab.get_by_role("button", name="Create session").click()
    expect(tab.locator("#sessions")).to_have_count(0)
    expect(tab.locator("#browseSessions span")).to_have_text(title)


def open_session(tab, title):
    tab.click("#browseSessions")
    tab.locator(".openSession", has_text=title).click()
    expect(tab.locator("#sessions")).to_have_count(0)
    expect(tab.locator("#browseSessions span")).to_have_text(title)


def test_ready_waits_for_the_first_session_snapshot(service, page):
    app, url = service
    app.workspace.update({"prompt": "Stored before reconnect"})
    expect(page.locator("#prompt")).to_have_value("Stored before reconnect")
    other = page.context.new_page()
    other.add_init_script("""window.WebSocket = class extends WebSocket {
      constructor(...args) {
        super(...args);
        this.addEventListener("message", event => {
          event.stopImmediatePropagation();
          window.releaseSession = () =>
            this.dispatchEvent(new MessageEvent("message", {data: event.data}));
        }, {capture: true, once: true});
      }
    }""")
    other.goto(url + "/#" + app.key)
    other.wait_for_function("() => !!window.releaseSession")
    expect(other.locator("#status")).to_have_text("Connecting")
    expect(other.locator("#connecting")).to_be_visible()
    expect(other.locator("#settings")).to_be_disabled()
    other.evaluate("releaseSession()")
    expect(other.locator("#status")).to_have_text("Ready")
    expect(other.locator("#prompt")).to_have_value("Stored before reconnect")
    other.close()


def test_two_tabs_cli_switch_restore_and_restart(service, page, http_server):
    app, url = service
    install(app, "Gemma12")
    app.runtime.run = Mock(return_value="done")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    page.fill("#project", "my-work")
    page.click("aside > details > summary")
    page.fill("#temperature", "0.29")
    page.click("label:has([value=direct])")
    page.fill("#prompt", "first browser task")
    page.click("#send")
    expect(other.locator("#output")).to_contain_text("first browser task")
    expect(other.locator("#status")).to_have_text("Finished")
    page.fill("#prompt", "draft left in Main")
    expect(other.locator("#prompt")).to_have_value("draft left in Main")
    assert cli(service, "--session", "CLI task", "second task") == "done"
    for tab in (page, other):
        expect(tab.locator("#browseSessions span")).to_have_text("CLI task")
        expect(tab.locator("#prompt")).to_have_value("")
        expect(tab.locator("#project")).to_have_value("sandbox")
        expect(tab.locator("#preset")).to_have_value("Gemma12")
        expect(tab.locator("#output")).to_contain_text("second task")
        expect(tab.locator("#output")).not_to_contain_text("first browser task")
        expect(tab.locator("#history option")).to_have_count(2)
    other.fill("#prompt", "other draft")
    open_session(other, "Main")
    for tab in (page, other):
        expect(tab.locator("#prompt")).to_have_value("draft left in Main")
        expect(tab.locator("#output")).to_contain_text("first browser task")
        expect(tab.locator("#project")).to_have_value("my-work")
        expect(tab.locator("#preset")).to_have_value("48")
        expect(tab.locator("#temperature")).to_have_value("0.29")
        expect(tab.locator("[value=direct]")).to_be_checked()
    cli(service, "continue from browser")
    assert app.runtime.run.call_args.args[0]["history"][0]["content"] == "first browser task"
    expect(other.locator("#output")).to_contain_text("continue from browser")
    expect(other.locator("#prompt")).to_have_value("draft left in Main")
    other.close()
    page.goto("about:blank")
    restarted = http_server.app = Controller(app.root, Fake())
    page.goto(url + "/#" + restarted.key)
    expect(page.locator("#output")).to_contain_text("continue from browser")
    expect(page.locator("#temperature")).to_have_value("0.29")
    open_session(page, "CLI task")
    expect(page.locator("#prompt")).to_have_value("other draft")
    expect(page.locator("#output")).to_contain_text("second task")


def test_session_explorer_names_busy_confirmation_and_layout(page, service):
    app, _ = service
    create_session(page, "Working copy")
    page.click("#browseSessions")
    page.locator("[aria-current=true] + button").click()
    page.fill("#sessionName", " main ")
    page.click("#sessions button[type=submit]")
    expect(page.locator("#sessions [role=alert]")).to_contain_text("already in use")
    long_name = "X" * 80
    page.fill("#sessionName", long_name)
    page.click("#sessions button[type=submit]")
    expect(page.locator("#browseSessions span")).to_have_text(long_name)
    expect(page.locator(".openSession")).to_have_count(2)
    for width, height in [(320, 480), (361, 650), (640, 320), (741, 460), (1280, 800)]:
        page.set_viewport_size({"width": width, "height": height})
        assert page.evaluate("""() => ['html','nav','#sessions'].every(selector => {
          const el = document.querySelector(selector);
          return el.scrollWidth <= el.clientWidth + 1;
        })"""), (width, height)
    page.fill("#sessions input[type=search]", "Main")
    expect(page.locator(".openSession")).to_have_count(1)
    page.click(".openSession")
    expect(page.locator("#browseSessions span")).to_have_text("Main")
    page.click("#browseSessions")
    page.click('[title="Delete session"]')
    page.get_by_role("button", name="Cancel").click()
    assert app.sessions.find(long_name)
    page.click('[title="Delete session"]')
    page.click("#sessions button[type=submit]")
    expect(page.locator(".openSession")).to_have_count(1)
    assert not app.sessions.find(long_name)
    page.keyboard.press("Escape")
    page.fill("#prompt", "pause")
    page.click("#send")
    expect(page.locator("#stop")).to_be_visible()
    page.click("#browseSessions")
    expect(page.locator("#newSession")).to_be_disabled()
    expect(page.locator("#sessions")).to_contain_text("stop the current operation")
    page.keyboard.press("Escape")
    page.click("#stop")
    expect(page.locator("#status")).to_have_text("Stopped")


def test_restore_missing_model_preserves_chat_across_tabs(page, service, monkeypatch):
    from test_downloads import Hub

    app, url = service
    app.runtime.run = Mock(return_value="answer")
    page.fill("#prompt", "preserve me")
    page.click("#send")
    expect(page.locator("#status")).to_have_text("Finished")
    original = page.input_value("#history")
    page.click("aside > details > summary")
    page.fill("#temperature", "0.57")
    page.fill("#prompt", "unsent")
    create_session(page, "Backup")
    for file in app.catalog.models.glob("*.gguf"):
        file.unlink()
    open_session(page, "Main")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    for tab in (page, other):
        expect(tab.locator("#restoreModel")).to_be_visible()
        expect(tab.locator("#output")).to_contain_text("preserve me")
        for field in ("send", "new", "prompt", "project", "file", "history", "temperature", "import"):
            expect(tab.locator("#" + field)).to_be_disabled()
    open_session(other, "Backup")
    expect(page.locator("#prompt")).to_be_enabled()
    open_session(page, "Main")
    hub = Hub("48")
    monkeypatch.setattr(requests, "get", hub)
    other.click("#restoreModel button")
    expect(other.locator("#remote")).to_have_value(PRESETS["48"]["file"])
    other.click("#download")
    for tab in (page, other):
        expect(tab.locator("#status")).to_have_text("Finished")
        expect(tab.locator("#restoreModel")).to_have_count(0)
        expect(tab.locator("#send")).to_be_enabled()
        expect(tab.locator("#history")).to_have_value(original)
        expect(tab.locator("#prompt")).to_have_value("unsent")
        expect(tab.locator("#temperature")).to_have_value("0.57")
    assert hub.calls and app.runtime.run.call_count == 1
    other.close()


def test_mobile_drawer_does_not_trap_a_session_when_weights_disappear(page, service):
    app, _ = service
    page.set_viewport_size({"width": 320, "height": 480})
    page.click("#settings")
    expect(page.locator("aside")).to_be_visible()
    for filename in model_files(PRESETS["48"]["file"]):
        (app.catalog.models / filename).unlink()
    expect(page.locator("#restoreModel button")).to_be_in_viewport()
    expect(page.locator("#browseSessions")).to_be_in_viewport()
    expect(page.locator("aside")).to_be_hidden()
    expect(page.locator("#settings")).to_be_disabled()
    create_session(page, "Recovery")
    expect(page.locator("#settings")).to_be_enabled()


def test_unacknowledged_draft_survives_cli_switch_without_leaking(page, service):
    app, _ = service
    install(app, "Gemma12")
    app.runtime.run = Mock(return_value="ok")
    page.evaluate("""() => {
      const send = WebSocket.prototype.send;
      WebSocket.prototype.send = function(message) {
        if (!("draftId" in JSON.parse(message))) return send.call(this, message);
        WebSocket.prototype.send = send;
        window.releaseDraft = () => send.call(this, message);
      };
    }""")
    page.fill("#prompt", "held in flight")
    cli(service, "--session", "Next", "switch now")
    expect(page.locator("#browseSessions span")).to_have_text("Next")
    expect(page.locator("#prompt")).to_have_value("")
    page.evaluate("releaseDraft()")
    expect(page.locator("#error")).to_contain_text("session changed")
    assert app.sessions.current.state["prompt"] == ""
    open_session(page, "Main")
    expect(page.locator("#prompt")).to_have_value("held in flight")
    page.get_by_role("button", name="Keep mine").click()
    expect(page.locator("#draftConflict")).to_have_count(0)
    page.reload()
    expect(page.locator("#prompt")).to_have_value("held in flight")
    open_session(page, "Next")
    expect(page.locator("#prompt")).to_have_value("")


def test_stale_deletion_confirmation_and_list_changes_across_tabs(service, page):
    app, url = service
    create_session(page, "Spare")
    other = page.context.new_page()
    other.goto(url + "/#" + app.key)
    for tab in (page, other):
        tab.click("#browseSessions")
    page.click('[title="Delete session"]')
    other.locator(".sessionItem", has_text="Main").get_by_title("Rename session").click()
    other.fill("#sessionName", "Renamed elsewhere")
    other.click("#sessions button[type=submit]")
    expect(other.locator("#sessions")).to_contain_text("Renamed elsewhere")
    page.click("#sessions button[type=submit]")
    expect(page.locator("#sessions [role=alert]")).to_contain_text("Confirm")
    assert app.sessions.find("Renamed elsewhere")
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("#sessions")).to_contain_text("Renamed elsewhere")
    other.close()


def test_storage_error_shows_unsaved_edit_and_allows_recovery(page, service):
    app, _ = service
    app.sessions.db.execute("PRAGMA query_only=ON")
    try:
        page.fill("#prompt", "not saved yet")
        expect(page.locator("#error")).to_contain_text("Edit not saved")
        expect(page.locator("#prompt")).to_have_value("not saved yet")
        expect(page.locator("#send")).to_be_disabled()
        assert app.sessions.current.state["prompt"] == ""
    finally:
        app.sessions.db.execute("PRAGMA query_only=OFF")
    page.get_by_role("button", name="Keep mine").click()
    expect(page.locator("#error")).to_be_empty()
    page.reload()
    expect(page.locator("#prompt")).to_have_value("not saved yet")


def test_deletion_failure_never_removes_a_live_transcript(service):
    app, _ = service
    ident = app.action("import", {"version": 1, "text": "retain"})["id"]
    main = app.sessions.current
    change(app, "new", name="Another")
    app.sessions.db.execute("PRAGMA query_only=ON")
    try:
        with pytest.raises(sqlite3.Error):
            change(app, "delete", id=main.id, confirm=main.name)
    finally:
        app.sessions.db.execute("PRAGMA query_only=OFF")
    assert app.sessions.get(main.id) == main
    assert (app.history / (ident + ".log")).read_text() == "retain"


def test_reopening_never_restores_external_or_isolated_permissions(service):
    app, _ = service
    app.default = "Heretic"
    state = app.initial_state()
    state["permissions"] = dict(access=True, internet=True, external=True)
    app.workspace.update(state)
    ident = app.sessions.current.id
    restarted = Controller(app.root, Fake())
    assert not any(restarted.workspace.state["permissions"].values())
    change(app, "new", name="Other")
    change(app, "open", id=ident)
    assert not any(app.workspace.state["permissions"].values())


def test_worker_start_failure_rolls_back_cli_switch(service, monkeypatch):
    app, _ = service
    before = app.sessions.current
    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError("no threads")))
        with pytest.raises(RuntimeError, match="no threads"):
            app.action("cli-run", {"session": "Not started", "prompt": "test"})
    assert app.sessions.current == before
    assert not app.active and not app.pending_task.exists() and not app.transfer
    assert not app.sessions.find("Not started")
    assert not list(app.history.iterdir())


def test_cli_memory_tier_override_round_trips_with_matching_preset(service):
    app, _ = service
    install(app, "12")
    app.action("cli-run", {"prompt": "test", "settings": {"preset": "12", "vram": 16}})
    wait_idle(app)
    state = app.sessions.current.state
    assert state["preset"] == "16"
    assert state["options"]["vram"] == app.runtime.data["vram"] == 16
    app.workspace.publish(json.dumps({key: state[key] for key in ("preset", "options", "permissions")}))
