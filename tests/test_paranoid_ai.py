import errno
import json
import sys
import threading
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError
from urllib.request import Request

import pytest
import requests
from web_support import Fake

from paranoid_ai import __main__ as cli
from paranoid_ai import hub_token
from paranoid_ai.catalog import DRAFT_FILES, PRESETS, model_files, name, shards
from paranoid_ai.presets import GEMMA
from paranoid_ai.runtime import configure
from paranoid_ai.server import Controller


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
    [("auto", None), ("none", None), *((key, key) for key in PRESETS)],
)
def test_first_launch_and_restart(tmp_path, install, selected):
    app = Controller(tmp_path, Fake())
    app.start = Mock()
    app.setup(install)
    assert not app.info()["token_saved"] and not app.info()["history"]
    if selected:
        preset = PRESETS[selected]
        assert app.info()["default"] == selected
        app.start.assert_called_once_with(
            "download",
            {"repo": preset["repo"], "file": preset.get("folder", "") + preset["file"]},
        )
        for part in model_files(preset["file"]):
            (app.catalog.models / part).touch()
        app.start.reset_mock()
        app.setup(install)
        app.setup("auto")
        assert app.info()["default"] == selected
    app.start.assert_not_called()


@pytest.mark.parametrize(
    "args, access",
    [
        ([], False),
        (["--project", "example"], True),
        (["--project", "example", "--scratch"], False),
    ],
)
def test_uncensored_cli_needs_explicit_project_and_stays_offline(
    args, access, monkeypatch, tmp_path
):
    app = Controller(tmp_path, Fake())
    app.default = "Heretic"
    app.start = Mock(return_value={"id": "task"})
    def api(route, data=None):
        if route == "info":
            return {"active": "", "status": "Finished"}
        if route.startswith("events?"):
            return {"text": "", "size": 0, "more": False}
        return app.action(route, data)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "--harness", *args, "Inspect"])
    monkeypatch.setattr(cli, "call", api)
    assert cli.main() == 0
    route, data = app.start.call_args.args
    assert route == "run"
    assert not data["internet"]
    assert data["access"] is access


@pytest.mark.parametrize(
    "contents",
    ["hf_first\nhf_second", "HF_TOKEN=hf_test", '"hf_token"', "hf_"],
)
def test_malformed_saved_token_is_rejected_before_network_or_job_creation(
    tmp_path, contents, verified_hub, monkeypatch
):
    app = Controller(tmp_path, Fake())
    if contents is not None:
        app.catalog.token.path.write_text(contents)
    fetch = Mock()
    monkeypatch.setattr(requests, "get", fetch)
    with pytest.raises(
        hub_token.HubAccessError, match=r"/data/\.huggingface.*one line.*hf_"
    ):
        app.action("download", PRESETS["48"])
    with pytest.raises(hub_token.HubAccessError):
        app.catalog.download(PRESETS["48"], print, threading.Event())
    assert not app.info()["token_saved"] and not app.info()["history"]
    verified_hub.assert_not_called()
    fetch.assert_not_called()


@pytest.mark.parametrize("status", [401, 403])
def test_cli_anonymous_rejection_includes_instructions(
    service, monkeypatch, status, capsys, verified_hub
):
    app, url = service
    fetch = Mock(return_value=Mock(ok=False, status_code=status))
    monkeypatch.setattr(requests, "get", fetch)
    monkeypatch.setenv("PARANOID_KEY", app.key)
    monkeypatch.setattr(sys, "argv", ["paranoid_ai", "--download", "--preset", "12"])
    monkeypatch.setattr(
        cli,
        "Request",
        lambda endpoint, **kwargs: Request(
            endpoint.replace("http://localhost:8090", url), **kwargs
        ),
    )
    assert cli.main() == 1
    assert "Authorization" not in fetch.call_args.kwargs["headers"]
    verified_hub.assert_not_called()
    out = capsys.readouterr().out
    assert "/data/.huggingface" in out and "hf_" in out and str(status) in out
    assert not app.active and app.info()["download_issue"]["access"]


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
    assert app.catalog.token.read() == "hf_existing"
    for secret in ("hf_bad", "hf_existing"):
        assert secret not in json.dumps(app.info())
        assert secret not in (app.history / "rejected.log").read_text()
        assert secret not in app.pending_download.read_text()
    fetch.assert_not_called()


def test_unfinished_download_restore_and_removal(tmp_path):
    app = Controller(tmp_path, Fake())
    partial = app.catalog.models / "test.partial"

    def interrupted(data, log, cancel, *, transfer):
        partial.write_bytes(b"GGUF")
        cancel.set()

    app.catalog.download = interrupted
    app.execute(
        "download",
        dict(repo="one/two", file="Q4/test.gguf", token="hf_neverPersist"),
        "interrupted",
    )
    assert app.status == "Stopped"
    restarted = Controller(tmp_path, Fake())
    assert restarted.download_issue["file"] == "Q4/test.gguf"
    assert "hf_neverPersist" not in app.pending_download.read_text()
    restarted.action("remove", {"file": "test.gguf"})
    assert not partial.exists() and not restarted.download_issue
    assert not Controller(tmp_path, Fake()).download_issue
    app.pending_download.write_text("{")
    assert not Controller(tmp_path, Fake()).download_issue


def test_revoked_saved_token_requires_replacement_not_restart(tmp_path, verified_hub):
    app = Controller(tmp_path, Fake())
    app.catalog.token.path.write_text("hf_revoked")
    app.start = Mock()
    app.setup("auto")
    verified_hub.side_effect = HTTPError(
        "https://huggingface.co/api/whoami-v2", 401, "invalid", {}, None
    )
    app.sessions.save(app.sessions.current, task="rejected")
    app.execute("download", PRESETS["8"], "rejected")
    assert app.info()["download_issue"]["access"] and not app.info()["token_saved"]
    assert (
        verified_hub.call_args.args[0].get_header("Authorization")
        == "Bearer hf_revoked"
    )
    app.catalog.token.path.write_text("hf_new\n")
    assert app.info()["token_saved"]


def test_cli_download_uses_preset_without_sending_a_prompt_or_secret(monkeypatch):
    state = dict(presets=PRESETS, custom={}, default="48", models=[], session={"scope": "active"})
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
        {"repo": original["repo"], "file": original["folder"] + original["file"],
         "scope": "active", "keep_conversation": True},
    )


def test_helper_uses_saved_token_without_exposing_it_in_process_list(
    tmp_path, monkeypatch, verified_hub
):
    monkeypatch.setenv("PARANOID_DATA", str(tmp_path))
    curl = Mock()
    monkeypatch.setattr(hub_token.subprocess, "run", curl)
    url = "https://huggingface.co/owner/repo/resolve/main/file.gguf"
    hub_token.download(url, "file.partial")
    assert curl.call_args.kwargs["input"] is None
    verified_hub.assert_not_called()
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
@pytest.mark.parametrize("vision", [False, True])
def test_config(preset, vision, tmp_path):
    from feedback_agent.config import load_config
    from feedback_agent.model_turns import ModelTurns
    from paranoid_ai.catalog import image_context

    if vision:
        preset = dict(preset, context=image_context(preset["file"], preset["context"]))
    job = configure(
        dict(
            **{"top_k": 20, **preset},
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
    assert config.implementation_model.reasoning_budget_tokens == preset["budget"] == 8192
    assert config.implementation_model.critical_reasoning_budget_tokens == 16384
    assert config.implementation_model.max_tokens > 16384
    assert config.implementation_model.top_k == preset.get("top_k", 20)
    model = config.implementation_model
    target = 32768 if model.context_window <= 131072 else 49152
    final_limit = ModelTurns(Mock(config=config)).feedback_response_tokens(
        model, phase="FINAL_PROJECT_REVIEW_PHASE", critical_reasoning=True
    )
    assert final_limit == min(model.max_tokens, target + 2048 + 16384)
    if not vision:
        assert final_limit - 2048 - 16384 >= target
        assert model.max_tokens - 8192 >= target


def test_gemma_bundle_does_not_publish_head_as_a_model(service, monkeypatch):
    from hashlib import sha256

    app, _ = service
    weights = {GEMMA: b"GGUF" + bytes(32), DRAFT_FILES[GEMMA]: b"GGUF" + bytes(36)}
    metadata = Mock(ok=True)
    metadata.json.return_value = {
        "sha": "hash",
        "siblings": [
            {
                "rfilename": key,
                "lfs": {"size": len(payload), "sha256": sha256(payload).hexdigest()},
            }
            for key, payload in weights.items()
        ],
    }

    def response(url, **kwargs):
        if "/api/models/" in url:
            return metadata
        file = url.split("resolve/hash/")[1]
        if file == DRAFT_FILES[GEMMA]:
            assert (
                GEMMA not in app.info()["models"] and GEMMA in app.info()["unfinished"]
            )
        reply = MagicMock(ok=True, status_code=200)
        reply.__enter__.return_value = reply
        reply.iter_content.return_value = [weights[file]]
        return reply

    monkeypatch.setattr(requests, "get", response)
    app.catalog.download(PRESETS["Gemma"], print, app.cancel)
    assert GEMMA in app.info()["models"]
    assert model_files(GEMMA)[1] not in app.info()["models"]
    app.action("remove", {"file": GEMMA})
    assert not any((app.catalog.models / file).exists() for file in model_files(GEMMA))
    assert not app.info()["unfinished"]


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
        analysis_attempts=3,
        requirements_attempts=4,
        plan_attempts=5,
        request_attempts=6,
        repeat_limit=3,
        compaction_retries=0,
    )
    config = configure(data, "http://model/v1")["config"]
    assert config["implementation_model"]["critical_reasoning_budget_tokens"] == 12000
    assert config["phases"]["implementation"]["max_iterations"] == 3
    assert config["loop"]["max_approach_reattempts"] == 1
    assert config["phases"]["analysis"]["max_iterations"] == 3
    assert config["phases"]["requirements_refinement"]["max_iterations"] == 4
    assert config["phases"]["plan_validation"]["max_iterations"] == 5
    assert config["implementation_model"]["retry_attempts"] == 6
    assert config["resolution_policy"]["max_same_error_repeats"] == 3
    assert config["context_compaction"]["model_repair_attempts"] == 0
    for invalid in (
        {"retries": 0},
        {"plan_attempts": False},
        {"analysis_attempts": 2.5},
        {"request_attempts": 0},
        {"compaction_retries": -1},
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
    response.headers = {}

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
    assert not catalog.token.saved()
    response.iter_content.return_value = [payload]
    catalog.download(*args)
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
