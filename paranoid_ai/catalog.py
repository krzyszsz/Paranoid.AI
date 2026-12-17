import hashlib
import re
import shutil
from pathlib import Path

from .hub_token import HubAccessError, HubToken

SWIFT = "Swift-Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf"
ORIGINAL = "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
HERETIC = "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf"
GEMMA = "gemma-4-31B-it-qat-UD-Q4_K_XL.gguf"
MTP_HEADS = {GEMMA: "MTP/mtp-gemma-4-31B-it-Q4_0.gguf"}
HEAD_OWNERS = {Path(path).name: model for model, path in MTP_HEADS.items()}
PRESETS = {
    "48": dict(
        label="Swift 35B",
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
        label="Original 35B",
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
PRESETS.update(
    {
        "Heretic": dict(
            PRESETS["48"],
            label="Heretic v3 35B",
            file=HERETIC,
            isolated=True,
            repo="OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF",
        ),
        "Gemma": dict(
            label="Gemma 4 31B QAT",
            memory=40,
            file=GEMMA,
            repo="unsloth/gemma-4-31B-it-qat-GGUF",
            context=65536,
            budget=4096,
            mtp=True,
            temperature=1,
            top_k=64,
            cache=2048,
            batch=512,
        ),
        "24": dict(
            PRESETS["48"],
            label="Swift 35B Q3 · SSD",
            memory=24,
            file=SWIFT.replace("Q4_K_XL", "Q3_K_XL"),
            lazy=True,
            context=32768,
            budget=2048,
            cache=512,
            batch=256,
        ),
        "12": dict(
            label="Qwen3.5 9B",
            memory=12,
            file="Qwen3.5-9B-UD-Q4_K_XL.gguf",
            repo="unsloth/Qwen3.5-9B-GGUF",
            context=32768,
            budget=2048,
            mtp=False,
            temperature=0.6,
            cache=512,
            batch=512,
        ),
        "8": dict(
            label="Coder 3B",
            memory=8,
            file="qwen2.5-coder-3b-instruct-q4_k_m.gguf",
            repo="Qwen/Qwen2.5-Coder-3B-Instruct-GGUF",
            context=16384,
            budget=0,
            temperature=0.2,
            mtp=False,
            cache=512,
            batch=512,
        ),
    }
)


def projector(file):
    """A repository-local filename can refer to incompatible weights."""
    profile = next((p for p in PRESETS.values() if p["file"] == file), None)
    if not profile or file == PRESETS["8"]["file"]:
        raise ValueError(
            "This local model has no configured vision adapter. Choose a vision preset or remove the image."
        )
    remote = {
        PRESETS["48"]["repo"]: "mmproj-Swift-Qwen4-35B-A3B-Q8_0.gguf",
        PRESETS["Heretic"]["repo"]: "mmproj-Qwen4-35B-A3B-BF16.gguf",
    }.get(profile["repo"], "mmproj-F16.gguf")
    alias = (
        "mmproj-" + hashlib.sha256(profile["repo"].encode()).hexdigest()[:16] + ".gguf"
    )
    return profile["repo"], remote, alias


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


def model_files(file):
    """Local files that make up one library entry, including a separate MTP head."""
    parts = shards(file)
    if file in MTP_HEADS:
        parts.append(Path(MTP_HEADS[file]).name)
    return parts


def check(file):
    if file.is_symlink() or not file.is_file():
        raise ValueError(f"Missing {file.name}")
    with file.open("rb") as f:
        if f.read(4) != b"GGUF" or file.stat().st_size < 24:
            raise ValueError("Invalid GGUF header")


def checksum(path, cancel):
    """Long GGUF verification is interruptible without losing the partial file."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024**2):
            if cancel.is_set():
                return None
            digest.update(chunk)
    return digest.hexdigest()


def check_response(response, credentials):
    if response.ok:
        return
    status = response.status_code
    if status == 401:
        raise HubAccessError(
            "Hugging Face HTTP 401. Check the repository name.",
            credentials.instructions,
        )
    elif status == 403:
        raise HubAccessError(
            "Hugging Face HTTP 403. Request access or accept the model license first.",
            credentials.instructions,
        )
    elif status == 404:
        advice = "Check the repository and exact filename, including subfolders."
    elif status == 429:
        advice = "Rate limit reached. Wait and retry, or paste a read token in Manage models."
    else:
        advice = "Check your connection and retry to resume."
    raise ValueError(f"Hugging Face HTTP {status}. {advice}")


class Catalog:
    def __init__(self, root, host=None):
        self.models = root / "models"
        if self.models.is_symlink():
            raise ValueError("Model library cannot be a symlink")
        self.models.mkdir(exist_ok=True)
        self.token = HubToken(root, host)

    def installed(self):
        files = {
            p.name
            for p in self.models.glob("*.gguf")
            if p.is_file() and not p.is_symlink() and not p.name.startswith("mmproj-")
        }
        installed = []
        for file in sorted(files):
            try:
                if file not in HEAD_OWNERS and files.issuperset(model_files(file)):
                    installed.append(file)
            except ValueError:
                continue
        return installed

    def unfinished(self, installed):
        partial = set()
        for p in self.models.iterdir():
            if (
                p.suffix not in {".gguf", ".partial"}
                or p.name.startswith("mmproj-")
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            first = re.sub(r"-\d{5}-of-", "-00001-of-", p.with_suffix(".gguf").name)
            first = HEAD_OWNERS.get(first, first)
            try:
                if first not in installed and p.with_suffix(
                    ".gguf"
                ).name in model_files(first):
                    partial.add(first)
            except ValueError:
                continue
        return sorted(partial)

    def ensure_projector(self, file, allow_download, log, cancel):
        repo, remote, alias = projector(file)
        path = self.models / alias
        if not path.exists():
            if not allow_download:
                raise ValueError(
                    "Missing vision adapter. Use Internet for the first image task with this model, then return to offline mode."
                )
            log("Downloading the vision adapter for this model")
            self.download(dict(repo=repo, file=remote), log, cancel, alias=alias)
        if not cancel.is_set():
            check(path)
        return alias

    def download(self, data, log, cancel, *, alias=None):
        import requests

        repo = data["repo"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo:
            raise ValueError("Use owner/repository")
        path = Path(data["file"])
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Invalid path")
        if path.name in HEAD_OWNERS:
            raise ValueError(
                "Choose the main model. Its MTP head downloads automatically."
            )
        parts = model_files(path.name)
        token = self.token.verified(data.get("token"))
        headers = {"Authorization": "Bearer " + token} if token else {}
        metadata = requests.get(
            f"https://huggingface.co/api/models/{repo}?blobs=true",
            headers=headers,
            timeout=30,
        )
        check_response(metadata, self.token)
        info = metadata.json()
        entries = {
            item["rfilename"]: item.get("lfs") or {} for item in info["siblings"]
        }
        for part in parts:
            remote = (
                MTP_HEADS[path.name]
                if part in HEAD_OWNERS
                else str(path.with_name(part))
            )
            entry = entries.get(remote, {})
            expected = entry.get("sha256")
            if not expected:
                raise ValueError(
                    "GGUF file or SHA-256 missing in repository: " + remote
                )
            dest = self.models / (alias or part)
            if dest.is_symlink():
                raise ValueError("Unexpected model link")
            if dest.exists():
                check(dest)
                actual = checksum(dest, cancel)
                if actual is None:
                    return
                if actual != expected:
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
                    check_response(r, self.token)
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
            actual = checksum(tmp, cancel)
            if actual is None or cancel.is_set():
                return
            if actual != expected:
                tmp.unlink()
                raise ValueError("Checksum mismatch. Download again.")
            check(tmp)
            tmp.replace(dest)
            log(f"Installed {part}")
        if token and data.get("token"):
            self.token.save(token)
