"""Authenticated workspace updates. Logs stay paginated on the HTTP API."""

import json
import secrets
import select
import threading
import time
from urllib.parse import urlsplit

from wsproto import ConnectionType, WSConnection
from wsproto.events import AcceptConnection, CloseConnection, Ping, Request, TextMessage
from wsproto.utilities import ProtocolError

from feedback_agent.skills import skill_allowlist

from .catalog import PRESETS, name, preset_for
from .runtime import MODEL_FIELDS, MODES, model_settings


class Workspace:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}
        self.clients = 0
        self.running = {}
        self.revision = 0
        self.draft_id = ""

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
            elif draft_id is not None:
                self.draft_id = draft_id
            self.state.update(patch)
            if running is not None:
                self.running = running
            self.revision += 1
            return stale and bool(base), conflict

    def publish(self, message):
        data = json.loads(message)
        if not isinstance(data, dict):
            raise ValueError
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
        return self.update(data, base=base, draft_base=draft_base, draft_id=draft_id)

    def reopen(self, catalog):
        if self.running:
            self.state = {**self.running, **self.state}
        elif self.state.get("preset") == "":
            # An uploaded model with no preset cannot be reinstalled on send.
            # Let the browser seed its default if the file has been removed.
            file = self.state["options"]["file"]
            if not preset_for(file) and file not in catalog.installed():
                del self.state["preset"], self.state["options"]

    def serve(self, api, key, catalog):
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
                if not self.clients:
                    self.reopen(catalog)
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
                        permissions = self.state.get("permissions")
                        if permissions:
                            permissions["external"] = False
                            file = self.state.get("options", {}).get("file")
                            if preset_for(file).get("isolated"):
                                permissions.update(access=False, internet=False)
        except (OSError, ProtocolError, ValueError, StopIteration):
            return

    def listen(self, ws, sock):
        sent, last_seen, ping = -1, time.monotonic(), time.monotonic()
        message, ack = "", 0
        conflict = draft_conflict = False
        while True:
            with self.lock:
                revision = self.revision
                frame = None
                if revision != sent:
                    frame = dict(
                        state={"prompt": "", "attachments": [], **self.running, **self.state},
                        ack=ack, conflict=conflict,
                        draftId=self.draft_id, draftConflict=draft_conflict,
                    )
            if frame is not None:
                sock.sendall(ws.send(TextMessage(data=json.dumps(frame))))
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
                        stale, rejected = self.publish(message)
                        conflict |= stale
                        draft_conflict |= rejected
                        ack += 1
                        message = ""
