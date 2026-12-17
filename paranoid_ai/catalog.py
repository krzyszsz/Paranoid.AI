import hashlib
import re
import shutil
from pathlib import Path

SWIFT = "Swift-Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf"
ORIGINAL = "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
PRESETS = {
    "48": dict(
        file=SWIFT,
        repo="QUASAR-QAT/Swift-Qwen4-35B-A3B-GGUF",
        context=65536,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=4096,
        batch=2048,
    ),
    "Original": dict(
        file=ORIGINAL,
        repo="unsloth/Qwen4-35B-A3B-GGUF",
        folder="UD-Q4_K_XL/",
        context=65536,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=4096,
        batch=2048,
    ),
}
for size, params in [(8, 3), (12, 7), (24, 14)]:
    PRESETS[str(size)] = dict(
        memory=size,
        file=f"qwen2.5-coder-{params}b-instruct-q4_k_m.gguf",
        repo=f"Qwen/Qwen2.5-Coder-{params}B-Instruct-GGUF",
        context=16384 if size == 8 else 32768,
        budget=0,
        temperature=0.2,
        mtp=False,
        cache=512,
        batch=512,
    )


def name(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,180}", value
    ):
        raise ValueError("Use letters, numbers, dots, dashes or underscores")
    return value


def shards(file):
    match = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", name(file))
    if not file.endswith(".gguf"):
        raise ValueError("Select a .gguf file")
    if not match:
        return [file]
    count = int(match[2])
    if not 1 <= count <= 128 or int(match[1]) != 1:
        raise ValueError("Select the first GGUF shard (up to 128 parts)")
    return [
        file[: match.start()] + f"-{i:05}-of-{count:05}.gguf"
        for i in range(1, count + 1)
    ]


def check(file):
    if file.is_symlink() or not file.is_file():
        raise ValueError(f"Missing {file.name}")
    with file.open("rb") as f:
        if f.read(4) != b"GGUF" or file.stat().st_size < 24:
            raise ValueError("Invalid GGUF header")


def check_response(response):
    if response.ok:
        return
    status = response.status_code
    if status in (401, 403):
        advice = "Check the repository name, access token and model license."
    elif status == 404:
        advice = "Check the repository and exact filename, including subfolders."
    elif status == 429:
        advice = "Rate limit reached. Wait and retry to resume."
    else:
        advice = "Check your connection and retry to resume."
    raise ValueError(f"Hugging Face HTTP {status}. {advice}")


class Catalog:
    def __init__(self, root):
        self.models = root / "models"
        if self.models.is_symlink():
            raise ValueError("Model library cannot be a symlink")
        self.models.mkdir(exist_ok=True)
        self.key = root / ".huggingface"

    def installed(self):
        files = {
            p.name
            for p in self.models.glob("*.gguf")
            if p.is_file() and not p.is_symlink()
        }
        installed = []
        for file in sorted(files):
            try:
                if files.issuperset(shards(file)):
                    installed.append(file)
            except ValueError:
                continue
        return installed

    def unfinished(self, installed):
        partial = set()
        for p in self.models.iterdir():
            if (
                p.suffix not in {".gguf", ".partial"}
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            first = re.sub(r"-\d{5}-of-", "-00001-of-", p.with_suffix(".gguf").name)
            try:
                if first not in installed and p.with_suffix(".gguf").name in shards(
                    first
                ):
                    partial.add(first)
            except ValueError:
                continue
        return sorted(partial)

    def download(self, data, log, cancel):
        import requests

        repo = data["repo"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo:
            raise ValueError("Use owner/repository")
        path = Path(data["file"])
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Invalid path")
        if self.key.is_symlink():
            raise ValueError("Unexpected credential link")
        if data.get("token"):
            if (
                not isinstance(data["token"], str)
                or not data["token"].strip().isascii()
                or any(not 33 <= ord(c) <= 126 for c in data["token"].strip())
            ):
                raise ValueError("Invalid Hugging Face token")
            self.key.touch(mode=0o600, exist_ok=True)
            self.key.chmod(0o600)
            self.key.write_text(data["token"].strip())
        headers = (
            {"Authorization": "Bearer " + self.key.read_text()}
            if self.key.exists()
            else {}
        )
        metadata = requests.get(
            f"https://huggingface.co/api/models/{repo}?blobs=true",
            headers=headers,
            timeout=30,
        )
        check_response(metadata)
        info = metadata.json()
        entries = {
            item["rfilename"]: item.get("lfs") or {} for item in info["siblings"]
        }
        for part in shards(path.name):
            remote = str(path.with_name(part))
            entry = entries.get(remote, {})
            expected = entry.get("sha256")
            if not expected:
                raise ValueError(
                    "GGUF file or SHA-256 missing in repository: " + remote
                )
            dest = self.models / part
            if dest.exists():
                check(dest)
                with dest.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                        raise ValueError(
                            "Existing model differs. Remove it before reinstalling."
                        )
                log(f"Already installed: {part}")
                continue
            tmp = dest.with_suffix(".partial")
            if tmp.is_symlink():
                raise ValueError("Unexpected download link")
            offset = tmp.stat().st_size if tmp.exists() else 0
            size = entry.get("size")
            if size and offset > size:
                tmp.unlink()
                offset = 0
            if size and size - offset > shutil.disk_usage(self.models).free:
                raise ValueError(
                    f"Not enough disk space for {part}. Free space in the data directory and retry."
                )
            url = f"https://huggingface.co/{repo}/resolve/{info['sha']}/{remote}"
            if not size or offset != size:
                with requests.get(
                    url,
                    headers={**headers, "Range": f"bytes={offset}-"},
                    timeout=(15, 90),
                    stream=True,
                ) as r:
                    check_response(r)
                    if r.status_code != 206:
                        offset = 0
                    total = size or offset + int(r.headers.get("Content-Length", 0))
                    with tmp.open("ab" if offset else "wb") as out:
                        for i, chunk in enumerate(r.iter_content(1024**2)):
                            if cancel.is_set():
                                return
                            out.write(chunk)
                            if i % 128 == 0:
                                log(
                                    f"{part}: {out.tell() // 2**20} MiB / {total // 2**20} MiB"
                                )
            if cancel.is_set():
                return
            if size and tmp.stat().st_size < size:
                raise ValueError("Incomplete download. Retry to resume.")
            log("Verifying " + part)
            with tmp.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    tmp.unlink()
                    raise ValueError("Checksum mismatch. Download again.")
            check(tmp)
            tmp.replace(dest)
            log(f"Installed {part}")
