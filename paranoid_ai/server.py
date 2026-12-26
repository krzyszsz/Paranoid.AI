import codecs
import errno
import fcntl
import json
import os
import secrets
import signal
import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from feedback_agent.skills import SKILLS

from .catalog import HEAD_OWNERS, PRESETS, Catalog, check, image_context, model_files, name, preset_for
from .handoff import prepare
from .hub_token import HubAccessError
from .presets import DEFAULT_PRESET
from .runtime import (
    MODEL_FIELDS, TOOL_MODES, TUNING_FIELDS, CleanupError, PartialResult, Runtime,
    editor_settings, model_settings,
)
from .stats import RunStats
from .transfers import Transfer
from .sync import Workspace
from .sessions import Session, Sessions
from .conversations import Conversations
from . import attachments


def storage_error(exc):
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return "Storage full. Free space in the data directory and retry."
    if isinstance(exc, PermissionError):
        return "Access denied. Check data directory permissions."
    return str(exc)[:1000]


class Controller:
    def __init__(self, root, runtime):
        self.root, self.runtime = root, runtime
        self.catalog = Catalog(root, runtime.host)
        self.history = root / "history"
        self.projects = root / "projects"
        for folder in (self.history, self.projects):
            if folder.is_symlink():
                raise ValueError("Data directories cannot be symlinks")
            folder.mkdir(exist_ok=True)
        # A Compose bind may be created by root, while interactive projects
        # should remain writable by the owner of the checkout.
        if os.geteuid() == 0 and self.projects.stat().st_uid == 0:
            owner = root.stat()
            os.chown(self.projects, owner.st_uid or 1000, owner.st_gid or 1000)
        self.presets = root / "presets.json"
        self.conversations = Conversations(self.history)
        self.lock = threading.RLock()
        self.sessions = Sessions(root, self.history)
        self.workspace = Workspace(self.sessions, self.lock, self.catalog)
        self.interrupting = None
        self.finishing = False
        self.pause_generation = 0
        self.cleanup_error = ""
        self.reason = ""
        self.latest = ""
        self.key = secrets.token_urlsafe(32)
        self.cancel = threading.Event()
        self.transfer = None
        self.active = ""
        self.status = "Ready"
        self.error = ""
        self.default = os.getenv("PARANOID_PRESET") or DEFAULT_PRESET
        self.initial_file = None
        self.pending_download = root / ".download.json"
        self.pending_task = root / ".active-task"
        self.uploading = False
        self.download_issue = self.interrupted_download()
        self.stats = None

    def initial_state(self, *, named=False):
        preset = (os.getenv("PARANOID_PRESET") or "Gemma12") if named else self.default
        options = editor_settings(PRESETS[preset])
        if not named and self.initial_file:
            preset = ""
            options = editor_settings(dict(
                file=self.initial_file, context=options["context"],
                temperature=options["temperature"], batch=options["batch"],
                cache=options["cache"], budget=0, mtp=False,
            ))
        isolated = preset_for(options["file"]).get("isolated", False)
        return dict(
            project="sandbox", options=options, preset=preset, mode="harness",
            permissions=dict(access=not isolated, internet=not isolated, external=False),
            prompt="", attachments=[], history="", parent="",
        )

    def session_action(self, kind, data):
        with self.lock:
            self.require_idle()
            self.workspace.check_scope(data.get("scope"))
            sessions = self.sessions
            if kind == "session-rename":
                sessions.rename(data["id"], data["name"])
                self.workspace.update({})
            elif kind == "session-delete":
                complete = sessions.delete(data["id"], data.get("confirm"))
                self.workspace.update({})
                if not complete:
                    return dict(scope=sessions.scope, warning=(
                        "Session deleted. Some transcript files could not be removed. "
                        "Check data/history permissions and restart to retry cleanup."
                    ))
            else:
                if kind == "session-new":
                    if sessions.find(data["name"]):
                        raise ValueError("That session name is already in use.")
                    target = Session.new(data["name"], self.initial_state(named=True))
                else:
                    target = sessions.get(data["id"])
                    if target.id == sessions.current.id:
                        return dict(scope=sessions.scope)
                self.workspace.activate(self.ready_session(target))
                self.status, self.latest, self.error = "Ready", "", ""
            return dict(scope=sessions.scope)

    def ready_session(self, session):
        state = session.state
        if "options" not in state:
            state = {**self.initial_state(), **state}
        file = state["options"]["file"]
        installed = file if file in self.catalog.installed() else session.installed
        return replace(session, state=state, installed=installed if installed == file else "")

    def recover(self):
        if not self.pending_task.is_file():
            return
        try:
            ident = name(self.pending_task.read_text().strip())
            self.runtime.recover(ident)
            self.status, self.error = "Ready", ""
            if not self.conversations.path(ident).exists():
                self.error = "Task interrupted by controller restart. Review partial changes before retrying."
                self.status, self.latest = "Stopped", ident
                with (self.history / (ident + ".log")).open("a") as stream:
                    print("\n===== Stopped =====\n" + self.error, file=stream)
                self.workspace.activate(
                    replace(self.sessions.current, state=dict(self.workspace.state, history=ident, parent="")),
                    task=None if self.sessions.owns(ident) else ident,
                )
            self.pending_task.unlink()
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            self.status = "Error"
            self.error = f"Check Docker and data/.active-task before restarting: {exc}"

    def interrupted_download(self):
        try:
            if self.pending_download.is_symlink():
                return None
            pending = json.loads(self.pending_download.read_text())
            ident = name(pending["id"])
            repo, file = pending["repo"], pending["file"]
            if not isinstance(repo, str) or not isinstance(file, str):
                return None
            if not (self.history / (ident + ".log")).is_file():
                return None
            return dict(
                id=ident,
                repo=repo,
                file=file,
                vision=pending.get("vision") is True,
                access=False,
                message="Previous download did not finish. Retry to resume. Any interrupted task must be sent again.",
            )
        except (ValueError, TypeError, KeyError, OSError):
            return None

    def setup(self, install):
        installed = self.catalog.installed()
        self.initial_file = None
        if install in PRESETS:
            self.default = install
        elif (
            not os.getenv("PARANOID_PRESET")
            and PRESETS[self.default]["file"] not in installed
        ):
            self.default = next(
                (k for k, p in PRESETS.items() if p["file"] in installed), DEFAULT_PRESET
            )
            # Don't prompt for a different download when the only installed
            # model is a local GGUF with no built-in profile.
            if len(installed) == 1 and PRESETS[self.default]["file"] not in installed:
                self.initial_file = installed[0]
        if install not in PRESETS:
            return
        preset = PRESETS[self.default]
        if preset["file"] not in installed:
            self.start(
                "download",
                {
                    "repo": preset["repo"],
                    "file": preset.get("folder", "") + preset["file"],
                },
            )

    def saved(self):
        if not self.presets.exists():
            return {}
        try:
            saved = json.loads(self.presets.read_text())
            if not isinstance(saved, dict):
                raise ValueError
            profiles = {}
            for key, settings in saved.items():
                if key in PRESETS:
                    continue
                # A catalogue edit must not break other saved profiles, or
                # turn a removed allowlist into permission to use all notes.
                if isinstance(settings, dict) and isinstance(settings.get("skills"), list):
                    settings["skills"] = [s for s in settings["skills"] if s in SKILLS]
                profiles[name(key)] = model_settings(settings)
            return profiles
        except (KeyError, TypeError, ValueError, OSError):
            raise ValueError(
                "Cannot read data/presets.json. Repair or rename it to save presets. Built-in presets still work."
            ) from None

    def info(self):
        # Snapshot the job before scanning the library. If it finishes during
        # the scan, this poll still says Downloading, never Finished with the
        # previous file list. Keep disk and telemetry reads outside the lock.
        with self.lock:
            active, latest, status = self.active, self.latest, self.status
            error, issue, stats = self.error, self.download_issue, self.stats
            transfer = self.transfer.snapshot() if self.transfer else None
            container = self.runtime.local.container if stats else None
            phase = self.runtime.model_phase if stats else "idle"
            uploading = self.uploading
            can_pause = self.can_pause()
            recovery_required = not active and self.pending_task.exists()
            current = self.sessions.current
            scope = self.sessions.scope
            history = [self.history / (ident + ".log") for ident in self.sessions.tasks()]
            if issue and not self.sessions.owns(issue["id"]):
                issue = None
        warning = ""
        try:
            saved = self.saved()
        except ValueError as exc:
            saved, warning = {}, str(exc)

        def title(file):
            try:
                with file.open(errors="replace") as stream:
                    first = stream.readline(140).strip()
                    if first == "===== You =====":
                        first = stream.readline(100).strip()
                    if first.startswith("===== Earlier "):
                        return self.conversations.read(file.stem)["prompt"][:100]
                    return first or file.stem
            except (OSError, ValueError):
                return file.stem

        installed = self.catalog.installed()
        file = current.state.get("options", {}).get("file")
        missing = current.installed and current.installed not in installed
        return dict(
            session=dict(id=current.id, name=current.name, scope=scope, missing=file if missing else ""),
            models=installed,
            token_saved=self.catalog.token.saved(),
            token_present=self.catalog.token.path.exists()
            or self.catalog.token.path.is_symlink(),
            download_issue=issue,
            transfer=transfer,
            model_phase=phase,
            can_pause=can_pause,
            uploading=uploading,
            recovery_required=recovery_required,
            network_access=os.getenv("PARANOID_BIND") == "0.0.0.0",
            unfinished=self.catalog.unfinished(installed),
            presets=PRESETS,
            device=os.getenv("PARANOID_DEVICE", "amd"),
            custom=saved,
            warning=warning,
            error=error,
            history=[p.stem for p in history],
            titles={p.stem: title(p) for p in history[:100]},
            projects=sorted(p.name for p in self.projects.iterdir() if p.is_dir()),
            host=self.runtime.host,
            external=bool(self.runtime.external),
            default=self.default,
            initial_file=self.initial_file,
            active=active,
            latest=latest,
            status=status,
            stats=stats.snapshot(container=container) if stats else None,
        )

    def require_idle(self):
        """Check under the controller lock before claiming or changing model files."""
        if self.active or self.uploading:
            raise ValueError("A task is already running. Wait for the current task or upload to finish.")
        if self.pending_task.exists():
            raise ValueError("Restart the controller to recover the interrupted task first.")

    def start(self, kind, data, *, target=None, editor=None):
        with self.lock:
            self.require_idle()
            target = target or self.sessions.current
            state = dict(target.state)
            if editor:
                state.update(editor)
            elif kind == "run" and "options" not in state and data.get("file") and not data.get("external"):
                state = {**self.initial_state(), **state}
                state.update(preset="", options=model_settings(data), project=data["project"], mode=data["mode"])
            target = self.ready_session(replace(target, state=state))
            download = (
                data
                if kind == "download"
                else self.catalog.required_download(data, self.saved)
            )
            ident = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
            (self.history / (ident + ".log")).touch(exist_ok=False)
            self.active = ident
            self.reason = ""
            self.interrupting = None
            self.cleanup_error = ""
            if download:
                self.download_issue = None
                self.transfer = Transfer(
                    Path(download["file"]).name, queued=kind == "run"
                )
            self.error = ""
            self.status = "Downloading" if download else "Running"
            self.cancel.clear()
            # Reserve a worker before changing the active session. A thread
            # startup failure must not commit a switch or a phantom transcript.
            def run_if_committed():
                with self.lock:
                    if self.active != ident:
                        return
                self.execute(kind, data, ident, download)

            try:
                if kind == "run":
                    data["_task_id"] = ident
                    if data.get("external"):
                        data["_endpoint"] = self.runtime.external
                    pending = self.pending_task.with_suffix(".tmp")
                    pending.unlink(missing_ok=True)
                    pending.write_text(ident)
                    pending.replace(self.pending_task)
                running = dict(history=ident)
                if kind == "run" and "file" in data and not data.get("external"):
                    running.update(project=data["project"], mode=data["mode"],
                                   options={k: data[k] for k in MODEL_FIELDS if k in data})
                if kind != "download" or not data.get("keep_conversation"):
                    target = replace(target, state=dict(target.state, history=ident, parent=""))
                threading.Thread(target=run_if_committed, daemon=True).start()
                self.workspace.activate(target, task=ident, running=running)
            except (RuntimeError, OSError, sqlite3.Error, ValueError):
                self.active, self.status = "", "Error"
                self.transfer = None
                self.workspace.update({}, running={})
                if kind == "run":
                    self.pending_task.unlink(missing_ok=True)
                (self.history / (ident + ".log")).unlink(missing_ok=True)
                raise
            self.latest = ident
            return dict(id=ident)

    def stop(self, ident=None, reason=""):
        with self.lock:
            if (
                not self.active
                or self.finishing
                or (ident is not None and ident != self.active)
                or self.cancel.is_set()
            ):
                return
            self.cancel.set()
            self.reason = reason
            running = self.status in ("Running", "Pausing", "Paused") and not self.transfer
            self.status = "Stopping"
            if running:
                # A Docker call can take seconds. Acknowledge immediately, but
                # retain the job lock until its interrupt has completely drained.
                self.interrupting = threading.Thread(target=self.interrupt, daemon=True)
                self.interrupting.start()
            self.workspace.update({})

    def interrupt(self):
        try:
            self.runtime.interrupt()
        except (OSError, RuntimeError) as exc:
            self.record_cleanup_error(exc)

    def record_cleanup_error(self, exc):
        # An attached Docker client can still be waiting on the worker.
        # Surface the error immediately, even before execute() can finish.
        self.cleanup_error = (
            "Docker cleanup failed. Containers may still be running. "
            f"Check Docker and restart the controller to retry: {str(exc)[:1000]}"
        )
        self.error = self.cleanup_error

    def install(self, ident, download, log):
        pending = self.pending_download.with_suffix(".tmp")
        pending.unlink(missing_ok=True)
        with pending.open("x") as stream:
            record = dict(id=ident, repo=download["repo"], file=download["file"])
            if download.get("vision"):
                record["vision"] = True
            json.dump(record, stream)
        pending.replace(self.pending_download)
        self.catalog.download(download, log, self.cancel, transfer=self.transfer)
        # A pause arriving on the last byte must not let a queued prompt slip
        # through. Transition under the same lock as pause, stop and start.
        while self.transfer.ready(self.cancel):
            with self.lock:
                if self.transfer.paused or self.cancel.is_set():
                    continue
                self.workspace.record_install(Path(download["file"]).name)
                self.pending_download.unlink(missing_ok=True)
                if self.transfer.snapshot()["queued"]:
                    self.status = "Running"
                self.transfer = None
                return True
        return False

    def can_pause(self):
        return (
            self.status in ("Running", "Pausing", "Paused")
            and not self.finishing
            and self.stats is not None
            and self.runtime.control_dir is not None
            and self.runtime.model_phase in ("loaded", "external")
        )

    def run_worker(self, data, log):
        self.stats = RunStats(data, os.getenv("PARANOID_DEVICE", "amd"))
        self.runtime.telemetry = self.stats.record
        if data.get("mode") not in TOOL_MODES:
            return self.runtime.run(data, log, self.cancel)

        def record(event):
            if event.get("kind") == "paused":
                with self.lock:
                    if self.status == "Pausing" and event.get("generation") == self.pause_generation:
                        self.status = "Paused"
                        self.workspace.update({})
            else:
                self.stats.record(event)

        with tempfile.TemporaryDirectory(dir=self.root, prefix=".control-") as directory:
            control = Path(directory)
            control.chmod(0o755)
            self.runtime.telemetry = record
            with self.lock:
                self.runtime.control_dir = control
            try:
                return self.runtime.run(data, log, self.cancel)
            finally:
                with self.lock:
                    self.runtime.control_dir = None

    def execute(self, kind, data, ident, download=None):
        if kind == "download" and download is None:
            download = data
            self.transfer = Transfer(data["file"])
        status, error = "Error", ""
        answer = ""
        timer = None
        access_hint = ""
        try:
            with (self.history / (ident + ".log")).open("a", buffering=1) as f:

                def log(message):
                    print(message, file=f)

                try:
                    if kind == "run":
                        for turn in data.get("history", []):
                            log("===== Earlier " + turn["role"] + " =====")
                            log(turn["content"])
                        log("===== You =====")
                        log(data["prompt"])
                        log("===== Activity =====")
                    if download:
                        if not self.install(ident, download, log):
                            return
                        download = None
                    if kind == "run":
                        if minutes := data.get("deadline_minutes"):
                            timer = threading.Timer(
                                minutes * 60,
                                self.stop,
                                args=(
                                    ident,
                                    "Task deadline reached. Check partial work before continuing.",
                                ),
                            )
                            timer.start()
                        if data.get("images") and not data.get("external"):
                            log(f"Using {data['context']} context tokens with the vision adapter.")
                        if not self.cancel.is_set():
                            answer = self.run_worker(data, log)
                    status = "Finished"
                except PartialResult as exc:
                    status, answer = "Partial", str(exc)
                    log("===== Assistant =====")
                    log(answer)
                except Exception as exc:
                    if isinstance(exc, HubAccessError):
                        access_hint = exc.hint
                        print(str(exc), flush=True)
                    if isinstance(exc, CleanupError):
                        self.record_cleanup_error(exc)
                    elif isinstance(exc, OSError) and exc.errno:
                        error = storage_error(exc)
                    elif download and not isinstance(exc, ValueError):
                        error = "Download interrupted. Check your connection and retry in Manage models to resume."
                    else:
                        error = (
                            str(exc)[:2000]
                            or "Operation failed. Check the selected settings."
                        )
        except OSError as exc:
            status, error = "Error", storage_error(exc)
        finally:
            if timer:
                timer.cancel()
            if self.stats:
                try:
                    (self.history / (ident + ".stats.json")).write_text(
                        json.dumps(self.stats.snapshot(finished=True))
                    )
                except OSError:
                    # Diagnostics must not change the outcome of a completed task.
                    pass
                self.runtime.telemetry = None
            with self.lock:
                self.finishing = True
            # Keep the task slot, but don't block /info or a busy response
            # while a Docker stop is draining.
            if self.interrupting:
                self.interrupting.join()
            with self.lock:
                if self.cleanup_error:
                    status, error = "Error", self.cleanup_error
                elif self.cancel.is_set():
                    status, error = "Stopped", self.reason
                try:
                    with (self.history / (ident + ".log")).open("a") as stream:
                        if error:
                            if status == "Error":
                                print("===== Problem =====", file=stream)
                            print(error, file=stream)
                        print("===== " + status + " =====", file=stream)
                except OSError as exc:
                    status, error = "Error", self.cleanup_error or storage_error(exc)
                if kind == "run":
                    try:
                        self.conversations.save(ident, data, status, error, answer)
                    except OSError as exc:
                        status, error = (
                            "Error",
                            self.cleanup_error or storage_error(exc),
                        )
                    if not self.cleanup_error:
                        try:
                            self.pending_task.unlink(missing_ok=True)
                        except OSError as exc:
                            status, error = "Error", storage_error(exc)
                self.stats = None
                self.transfer = None
                if download and status in ("Error", "Stopped"):
                    self.download_issue = dict(
                        id=ident,
                        repo=download["repo"],
                        file=download["file"],
                        vision=bool(download.get("vision")),
                        queued=kind == "run",
                        access=bool(access_hint) and status == "Error",
                        message=(access_hint or error)
                        if status == "Error"
                        else "Download stopped. Retry to resume.",
                    )
                self.status, self.error, self.active = status, error, ""
                self.finishing = False
                self.workspace.update({}, running={})

    def action(self, kind, data):
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object")
        if kind in ("session-new", "session-open", "session-rename", "session-delete"):
            return self.session_action(kind, data)
        if kind in ("run", "cli-run", "download", "import", "remove", "host-request", "preset"):
            with self.lock:
                if "scope" in data:
                    self.workspace.check_scope(data.pop("scope"))
                return self.dispatch(kind, data)
        return self.dispatch(kind, data)

    def cli_run(self, request):
        self.require_idle()
        target = self.sessions.current
        if "session" in request:
            title = request["session"]
            target = self.sessions.find(title) or Session.new(title, self.initial_state(named=True))
        settings = request.get("settings", {})
        allowed = TUNING_FIELDS | {"preset", "mode", "project", "access", "internet", "external", "external_api"}
        if not isinstance(settings, dict) or settings.keys() - allowed:
            raise ValueError("Unknown CLI settings")
        state = target.state
        fresh = "options" not in state
        if fresh:
            state = {**self.initial_state(), **state}
        preset = state["preset"]
        options = state["options"]
        if "preset" in settings:
            preset = settings["preset"]
            profiles = PRESETS if isinstance(preset, str) and preset in PRESETS else self.saved()
            if not isinstance(preset, str) or preset not in profiles:
                raise ValueError("Choose an existing preset.")
            options = editor_settings(profiles[preset])
        isolated = preset_for(options["file"]).get("isolated")
        permissions = state["permissions"]
        project = settings.get("project", state["project"])
        mode = settings.get("mode", "direct" if fresh else state["mode"])
        remote = settings.get("external", "external_api" in settings)
        access = settings.get("access", permissions["access"])
        internet = settings.get("internet", permissions["internet"])
        if isolated and not remote:
            internet = False
            access = "project" in settings and settings.get("access", True)
        data = dict(options, **settings)
        data.update(prompt=request["prompt"], mode=mode, project=project,
                    external=remote, access=access, internet=internet)
        self.runtime.validate(data)
        editor = dict(project=project, mode=mode)
        if not remote:
            if data.get("vram") != options.get("vram"):
                preset = next(
                    (key for key, p in PRESETS.items()
                     if p["file"] == data["file"] and p.get("vram") == data["vram"]),
                    "",
                )
            editor.update(preset=preset, options=editor_settings(data),
                          permissions=dict(access=access, internet=internet, external=False))
        elif not settings.get("external_api"):
            editor.update(permissions=dict(access=access, internet=internet, external=True))
        if remote:
            data["_endpoint"] = self.runtime.external
        parent = state.get("history")
        if parent and self.sessions.owns(parent, target) and self.conversations.path(parent).is_file():
            turns = self.conversations.prior_turns(parent, data, automatic=True)
            if turns:
                data["history"] = turns
        return self.start("run", data, target=replace(target, state=state), editor=editor)

    def dispatch(self, kind, data):
        if kind == "cli-run":
            return self.cli_run(data)
        if kind == "host-request":
            with self.lock:
                self.require_idle()
            settings = data["settings"]
            if (
                not isinstance(settings, dict)
                or settings.get("file") not in self.catalog.installed()
            ):
                raise ValueError(
                    "Install the selected local model before preparing a host task."
                )
            return {
                "id": prepare(
                    self.root,
                    data["prompt"],
                    settings,
                    unattended=data.get("unattended", False),
                )
            }
        if kind in ("run", "download"):
            if kind == "run":
                data.pop("history", None)
                data.pop("images", None)
                data.pop("projector", None)
                self.runtime.validate(data)
                if data.get("attachments"):
                    data["images"] = attachments.images(self.root, data)
                    if not data.get("external"):
                        limit = image_context(data["file"], data["context"])
                        if limit != data["context"]:
                            try:
                                self.runtime.validate(dict(data, context=limit))
                            except ValueError as exc:
                                raise ValueError(
                                    f"Images limit this model to {limit} context tokens. "
                                    f"Reduce the thinking budgets or remove the image. {exc}"
                                ) from exc
                            data = dict(data, context=limit)
                if parent := data.get("parent"):
                    if not self.sessions.owns(parent):
                        raise ValueError("That task is not part of this session.")
                    data["history"] = self.conversations.prior_turns(parent, data)
            else:
                if not isinstance(data.get("repo"), str) or not isinstance(
                    data.get("file"), str
                ):
                    raise ValueError("Enter a repository and GGUF file.")
                self.catalog.token.read(data.get("token"))
            return self.start(kind, data)
        if kind == "forget-token":
            with self.lock:
                if self.active:
                    raise ValueError("Wait until the current task finishes")
                self.catalog.token.path.unlink(missing_ok=True)
            return {}
        if kind == "stop":
            self.stop(data.get("id"))
        elif kind in ("pause-task", "resume-task"):
            with self.lock:
                if self.active != data.get("id") or not self.can_pause():
                    raise ValueError("This task cannot be paused or resumed. Check its latest status.")
                marker = self.runtime.control_dir / "pause"
                if kind == "pause-task" and self.status == "Running":
                    # Resume and pause may arrive faster than one worker poll.
                    self.pause_generation += 1
                    pending = marker.with_suffix(".tmp")
                    pending.write_text(str(self.pause_generation))
                    pending.chmod(0o644)
                    pending.replace(marker)
                    self.status = "Pausing"
                elif kind == "resume-task":
                    marker.unlink(missing_ok=True)
                    self.status = "Running"
                self.workspace.update({})
        elif kind in ("pause", "resume"):
            with self.lock:
                if (
                    not self.transfer
                    or self.active != data.get("id")
                    or self.finishing
                    or self.cancel.is_set()
                ):
                    raise ValueError(
                        "This download is no longer active. Check the latest status."
                    )
                paused = kind == "pause"
                self.transfer.pause(paused)
                self.status = "Paused" if paused else "Downloading"
                self.workspace.update({})
        elif kind == "remove":
            with self.lock:
                self.require_idle()
                self.workspace.record_install(data["file"])
                for file in model_files(data["file"]):
                    path = self.catalog.models / file
                    path.unlink(missing_ok=True)
                    path.with_suffix(".partial").unlink(missing_ok=True)
                issue = self.download_issue or self.interrupted_download()
                if issue and Path(issue["file"]).name == data["file"]:
                    self.pending_download.unlink(missing_ok=True)
                    self.download_issue = None
        elif kind == "preset":
            key = name(data["name"])
            with self.lock:
                saved = self.saved()
                if key in PRESETS or key in saved:
                    raise ValueError("Choose a new preset name")
                settings = data["settings"]
                if not isinstance(settings, dict) or "token" in settings:
                    raise ValueError("Invalid preset")
                saved[key] = model_settings(settings)
                pending = self.presets.with_suffix(".tmp")
                pending.write_text(json.dumps(saved))
                pending.replace(self.presets)
        elif kind == "import":
            self.require_idle()
            if (
                type(data.get("version")) is not int
                or data["version"] != 1
                or not isinstance(data.get("text"), str)
                or not data["text"].strip()
            ):
                raise ValueError("Expected a non-empty version 1 conversation file")
            ident = "import-" + secrets.token_hex(6)
            transcript = self.history / (ident + ".log")
            with transcript.open("x") as stream:
                try:
                    stream.write(data["text"])
                    stream.flush()
                    self.workspace.activate(replace(
                        self.sessions.current, state=dict(self.workspace.state, history=ident, parent="")
                    ), task=ident)
                except (OSError, ValueError, sqlite3.Error):
                    transcript.unlink(missing_ok=True)
                    raise
            return dict(id=ident)
        else:
            raise ValueError("Unknown action")
        return {}

    def upload(self, params, stream, size):
        with self.lock:
            self.require_idle()
            if "scope" in params:
                self.workspace.check_scope(params["scope"][0])
            self.uploading = True
        try:
            return self.save_upload(params, stream, size)
        finally:
            with self.lock:
                self.uploading = False

    def save_upload(self, params, stream, size):
        file = name(params["file"][0])
        image = "project" in params
        if image:
            folder = self.projects / name(params["project"][0])
            if folder.is_symlink() or size > 20 * 1024**2:
                raise ValueError("Invalid project or image exceeds 20 MiB")
            folder.mkdir(exist_ok=True)
            if os.geteuid() == 0 and folder.stat().st_uid == 0:
                owner = self.root.stat()
                os.chown(folder, owner.st_uid or 1000, owner.st_gid or 1000)
            file = "attachment-" + secrets.token_hex(6) + Path(file).suffix.lower()
        else:
            folder = self.catalog.models
            if not file.endswith(".gguf"):
                raise ValueError("Expected .gguf")
        dest = folder / file
        if dest.exists() or dest.is_symlink():
            raise ValueError("Already installed")
        tmp = self.root / ("upload-" + secrets.token_hex(12))
        archived = None
        try:
            with tmp.open("xb") as out:
                while size:
                    chunk = stream.read(min(size, 1024**2))
                    if not chunk:
                        raise ValueError("Incomplete upload")
                    out.write(chunk)
                    size -= len(chunk)
            if image:
                with tmp.open("rb") as f:
                    attachments.mime(f.read(12))
                archive = attachments.folder(self.root, folder.name)
                archive.mkdir(exist_ok=True, parents=True)
                with (archive / file).open("xb") as out, tmp.open("rb") as src:
                    archived = archive / file
                    shutil.copyfileobj(src, out)
                owner = self.root.stat()
                os.chown(tmp, owner.st_uid or 1000, owner.st_gid or 1000)
            else:
                check(tmp)
            tmp.replace(dest)
            archived = None
        finally:
            if archived:
                archived.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
        model = HEAD_OWNERS.get(file, file)
        if "project" not in params:
            with self.lock:
                self.workspace.record_install(model)
        return dict(file=model)


class API(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj, status=200, mime="application/json"):
        payload = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; object-src 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def route(self):
        app = self.server.app
        url = urlparse(self.path)
        params = parse_qs(url.query)
        if self.command == "GET" and url.path == "/sync":
            return app.workspace.serve(self, app.key)
        if self.command == "GET" and url.path.startswith("/watch/"):
            return self.player(url.path[7:] or "index.html")
        assets = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/app.js": ("app.js", "text/javascript"),
            "/app.css": ("app.css", "text/css"),
            "/body.woff2": ("body.woff2", "font/woff2"),
            "/mono.woff2": ("mono.woff2", "font/woff2"),
        }
        if url.path in assets and self.command == "GET":
            file, mime = assets[url.path]
            return self.reply(
                (Path(__file__).parent / "web" / file).read_bytes(), mime=mime
            )
        if not secrets.compare_digest(
            self.headers.get("X-Session", "").encode(), app.key.encode()
        ):
            return self.reply(
                {
                    "error": "Session expired or missing. Open the latest private link from docker compose logs app."
                },
                403,
            )
        if self.command == "GET":
            if url.path == "/info":
                return self.reply(app.info())
            if url.path == "/sessions":
                with app.lock:
                    items = app.sessions.listing()
                return self.reply(items)
            if url.path == "/skills":
                return self.reply(SKILLS)
            if url.path == "/result":
                return self.reply(app.conversations.read(params["id"][0]))
            if url.path == "/events":
                ident = name(params["id"][0])
                file = app.history / (ident + ".log")
                with file.open("rb") as f:
                    f.seek(int(params["offset"][0]))
                    block = f.read(256 * 1024)
                    more = f.tell() < os.fstat(f.fileno()).st_size
                    # An offset counts source bytes, never re-encoded characters.
                    # Leave a split UTF-8 character for the next page.
                    text, consumed = codecs.utf_8_decode(block, "replace", not more)
                    stats = None
                    status = app.status
                    if not more and ident != app.active:
                        if app.conversations.path(ident).exists():
                            try:
                                status = app.conversations.read(ident)["status"]
                            except ValueError:
                                status = "Error"
                        try:
                            stats = json.loads(
                                (app.history / (ident + ".stats.json")).read_text()
                            )
                        except (ValueError, OSError):
                            pass
                    return self.reply(
                        dict(
                            text=text,
                            size=consumed,
                            more=more,
                            status=status,
                            stats=stats,
                            resumable=app.conversations.path(ident).is_file(),
                        )
                    )
            return self.reply({}, 404)
        size = int(self.headers["Content-Length"])
        if not 0 < size <= 80 * 1024**3:
            raise ValueError("Invalid upload size")
        if url.path == "/upload":
            return self.reply(app.upload(params, self.rfile, size))
        if size > 32 * 1024**2:
            raise ValueError("Request too large")
        return self.reply(app.action(url.path[1:], json.loads(self.rfile.read(size))))

    def player(self, file):
        media = {
            "index.html": "text/html; charset=utf-8",
            "player.css": "text/css",
            "demo.mp4": "video/mp4",
            "demo.webm": "video/webm",
            "preview.png": "image/png",
            "demo.vtt": "text/vtt",
        }
        if file not in media:
            return self.reply({}, 404)
        path = Path(__file__).resolve().parents[1] / "docs" / file
        size = path.stat().st_size
        start, end = 0, size - 1
        span = self.headers.get("Range")
        if span:
            import re

            match = re.fullmatch(r"bytes=(\d+)-(\d*)", span)
            if not match:
                return self.reply({}, 416)
            start = int(match[1])
            end = min(end, int(match[2] or end))
            if start > end:
                return self.reply({}, 416)
        self.send_response(206 if span else 200)
        if span:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Content-Type", media[file])
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            self.wfile.write(stream.read(end - start + 1))

    def handle_api(self):
        try:
            self.connection.settimeout(90)
            self.route()
        except (ConnectionResetError, BrokenPipeError):
            return
        except sqlite3.Error:
            self.reply(dict(error="Session storage failed. Check data/sessions.sqlite3, permissions and free space, then retry."), 500)
        except OSError as exc:
            self.reply(dict(error=storage_error(exc)), 500)
        except (ValueError, KeyError, TypeError, OverflowError, RuntimeError) as exc:
            self.reply(dict(error=str(exc)), 400)

    do_GET = do_POST = handle_api


def main():
    if os.getenv("PARANOID_BIND", "127.0.0.1") not in ("127.0.0.1", "0.0.0.0"):
        raise SystemExit(
            "Set PARANOID_BIND to 127.0.0.1 (local) or 0.0.0.0 (all IPv4 interfaces)"
        )
    if os.getenv("PARANOID_DEVICE", "amd") not in ("cpu", "nvidia", "amd"):
        raise SystemExit("Set PARANOID_DEVICE to amd, nvidia or cpu")
    install = os.getenv("PARANOID_INSTALL", "none")
    if install not in (*PRESETS, "auto", "none"):
        raise SystemExit(
            f"Set PARANOID_INSTALL to auto, none or one of: {', '.join(PRESETS)}"
        )
    if os.getenv("PARANOID_PRESET") and os.environ["PARANOID_PRESET"] not in PRESETS:
        raise SystemExit(f"Set PARANOID_PRESET to one of: {', '.join(PRESETS)}")
    root = Path("/data")
    # Hold the shared data directory exclusively for the controller lifetime.
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Another controller is using this data directory.") from None
    app = Controller(root, Runtime(root))
    server = ThreadingHTTPServer(("0.0.0.0", 8090), API)
    server.app = app
    session = Path("/run/paranoid-ai.key")
    session.touch(mode=0o600)
    session.write_text(app.key)
    try:
        app.recover()
        if not app.error:
            app.setup(install)
    except (OSError, RuntimeError) as exc:
        app.status = "Error"
        app.error = storage_error(exc) if isinstance(exc, OSError) else str(exc)
    print(
        "Paranoid.AI | Open http://localhost:"
        + os.getenv("PARANOID_PORT", "8090")
        + "/#"
        + app.key
    )
    if os.getenv("PARANOID_BIND") == "0.0.0.0":
        print(
            "Network access enabled on all IPv4 interfaces. Replace localhost with the host IP. "
            "HTTP is not encrypted. Use only on a trusted network and keep the session link private."
        )
    if app.active:
        print(
            "Downloading "
            + PRESETS[app.default]["file"]
            + ". Follow progress in the browser."
        )

    def shutdown(*args):
        app.action("stop", {})
        if app.interrupting:
            app.interrupting.join(20)
        raise SystemExit

    signal.signal(signal.SIGTERM, shutdown)
    server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        raise SystemExit(
            f"Paranoid.AI could not start. Check Docker and the data mount: {exc}"
        ) from None
