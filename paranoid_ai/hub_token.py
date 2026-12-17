"""A single Hugging Face read token, outside the model and project mounts."""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TokenRequired(ValueError):
    pass


class HubToken:
    def __init__(self, root, host=None):
        self.path = root / ".huggingface"
        self.rejected = None
        location = Path(host or root) / self.path.name
        self.instructions = (
            "Cannot download from Hugging Face without a valid read token. "
            "Enter it in Manage models or save it in "
            f"{location} as one line starting with hf_ (no quotes, no HF_TOKEN= prefix). "
            "Create a read token at https://huggingface.co/settings/tokens."
        )

    def require(self, supplied=None):
        if self.path.is_symlink():
            raise TokenRequired("Remove the credential symlink. " + self.instructions)
        from_file = supplied is None or supplied == ""
        if from_file:
            try:
                with self.path.open(encoding="ascii") as stream:
                    supplied = stream.read(1025)
            except (OSError, UnicodeError):
                raise TokenRequired(self.instructions) from None
        if not isinstance(supplied, str) or len(supplied) > 1024:
            raise TokenRequired(self.instructions)
        token = supplied.strip()
        if not re.fullmatch(r"hf_[a-zA-Z0-9_-]+", token):
            raise TokenRequired(self.instructions)
        if from_file and hashlib.sha256(token.encode()).digest() == self.rejected:
            raise TokenRequired("The saved token was rejected. " + self.instructions)
        return token

    def saved(self):
        try:
            self.require()
        except TokenRequired:
            return False
        return True

    def verified(self, supplied=None):
        # Public model metadata can succeed even with an invalid bearer token.
        token = self.require(supplied)
        request = Request("https://huggingface.co/api/whoami-v2")
        request.add_unredirected_header("Authorization", "Bearer " + token)
        try:
            with urlopen(request, timeout=20) as response:
                if response.status != 200 or response.url != request.full_url:
                    raise TokenRequired(
                        "Hugging Face did not confirm this token. Retry later."
                    )
        except HTTPError as exc:
            if exc.code in (401, 403):
                self.rejected = hashlib.sha256(token.encode()).digest()
                raise TokenRequired(
                    "Hugging Face rejected the token. " + self.instructions
                ) from None
            raise TokenRequired(
                f"Hugging Face HTTP {exc.code}. Cannot verify the token. Retry later."
            ) from None
        except (URLError, OSError):
            raise TokenRequired(
                "Cannot verify the Hugging Face token. Check your connection and retry."
            ) from None
        self.rejected = None
        return token

    def save(self, token):
        # Never truncate a working credential if the replacement cannot be written.
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as temp:
            pending = Path(temp.name)
            try:
                temp.write(token.encode("ascii"))
                temp.flush()
                owner = self.path.parent.stat()
                if os.geteuid() == 0 and owner.st_uid:
                    os.fchown(temp.fileno(), owner.st_uid, owner.st_gid)
                pending.replace(self.path)
            finally:
                pending.unlink(missing_ok=True)


def download(url, target):
    """Pinned benchmark downloads use the same token without putting it in argv."""
    if not url.startswith("https://huggingface.co/"):
        raise ValueError("Expected a Hugging Face download URL")
    root = Path(os.getenv("PARANOID_DATA") or "data").absolute()
    token = HubToken(root).verified()
    return subprocess.run(
        [
            "curl",
            "-q",
            "-fsSL",
            "--retry",
            "6",
            "-C",
            "-",
            "-o",
            target,
            "--header",
            "@-",
            "--proto",
            "=https",
            url,
        ],
        input=f"Authorization: Bearer {token}\n",
        text=True,
    ).returncode


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python3 -m paranoid_ai.hub_token URL TARGET")
    try:
        raise SystemExit(download(*sys.argv[1:]))
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
