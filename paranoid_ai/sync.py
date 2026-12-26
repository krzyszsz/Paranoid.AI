"""Authenticated workspace updates. Logs stay paginated on the HTTP API."""

import json
import secrets
import select
import sqlite3
import threading
import time
from dataclasses import replace
from urllib.parse import urlsplit

from wsproto import ConnectionType, WSConnection
from wsproto.events import AcceptConnection, CloseConnection, Ping, Request, TextMessage
from wsproto.utilities import ProtocolError

from feedback_agent.skills import skill_allowlist

from .catalog import PRESETS, name, preset_for
from .runtime import MODEL_FIELDS, MODES, model_settings


class Workspace:
    def __init__(self, sessions=None, lock=None, catalog=None):
        self.lock = lock or threading.RLock()
        self.sessions = sessions
        self.catalog = catalog
        self.state = sessions.current.state if sessions else {}
        self.clients = 0
        self.running = {}
        self.revision = 0
        self.draft_id = sessions.current.draft if sessions else ""

    def check_scope(self, scope):
        if self.sessions and scope != self.sessions.scope:
            raise ValueError("The session changed. Check the current session and try again.")

    def record_install(self, file):
        current = self.sessions.current
        if (not current.installed and file and file == self.state.get("options", {}).get("file")
                and file in self.catalog.installed()):
            self.sessions.save(replace(current, installed=file))

    def activate(self, session, *, task=None, running=None):
        """Publish a snapshot only after its durable write succeeds."""
        if session.id != self.sessions.current.id:
            self.record_install(self.state.get("options", {}).get("file"))
        self.sessions.save(session, task)
        self.state, self.draft_id = session.state, session.draft
        self.running = running or {}
        self.revision += 1

    def update(self, patch, *, running=None, base=None, draft_base=None, draft_id=None):
        # Never copy HF credentials, host grants or modal state between tabs.
        with self.lock:
            # A second tab can switch presets while an edit is in flight.
            # Acknowledge the frame with the winning selection, even if the
            # two presets share a GGUF. Unrelated chat edits still apply.
            selection = ("preset", "options", "permissions")
            stale = base is not None and "options" in self.state and any(
                self.state[k] != base.get(k) for k in selection if k in self.state
            )
            if stale:
                for field in selection:
                    patch.pop(field, None)
            # Prompt and uploaded image references are one edit. IDs are
            # chained by the writer, so it can type ahead of the socket ACK.
            conflict = draft_id is not None and draft_base != self.draft_id
            if conflict:
                patch.pop("prompt")
                patch.pop("attachments")
            next_id = self.draft_id if conflict or draft_id is None else draft_id
            if patch:
                state = {**self.state, **patch}
                if self.sessions:
                    current = self.sessions.current
                    file = state.get("options", {}).get("file")
                    installed = current.installed if file == current.installed else ""
                    # Check once on selection or first edit, never per keystroke.
                    if (file and not installed and self.catalog and "options" in patch
                            and file in self.catalog.installed()):
                        installed = file
                    self.sessions.save(replace(current, state=state, draft=next_id, installed=installed))
                self.state, self.draft_id = state, next_id
            if running is not None:
                self.running = running
            self.revision += 1
            return stale and bool(base), conflict

    def publish(self, message, *, socket=False):
        data = json.loads(message)
        if not isinstance(data, dict):
            raise ValueError
        scope = data.pop("scope", None)
        base = data.pop("base", None)
        if base is not None and (not isinstance(base, dict) or "options" not in data):
            raise ValueError
        if {"prompt", "attachments", "draftBase", "draftId"}.intersection(data):
            if (
                "prompt" not in data or "attachments" not in data
                or not isinstance(data.get("draftBase"), str)
                or not isinstance(data.get("draftId"), str)
                or len(data["draftBase"]) > 80
                or not 0 < len(data["draftId"]) <= 80
                or data["draftId"] == data["draftBase"]
            ):
                raise ValueError("Send a complete, versioned draft")
        draft_base = data.pop("draftBase", None)
        draft_id = data.pop("draftId", None)
        for field, value in data.items():
            if field in ("project", "prompt", "preset", "history", "mode", "parent"):
                if not isinstance(value, str):
                    raise ValueError
                if field == "prompt" and len(value) > 262144:
                    raise ValueError
                if field == "project" or (field in ("history", "parent", "preset") and value):
                    name(value)
                if field == "mode" and value not in MODES:
                    raise ValueError
            elif field == "attachments":
                if not isinstance(value, list) or any(
                    not isinstance(file, str) for file in value
                ):
                    raise ValueError
            elif field == "permissions":
                if (
                    not isinstance(value, dict)
                    or set(value) != {"access", "internet", "external"}
                    or not all(type(flag) is bool for flag in value.values())
                ):
                    raise ValueError
            elif field == "options":
                if (
                    not isinstance(value, dict)
                    or value.keys() - MODEL_FIELDS - {"label", "isolated"}
                    or not isinstance(value.get("file"), str)
                ):
                    raise ValueError
                skill_allowlist(value.get("skills"))
                if any(isinstance(v, (list, dict)) for k, v in value.items() if k != "skills"):
                    raise ValueError
                try:
                    model_settings(value)
                except (KeyError, TypeError) as exc:
                    raise ValueError("Incomplete model settings") from exc
            else:
                raise ValueError
        if ("preset" in data) != ("options" in data):
            raise ValueError("Select the preset and settings together")
        preset = PRESETS.get(data.get("preset"))
        if preset and any(preset.get(k) != data["options"].get(k) for k in ("file", "vram")):
            raise ValueError("Preset and model do not match")
        with self.lock:
            if socket or scope is not None:
                self.check_scope(scope)
            if self.sessions:
                for field in ("history", "parent"):
                    if data.get(field) and not self.sessions.owns(data[field]):
                        raise ValueError("That task is not part of this session.")
            return self.update(data, base=base, draft_base=draft_base, draft_id=draft_id)

    def serve(self, api, key):
        headers = api.headers
        protocols = [
            s.strip() for s in headers.get("Sec-WebSocket-Protocol", "").split(",")
        ]
        if (
            len(protocols) != 2
            or protocols[0] != "paranoid"
            or not secrets.compare_digest(protocols[1].encode(), key.encode())
            or urlsplit(headers.get("Origin", "")).netloc != headers.get("Host")
            or headers.get("Upgrade", "").lower() != "websocket"
        ):
            return api.reply({"error": "Open the current private link."}, 403)
        api.close_connection = True
        sock = api.connection
        sock.settimeout(5)
        ws = WSConnection(ConnectionType.SERVER)
        try:
            ws.initiate_upgrade_connection(
                [(k.encode(), v.encode()) for k, v in headers.items()], api.path
            )
            if not isinstance(next(ws.events()), Request):
                return
            sock.sendall(ws.send(AcceptConnection(subprotocol="paranoid")))
            with self.lock:
                if not self.state.get("options"):
                    try:
                        self.update({**api.server.app.initial_state(), **self.state})
                    except (OSError, sqlite3.Error):
                        sock.sendall(ws.send(CloseConnection(code=1011, reason="Cannot save session. Check disk space and data permissions.")))
                        return
                self.clients += 1
            try:
                self.listen(ws, sock)
            finally:
                with self.lock:
                    self.clients -= 1
                    if not self.clients:
                        # The workspace belongs to this controller, not to a
                        # socket. Never carry external or isolated-model grants
                        # into a new browser session.
                        permissions = self.state.get("permissions", {}).copy()
                        if permissions:
                            permissions["external"] = False
                            file = self.state.get("options", {}).get("file")
                            if preset_for(file).get("isolated"):
                                permissions.update(access=False, internet=False)
                            if permissions != self.state["permissions"]:
                                self.update({"permissions": permissions})
        except (OSError, sqlite3.Error, ProtocolError, ValueError, StopIteration):
            return

    def listen(self, ws, sock):
        sent, last_seen, ping = -1, time.monotonic(), time.monotonic()
        message, ack, error = "", 0, ""
        conflict = draft_conflict = False
        while True:
            with self.lock:
                revision = self.revision
                frame = None
                if revision != sent or error:
                    frame = dict(
                        scope=self.sessions.scope,
                        session=self.sessions.current.id,
                        listing=self.sessions.revision,
                        installed=self.sessions.current.installed,
                        title=self.sessions.current.name,
                        error=error,
                        state={"prompt": "", "attachments": [], **self.running, **self.state},
                        ack=ack, conflict=conflict,
                        draftId=self.draft_id, draftConflict=draft_conflict,
                    )
            if frame is not None:
                sock.sendall(ws.send(TextMessage(data=json.dumps(frame))))
                error = ""
                conflict = draft_conflict = False
                sent = revision
            now = time.monotonic()
            if now - last_seen > 35:
                return
            if now - ping > 12:
                sock.sendall(ws.send(Ping()))
                ping = now
            if not select.select([sock], [], [], 0.1)[0]:
                continue
            data = sock.recv(65536)
            if not data:
                return
            ws.receive_data(data)
            last_seen = time.monotonic()
            for event in ws.events():
                if isinstance(event, (Ping, CloseConnection)):
                    sock.sendall(ws.send(event.response()))
                    if isinstance(event, CloseConnection):
                        return
                if isinstance(event, TextMessage):
                    message += event.data
                    if len(message) > 2**21:
                        sock.sendall(ws.send(CloseConnection(code=1009)))
                        return
                    if event.message_finished:
                        try:
                            stale, rejected = self.publish(message, socket=True)
                            conflict |= stale
                            draft_conflict |= rejected
                        except (ValueError, TypeError, KeyError, OSError, sqlite3.Error) as exc:
                            error = f"Edit not saved: {exc or 'invalid settings'}. Check settings and storage."
                        ack += 1
                        message = ""
