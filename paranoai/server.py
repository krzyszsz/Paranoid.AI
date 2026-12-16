import json
import os
import secrets
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .catalog import PRESETS, Catalog, check, name, shards
from .runtime import Runtime


class Controller:
    def __init__(self, root, runtime):
        self.root, self.runtime = root, runtime
        self.catalog = Catalog(root)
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
        self.key = secrets.token_urlsafe(32)
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.active = ""
        self.status = "Ready"

    def info(self):
        history = sorted(self.history.glob("*.log"), reverse=True)

        def title(file):
            with file.open(errors="replace") as stream:
                first = stream.readline(140).strip()
                if first == "===== You =====":
                    first = stream.readline(100).strip()
                return first or file.stem

        return dict(
            models=self.catalog.installed(),
            presets=PRESETS,
            custom=json.loads(self.presets.read_text())
            if self.presets.exists()
            else {},
            history=[p.stem for p in history],
            titles={p.stem: title(p) for p in history[:100]},
            projects=sorted(p.name for p in self.projects.iterdir() if p.is_dir()),
            host=self.runtime.host,
            external=bool(self.runtime.external),
            default=os.getenv("PARANO_PRESET") or os.getenv("PARANO_INSTALL") or "48",
            active=self.active,
            status=self.status,
        )

    def start(self, kind, data):
        with self.lock:
            if self.active:
                raise ValueError("A task is already running")
            ident = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
            self.active = ident
            self.status = "Running" if kind == "run" else "Downloading"
            self.cancel.clear()
            (self.history / (ident + ".log")).touch()
            threading.Thread(
                target=self.execute, args=(kind, data, ident), daemon=True
            ).start()
            return dict(id=ident)

    def execute(self, kind, data, ident):
        with (self.history / (ident + ".log")).open("a", buffering=1) as f:

            def log(message):
                print(message, file=f)

            try:
                if kind == "run":
                    log("===== You =====")
                    log(data["prompt"])
                    self.runtime.run(data, log, self.cancel)
                else:
                    self.catalog.download(data, log, self.cancel)
                status = "Finished"
            except Exception as e:
                status = "Error"
                log(
                    str(e)[:2000]
                    if kind == "run" or isinstance(e, ValueError)
                    else "Download interrupted. Retry to resume."
                )
            with self.lock:
                self.status = "Stopped" if self.cancel.is_set() else status
                log("===== " + self.status + " =====")
                self.active = ""

    def action(self, kind, data):
        if kind in ("run", "download"):
            return self.start(kind, data)
        if kind == "stop":
            with self.lock:
                if self.active:
                    self.cancel.set()
                    self.runtime.interrupt()
        elif kind == "remove":
            with self.lock:
                if self.active:
                    raise ValueError("Wait until the current task finishes")
                for file in shards(data["file"]):
                    (self.catalog.models / file).unlink(missing_ok=True)
        elif kind == "preset":
            key = name(data["name"])
            with self.lock:
                saved = self.info()["custom"]
                if key in PRESETS or key in saved:
                    raise ValueError("Choose a new preset name")
                settings = data["settings"]
                if not isinstance(settings, dict) or "token" in settings:
                    raise ValueError("Invalid preset")
                shards(settings["file"])
                saved[key] = settings
                pending = self.presets.with_suffix(".tmp")
                pending.write_text(json.dumps(saved))
                pending.replace(self.presets)
        elif kind == "import":
            if data.get("version") != 1 or not isinstance(data.get("text"), str):
                raise ValueError("Invalid conversation file")
            ident = "import-" + secrets.token_hex(6)
            (self.history / (ident + ".log")).write_text(data["text"])
            return dict(id=ident)
        else:
            raise ValueError("Unknown action")
        return {}

    def upload(self, params, stream, size):
        if self.active:
            raise ValueError("Wait until the current task finishes")
        file = name(params["file"][0])
        image = "project" in params
        if image:
            folder = self.projects / name(params["project"][0])
            if folder.is_symlink() or size > 20 * 1024**2:
                raise ValueError("Invalid project or image exceeds 20 MiB")
            folder.mkdir(exist_ok=True)
            file = "attachment-" + secrets.token_hex(6) + Path(file).suffix.lower()
        else:
            folder = self.catalog.models
            if not file.endswith(".gguf"):
                raise ValueError("Expected .gguf")
        dest = folder / file
        if dest.exists() or dest.is_symlink():
            raise ValueError("Already installed")
        tmp = self.root / ("upload-" + secrets.token_hex(12))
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
                    if not f.read(12).startswith(
                        (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"RIFF", b"GIF8")
                    ):
                        raise ValueError("Use PNG, JPEG, WebP or GIF")
                owner = self.root.stat()
                os.chown(tmp, owner.st_uid or 1000, owner.st_gid or 1000)
            else:
                check(tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return dict(file=file)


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
        if not secrets.compare_digest(self.headers.get("X-Session", ""), app.key):
            return self.reply({"error": "Open the link printed by the server."}, 403)
        if self.command == "GET":
            if url.path == "/info":
                return self.reply(app.info())
            if url.path == "/events":
                file = app.history / (name(params["id"][0]) + ".log")
                with file.open("rb") as f:
                    f.seek(int(params["offset"][0]))
                    block = f.read(256 * 1024)
                    if len(block) == 256 * 1024:
                        block = block.decode(errors="ignore").encode()
                    return self.reply(
                        dict(
                            text=block.decode(),
                            size=len(block),
                            more=f.tell() < file.stat().st_size or len(block) >= 262140,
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
            self.route()
        except (ConnectionResetError, BrokenPipeError):
            return
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.reply(dict(error=str(exc)), 400)

    do_GET = do_POST = handle_api


def main():
    if os.getenv("PARANO_DEVICE", "amd") not in ("cpu", "nvidia", "amd"):
        raise SystemExit("Set PARANO_DEVICE to amd, nvidia or cpu")
    for key in ("PARANO_PRESET", "PARANO_INSTALL"):
        if os.getenv(key) and os.environ[key] not in PRESETS:
            raise SystemExit(f"{key} must be one of: {', '.join(PRESETS)}")
    root = Path("/data")
    app = Controller(root, Runtime(root))
    server = ThreadingHTTPServer(("0.0.0.0", 8090), API)
    server.app = app
    session = Path("/run/paranoai.key")
    session.touch(mode=0o600)
    session.write_text(app.key)
    print("Open http://localhost:8090/#" + app.key)
    if os.getenv("PARANO_INSTALL"):
        preset = PRESETS[os.environ["PARANO_INSTALL"]]
        app.start(
            "download",
            dict(repo=preset["repo"], file=preset.get("folder", "") + preset["file"]),
        )

    def shutdown(*args):
        app.action("stop", {})
        raise SystemExit

    signal.signal(signal.SIGTERM, shutdown)
    server.serve_forever()


if __name__ == "__main__":
    main()
