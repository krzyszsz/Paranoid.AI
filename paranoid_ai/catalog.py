import hashlib
import re
from pathlib import Path

from .hub_token import HubAccessError, HubToken
from .transfers import InvalidRange, Transfer, receive

SWIFT = "Swift-Qwen4-35B-A3B-QUASAR-Q4_K_XL-00001-of-00002.gguf"
ORIGINAL = "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
HYBRID = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
HERETIC = "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-Q4_K_XL-00001-of-00002.gguf"
GEMMA = "gemma-4-31B-it-qat-UD-Q4_K_XL.gguf"
E4B = "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"
GLIMMER = "Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf"
QWEN38 = "Qwen3.8-27B-UD-Q4_K_XL.gguf"
NANO = "NemoChonk-Nano-95B-A7B-Preview-UD-Q2_K_XL.gguf"
DRAFT_FILES = {
    GEMMA: "MTP/mtp-gemma-4-31B-it-Q4_0.gguf",
    E4B: "MTP/mtp-gemma-4-E4B-it-Q4_0.gguf",
    GLIMMER: "dflash-Muse-Glimmer-1.5-30B-INT4-Q4_K.gguf",
}
HEAD_OWNERS = {Path(path).name: model for model, path in DRAFT_FILES.items()}
MISSING_ADAPTER = "Missing vision adapter. Use Internet for the first image task with this model, then return to offline mode."

# GPU targets, not Docker RAM limits. All three use the same two files.
# CUDA caches experts in VRAM; Vulkan keeps the first N layers' experts on CPU.
HYBRID_TIERS = {
    8: dict(cache_mib=3072, cpu_moe=36, drafts=1),
    12: dict(cache_mib=5120, cpu_moe=28, drafts=1),
    16: dict(cache_mib=8704, cpu_moe=20, drafts=2),
}

PRESETS = {
    "48": dict(
        label="Swift 35B",
        file=SWIFT,
        repo="QUASAR-QAT/Swift-Qwen4-35B-A3B-GGUF",
        context=262144,
        lazy=True,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=1024,
        batch=2048,
    ),
    "Original": dict(
        label="Original 35B",
        file=ORIGINAL,
        repo="unsloth/Qwen4-35B-A3B-GGUF",
        folder="UD-Q4_K_XL/",
        context=262144,
        lazy=True,
        budget=4096,
        mtp=True,
        temperature=1,
        cache=1024,
        batch=512,
    ),
}
PRESETS.update(
    {
        "Heretic": dict(
            PRESETS["48"],
            label="Heretic v3 35B",
            file=HERETIC,
            batch=512,
            isolated=True,
            repo="OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF",
        ),
        "Gemma": dict(
            label="Gemma 4 31B QAT",
            memory=40,
            file=GEMMA,
            repo="unsloth/gemma-4-31B-it-qat-GGUF",
            context=262144,
            budget=4096,
            mtp=True,
            temperature=1,
            top_k=64,
            cache=1024,
            batch=512,
        ),
        "24": dict(
            PRESETS["48"],
            label="Swift 35B Q3 · SSD",
            memory=24,
            file=SWIFT.replace("Q4_K_XL", "Q3_K_XL"),
            lazy=True,
            context=98304,
            budget=2048,
            cache=256,
            batch=256,
        ),
        "Glimmer": dict(
            label="Muse Glimmer 1.5 30B",
            memory=40,
            file=GLIMMER,
            repo="meta-models/Muse-Glimmer-1.5-30B-GGUF",
            context=1048576,
            budget=4096,
            mtp=False,
            dflash=True,
            temperature=1,
            top_p=0.95,
            top_k=64,
            cache=1024,
            batch=256,
        ),
        "Qwen38": dict(
            label="Qwen3.8 27B",
            memory=40,
            file=QWEN38,
            repo="unsloth/Qwen3.8-27B-GGUF",
            context=262144,
            budget=8192,
            mtp=True,
            temperature=1,
            cache=1024,
            batch=512,
        ),
        "Nano": dict(
            label="Mistral 5 Nano Preview 95B Q2",
            memory=48,
            file=NANO,
            repo="unsloth/NemoChonk-Nano-95B-A7B-Preview-GGUF",
            context=524288,
            budget=8192,
            mtp=False,
            temperature=1,
            top_p=1,
            top_k=0,
            cache=256,
            batch=256,
        ),
    }
)
for vram in HYBRID_TIERS:
    PRESETS[str(vram)] = dict(
        PRESETS["Original"],
        label="Qwen4 35B",
        file=HYBRID,
        folder="UD-IQ4_XS/",
        vram=vram,
        memory=28,
        lazy=True,
        context=114688 if vram == 8 else 131072,
        budget=2048,
        cache=512,
        batch=256,
    )

PRESETS["ultra-small-simple"] = dict(
    PRESETS["Gemma"],
    label="Gemma 4 E4B · Simple tasks",
    memory=8,
    file=E4B,
    repo="unsloth/gemma-4-E4B-it-qat-GGUF",
    context=131072,
    budget=1024,
    top_p=0.95,
    cache=256,
    batch=256,
)


def image_context(file, context):
    # Keep the full text window for text jobs. Projectors take additional
    # memory on shared-memory devices; the hybrid tiers put them on CPU.
    limits = {
        E4B: 65536,
        NANO: 65536,
        SWIFT: 196608,
        ORIGINAL: 196608,
        HERETIC: 196608,
        PRESETS["24"]["file"]: 49152,
    }
    return min(context, limits.get(file, context))


def generation_limit(context):
    # Intermediate windows can still allow 64K for file delivery while
    # reserving at least one third for input. Count the real prompt at runtime.
    if 98304 <= context < 131072:
        return 65536
    return min(131072, context // 2)


def cache_type(file):
    # K and V use matching precision. Do not assume custom GGUF architectures
    # support quantized attention or apply it to external servers.
    return "q8_0" if any(p["file"] == file for p in PRESETS.values()) else "f16"


def min_p(file):
    return 0.005 if file == NANO else 0.0


def drafts(data):
    if data.get("dflash"):
        return 15
    if data["file"] == QWEN38:
        return 2
    return HYBRID_TIERS.get(data.get("vram"), {}).get("drafts", 3)


def projector(file):
    """A repository-local filename can refer to incompatible weights."""
    profile = next((p for p in PRESETS.values() if p["file"] == file), None)
    if not profile:
        raise ValueError(
            "This local model has no configured vision adapter. Choose a vision preset or remove the image."
        )
    remote = {
        PRESETS["48"]["repo"]: "mmproj-Swift-Qwen4-35B-A3B-Q8_0.gguf",
        PRESETS["Heretic"]["repo"]: "mmproj-Qwen4-35B-A3B-BF16.gguf",
        PRESETS["Glimmer"]["repo"]: "mmproj-Muse-Glimmer-1.5-30B-INT4.gguf",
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
    """Local files that make up one library entry, including any draft model."""
    parts = shards(file)
    if file in DRAFT_FILES:
        parts.append(Path(DRAFT_FILES[file]).name)
    return parts


def check(file):
    if file.is_symlink() or not file.is_file():
        raise ValueError(f"Missing {file.name}")
    with file.open("rb") as f:
        if f.read(4) != b"GGUF" or file.stat().st_size < 24:
            raise ValueError("Invalid GGUF header")


def checksum(path, cancel, transfer=None):
    """Long GGUF verification is interruptible without losing the partial file."""
    digest = hashlib.sha256()
    transfer = transfer or Transfer(path.name)
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024**2):
            if not transfer.ready(cancel):
                return None
            digest.update(chunk)
            transfer.update(received=stream.tell())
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
                raise ValueError(MISSING_ADAPTER)
            log("Downloading the vision adapter for this model")
            self.download(dict(repo=repo, file=remote), log, cancel, alias=alias)
        if not cancel.is_set():
            check(path)
        return alias

    def required_download(self, data, saved=None):
        file = data.get("file")
        if data.get("external") or not file:
            return None
        vision = (
            bool(data.get("images")) and not (self.models / projector(file)[2]).exists()
        )
        if vision and not data.get("internet"):
            raise ValueError(MISSING_ADAPTER)
        if not vision and file in self.installed():
            return None
        # Never choose a remote repository from arbitrary task parameters.
        preset = next((p for p in PRESETS.values() if p["file"] == file), None)
        if not preset and saved:
            preset = next(
                (
                    p
                    for p in saved().values()
                    if p["file"] == file
                    and p.get("repo")
                    and p["repo"] == data.get("repo")
                    and p.get("folder", "") == data.get("folder", "")
                ),
                None,
            )
        if not preset:
            raise ValueError(
                f"Missing {file}. Install the selected model in Manage models."
            )
        remote = preset.get("folder", "") + file
        if Path(remote).name != file:
            raise ValueError("Invalid model folder. Use Manage models.")
        source = dict(repo=preset["repo"], file=remote)
        if vision:
            source["vision"] = True
        return source

    def download(self, data, log, cancel, *, alias=None, transfer=None):
        import requests

        repo = data["repo"]
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or ".." in repo:
            raise ValueError("Use owner/repository")
        path = Path(data["file"])
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("Invalid path")
        if path.name in HEAD_OWNERS:
            raise ValueError(
                "Choose the main model. Its draft model downloads automatically."
            )
        parts = [
            (
                DRAFT_FILES[path.name]
                if part in HEAD_OWNERS
                else str(path.with_name(part)),
                alias or part,
            )
            for part in model_files(path.name)
        ]
        if data.get("vision") is True:
            owner, remote, target = projector(path.name)
            if repo != owner:
                raise ValueError("Choose the preset repository for the vision adapter.")
            if path.name in self.installed():
                parts.clear()
            parts.append((remote, target))
        transfer = transfer or Transfer(path.name)
        if not transfer.ready(cancel):
            return
        token = self.token.verified(data.get("token"))
        headers = {"Authorization": "Bearer " + token} if token else {}
        try:
            metadata = requests.get(
                f"https://huggingface.co/api/models/{repo}?blobs=true",
                headers=headers,
                timeout=30,
            )
        except requests.RequestException:
            raise ValueError(
                "Cannot reach Hugging Face. Check your connection and retry."
            ) from None
        check_response(metadata, self.token)
        try:
            info = metadata.json()
            revision = info["sha"]
            entries = {
                item["rfilename"]: item.get("lfs") or {} for item in info["siblings"]
            }
        except (ValueError, KeyError, TypeError):
            raise ValueError(
                "Incomplete model metadata from Hugging Face. Retry later."
            ) from None
        for number, (remote, local) in enumerate(parts, 1):
            if not transfer.ready(cancel):
                return
            part = Path(remote).name
            entry = entries.get(remote, {})
            expected = entry.get("sha256")
            if not expected:
                raise ValueError(
                    "GGUF file or SHA-256 missing in repository: " + remote
                )
            dest = self.models / local
            size = entry.get("size") or 0
            transfer.update(
                file=part,
                part=number,
                parts=len(parts),
                total=size,
                received=0,
                phase="Verifying",
            )
            if dest.is_symlink():
                raise ValueError("Unexpected model link")
            if dest.exists():
                check(dest)
                actual = checksum(dest, cancel, transfer)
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
            url = f"https://huggingface.co/{repo}/resolve/{revision}/{remote}"
            log(f"Downloading {part} ({number}/{len(parts)})")
            for attempt in range(2):
                try:
                    receive(
                        url,
                        headers,
                        lambda r: check_response(r, self.token),
                        tmp,
                        size,
                        transfer,
                        cancel,
                        log,
                    )
                    if not transfer.ready(cancel):
                        return
                    log("Verifying " + part)
                    transfer.update(phase="Verifying", received=0)
                    actual = checksum(tmp, cancel, transfer)
                    if actual is None or not transfer.ready(cancel):
                        return
                    if actual == expected:
                        break
                    failure = "Checksum mismatch."
                except InvalidRange:
                    failure = "Invalid download range."
                tmp.unlink(missing_ok=True)
                if attempt:
                    raise ValueError(failure + " Download again.")
                log(failure + " Restarting this part from zero.")
            check(tmp)
            tmp.replace(dest)
            log(f"Installed {part}")
        if token and data.get("token"):
            self.token.save(token)
