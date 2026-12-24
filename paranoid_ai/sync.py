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

from .catalog import PRESETS, name
from .runtime import MODEL_FIELDS, model_settings


class Workspace:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}
        self.clients = 0
        self.running = {}
        self.revision = 0

    def update(self, patch, *, running=None, base=None):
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
            self.state.update(patch)
            if running is not None:
                self.running = running
                if not running and not self.clients:
                    self.state.clear()
            self.revision += 1
            return stale and bool(base)

    def publish(self, message):
        data = json.loads(message)
        if not isinstance(data, dict):
            raise ValueError
        base = data.pop("base", None)
        if base is not None and (not isinstance(base, dict) or "options" not in data):
            raise ValueError
        for field, value in data.items():
            if field in ("project", "prompt", "preset", "history", "mode", "parent"):
                if not isinstance(value, str):
                    raise ValueError
                if field == "prompt" and len(value) > 262144:
                    raise ValueError
                if field == "project" or (field in ("history", "parent", "preset") and value):
                    name(value)
                if field == "mode" and value not in ("direct", "harness"):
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
        return self.update(data, base=base)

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
                self.clients += 1
                if self.clients == 1 and self.running:
                    self.state = {**self.running, **self.state}
            try:
                self.listen(ws, sock)
            finally:
                with self.lock:
                    self.clients -= 1
                    if not self.clients:
                        # A reload mid-task must not pair the active model's
                        # options with the next model's preset. Never retain
                        # the draft, attachments or external credentials.
                        keep = ("preset", "options", "mode", "project") if self.running else ()
                        self.state = {k: self.state[k] for k in keep if k in self.state}
        except (OSError, ProtocolError, ValueError, StopIteration):
            return

    def listen(self, ws, sock):
        sent, last_seen, ping = -1, time.monotonic(), time.monotonic()
        message, ack = "", 0
        conflict = False
        while True:
            with self.lock:
                revision = self.revision
                patch = {**self.running, **self.state} if revision != sent else None
            if patch is not None:
                frame = dict(state=patch, ack=ack, conflict=conflict)
                sock.sendall(ws.send(TextMessage(data=json.dumps(frame))))
                conflict = False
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
                        conflict = self.publish(message) or conflict
                        ack += 1
                        message = ""
