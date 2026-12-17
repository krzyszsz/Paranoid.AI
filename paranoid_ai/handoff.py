"""One local, short-lived task description. The controller cannot execute it."""

import hashlib
import json
import os
import re
import secrets
import time

from .runtime import model_settings

LIFETIME = 600
MAX_BYTES = 1024 * 1024


def prepare(root, prompt, settings, *, unattended=False):
    if type(unattended) is not bool:
        raise ValueError("Choose a host approval mode")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Write a host task first")
    data = json.dumps(
        {
            "issued": time.time(),
            "nonce": secrets.token_hex(16),
            "prompt": prompt,
            "unattended": unattended,
            "settings": model_settings(settings),
        }
    ).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("Host request exceeds 1 MiB. Shorten the task.")
    folder = root / "host-requests"
    if folder.is_symlink():
        raise ValueError("Host request directory cannot be a link")
    folder.mkdir(mode=0o700, exist_ok=True)
    owner = root.stat()
    if os.geteuid() == 0:
        os.chown(folder, owner.st_uid or 1000, owner.st_gid or 1000)
    for old in folder.glob("*.json"):
        if (
            re.fullmatch("[a-f0-9]{64}", old.stem)
            and old.lstat().st_mtime < time.time() - LIFETIME
        ):
            old.unlink(missing_ok=True)
    ident = hashlib.sha256(data).hexdigest()
    with (folder / (ident + ".json")).open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        if os.geteuid() == 0:
            os.fchown(f.fileno(), owner.st_uid or 1000, owner.st_gid or 1000)
        f.write(data)
    return ident


def review(root, ident, *, unattended=False):
    if not re.fullmatch("[a-f0-9]{64}", ident):
        raise ValueError("Invalid host request ID")
    file = root / "host-requests" / (ident + ".json")
    if file.parent.is_symlink() or file.is_symlink() or not file.is_file():
        raise ValueError("Request missing or already used. Prepare a new host task.")
    with file.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES or hashlib.sha256(data).hexdigest() != ident:
        raise ValueError("Host request changed. Prepare a new one.")
    request = json.loads(data)
    if request.get("unattended", False) is not unattended:
        raise ValueError(
            "Approval mode does not match the request. Use the exact command from Paranoid.AI."
        )
    if not 0 <= time.time() - request["issued"] <= LIFETIME:
        file.unlink(missing_ok=True)
        raise ValueError("Host request expired. Prepare a new one.")
    return file, request["prompt"], model_settings(request["settings"])
