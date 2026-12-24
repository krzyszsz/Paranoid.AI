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

from .catalog import name
from .runtime import MODEL_FIELDS


class Workspace:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}
        self.clients = 0
        self.running = {}
        self.revision = 0

    def update(self, patch, *, running=None):
        # Never copy HF credentials, host grants or modal state between tabs.
        with self.lock:
            self.state.update(patch)
            if running is not None:
                self.running = running
                if not running and not self.clients:
                    self.state.clear()
            self.revision += 1

    def publish(self, message):
        data = json.loads(message)
        if not isinstance(data, dict):
            raise ValueError
        for field, value in data.items():
            if field in ("project", "prompt", "preset", "history", "mode", "parent"):
                if not isinstance(value, str):
                    raise ValueError
                if field == "prompt" and len(value) > 262144:
                    raise ValueError
                if field in ("history", "parent") and value:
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
            else:
                raise ValueError
        self.update(data)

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
        while True:
            with self.lock:
                revision = self.revision
                patch = {**self.running, **self.state} if revision != sent else None
            if patch is not None:
                sock.sendall(
                    ws.send(TextMessage(data=json.dumps(dict(state=patch, ack=ack))))
                )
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
                        self.publish(message)
                        ack += 1
                        message = ""
