"""Only trusted, fixed Docker options cross the controller boundary."""

import json
import os
import re
import secrets
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from feedback_agent.config import derive_critical_reasoning_budget
from feedback_agent.skills import skill_allowlist

from .catalog import (
    DRAFT_FILES,
    HEAD_OWNERS,
    cache_type,
    drafts,
    effort_args,
    generation_limit,
    thinking_choice,
    thinking_level,
    min_p,
    preset_for,
    Catalog,
    check,
    name,
    shards,
)

MODEL = "paranoid-ai-inference"
WORKER = "paranoid-ai-task"
NETWORK = "paranoid-ai-local"
TOOL_MODES = ("direct-tools", "harness")
MODES = ("direct", *TOOL_MODES)
HARDEN = [
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--security-opt=label=disable",
    "--pids-limit=512",
    "--init",
    "-e",
    "HOME=/tmp",
]
LABEL = "paranoid-ai.managed=1"


def task_label(data):
    if "_task_id" not in data:
        return []
    return ["--label", "paranoid-ai.task=" + name(data["_task_id"])]


def docker(*args, required=True):
    try:
        proc = subprocess.run(
            ["docker", *args], capture_output=True, text=True, timeout=60
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"Docker {args[0]} timed out. Check the Docker daemon and available memory."
        ) from None
    if required and proc.returncode:
        raise RuntimeError(proc.stderr.strip()[:1500])
    return proc.stdout.strip() if not proc.returncode else ""


class CleanupError(RuntimeError):
    """A managed container may still be running."""


class PartialResult(RuntimeError):
    """An incomplete result, distinct from a worker failure."""


def stop(container, *, graceful=False):
    try:
        managed = docker(
            "inspect",
            "-f",
            '{{index .Config.Labels "paranoid-ai.managed"}}',
            container,
        )
        if managed != "1":
            raise CleanupError(f"Refusing to remove unmanaged container {container}")
        if graceful:
            # A failed graceful stop still needs the owned-ID removal below.
            docker("stop", "--time", "5", container, required=False)
        docker("rm", "-f", container)
    except CleanupError:
        raise
    except RuntimeError:
        # A concurrent teardown may have won the race. Never interpret a
        # failed Docker command as proof that the container is gone.
        if docker("ps", "-aq", "--filter", "id=" + container):
            raise


def create_container(name, *args):
    """A host restart can leave our fixed names attached to exited containers."""
    command = ("create", "--name", name, "--label", LABEL, *args)
    try:
        return docker(*command)
    except RuntimeError:
        previous = docker(
            "container",
            "inspect",
            "-f",
            '{{.Id}} {{.State.Status}} {{index .Config.Labels "paranoid-ai.managed"}}',
            name,
            required=False,
        ).split()
        if len(previous) != 3 or previous[1:] != ["exited", "1"]:
            raise
        # Use the inspected ID and never force removal if it was restarted.
        docker("rm", previous[0])
        return docker(*command)


def integer(data, key, low, high):
    value = data[key]
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{key} must be an integer between {low} and {high}")
    return value


def retry_limit(data, key, minimum=1):
    # configure has already filled in defaults. Explicit null is different
    # from an omitted field (default) and from zero (no extra rounds).
    return None if data[key] is None else integer(data, key, minimum, 1000000)


TUNING_FIELDS = frozenset(
    {
        "context",
        "thinking",
        "temperature",
        "budget",
        "critical",
        "top_k",
        "top_p",
        "mtp",
        "dflash",
        "vram",
        "lazy",
        "layers",
        "memory",
        "batch",
        "cache",
        "skills",
        "analysis_attempts",
        "requirements_attempts",
        "plan_attempts",
        "request_attempts",
        "compaction_retries",
        "repeat_limit",
        "repairs",
        "retries",
        "pushbacks",
        "compromises",
        "final_reviews",
        "tool_limit",
        "deadline_minutes",
        "request_minutes",
    }
)
MODEL_FIELDS = TUNING_FIELDS | {"file", "repo", "folder"}


def model_settings(data):
    """The only fields shared by presets, the worker and a terminal handoff."""
    if not isinstance(data, dict):
        raise ValueError("Expected model settings")
    settings = {"top_k": 20, "retries": 1}
    settings.update({k: data[k] for k in MODEL_FIELDS if k in data})
    shards(settings["file"])
    if not isinstance(settings.get("repo", ""), str) or not isinstance(
        settings.get("folder", ""), str
    ):
        raise ValueError("Invalid model source")
    if settings["file"] in HEAD_OWNERS:
        raise ValueError("Choose the main model, not its draft model.")
    profile = preset_for(settings["file"])
    if "vram" in settings:
        vram = settings["vram"]
        if type(vram) is not int or not preset_for(settings["file"], vram).get("placement"):
            raise ValueError("Choose a supported GPU memory tier for this model.")
    if type(settings.get("dflash", False)) is not bool:
        raise ValueError("Expected a boolean for DFlash.")
    if settings.get("dflash") and not profile.get("dflash"):
        raise ValueError("DFlash requires a preset with a compatible draft model.")
    if settings.get("mtp") and profile.get("mtp") is False:
        raise ValueError("This preset does not support native MTP.")
    if type(settings.get("lazy", False)) is not bool:
        raise ValueError("Expected a boolean for on-demand loading")
    if choice := thinking_choice(settings):
        settings["thinking"] = choice
    integer(settings, "batch", 32, 2048)
    integer(settings, "cache", 0, 8192)
    integer({"layers": 999, **settings}, "layers", 0, 999)
    integer({"memory": 48, **settings}, "memory", 4, 48)
    configure(
        {
            **settings,
            "mode": "harness",
            "project": "settings",
            "prompt": "validate",
            "access": True,
            "internet": True,
        },
        "",
    )
    return settings


def tuning_defaults():
    return {
        "critical": 0,
        "top_k": 20,
        "analysis_attempts": 2,
        "requirements_attempts": 2,
        "plan_attempts": 2,
        "request_attempts": 2,
        "compaction_retries": 1,
        "repeat_limit": 2,
        "retries": 1,
        "layers": 999,
        "repairs": 7,
        "final_reviews": 1,
        "pushbacks": 3,
        "compromises": 4,
        "tool_limit": 12,
    }


def editor_settings(data):
    settings = model_settings(data)
    return {
        **tuning_defaults(), "top_p": 0.95, "lazy": False, **settings,
        "memory": min(settings.get("memory", 46), 46),
    }


def configure(data, endpoint):
    data = {**tuning_defaults(), **data}
    if "external_api" in data:
        # Local loading and thinking settings must not constrain a remote backend.
        data.update(budget=0, critical=0, top_k=0)
    if data.get("external"):
        data.update(file="server", mtp=False)
    context = integer(data, "context", 8192, 1048576)
    for key in ("deadline_minutes", "request_minutes"):
        if data.get(key) is not None:
            integer(data, key, 1, 10000000)
    budget = integer(data, "budget", 0, context - 2049)
    limit = generation_limit(context) if not data.get("external") else min(context // 2, 131072)
    maximum = min(context - 1024, max(limit, budget + 1024))
    critical = integer(data, "critical", 0, maximum - 1) or derive_critical_reasoning_budget(budget, maximum)
    if critical < budget:
        raise ValueError(
            "Critical budget cannot be smaller than normal thinking budget"
        )
    if critical and not budget:
        raise ValueError(
            "Set normal thinking tokens above zero before setting a critical budget"
        )
    if not data.get("external") and thinking_level(data) == "off":
        budget = critical = 0
        maximum = limit
    if data["pushbacks"] == data["compromises"] == 0:
        raise ValueError("Keep at least one step review")
    prompt = data["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Enter a prompt")
    if data["mode"] not in MODES:
        raise ValueError("Unknown mode")
    tool_limit = retry_limit(data, "tool_limit")
    for key in ("internet", "access", "mtp"):
        if type(data[key]) is not bool:
            raise ValueError(f"Expected boolean {key}")
    temperature = data["temperature"]
    top_p = data.get("top_p", 0.95)
    if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
        raise ValueError("Temperature must be between 0 and 2")
    if type(top_p) not in (int, float) or not 0 < top_p <= 1:
        raise ValueError("Top P must be greater than 0 and at most 1")
    # Direct reads the submitted text and image bytes, not files. Only the
    # controller needs network access to install a missing vision adapter.
    tools = data["mode"] in TOOL_MODES
    return dict(
        mode=data["mode"],
        internet=data["internet"] and (tools or bool(data.get("external"))),
        tool_limit=tool_limit,
        access=data["access"] and tools,
        config=dict(
            skills=skill_allowlist(data.get("skills")),
            project_design=dict(title=name(data["project"]), prompt=prompt),
            implementation_model=dict(
                name=data["file"],
                model="local-gguf",
                base_url=endpoint,
                context_window=context,
                max_tokens=maximum,
                temperature=temperature,
                top_k=integer(data, "top_k", 0, 500),
                top_p=top_p,
                min_p=None if data.get("external") else min_p(data["file"]),
                retry_attempts=retry_limit(data, "request_attempts"),
                request_timeout_seconds=(data.get("request_minutes") or 0) * 60,
                reasoning_budget_tokens=budget,
                critical_reasoning_budget_tokens=critical,
                send_reasoning_budget=bool(budget),
            ),
            runtime=dict(
                workspace="/project",
                color_transcript=False,
                print_transcript=True,
                live_turn_max_chars=0,
                max_command_timeout_seconds=0,
            ),
            loop=dict(max_approach_reattempts=retry_limit(data, "retries")),
            phases=dict(
                analysis=dict(max_iterations=retry_limit(data, "analysis_attempts")),
                requirements_refinement=dict(max_iterations=retry_limit(data, "requirements_attempts")),
                plan_validation=dict(max_iterations=retry_limit(data, "plan_attempts")),
                implementation=dict(max_iterations=retry_limit(data, "repairs")),
            ),
            context_compaction=dict(model_repair_attempts=retry_limit(data, "compaction_retries", 0)),
            resolution_policy=dict(max_same_error_repeats=retry_limit(data, "repeat_limit")),
            review_policy=dict(
                hard_pushback_iterations=retry_limit(data, "pushbacks", 0),
                compromise_iterations=retry_limit(data, "compromises", 0),
                final_review_iterations=retry_limit(data, "final_reviews", 0),
            ),
            git_policy=dict(enabled=False),
        ),
    )


class Engine(Protocol):
    endpoint: str

    def start(self, data, log, cancel) -> None: ...


class External:
    """An explicit connection belongs to one request, never a saved GGUF preset."""

    def __init__(self, data, default):
        if not data.get("internet"):
            raise ValueError("External inference requires Internet access. Choose a local model for offline tasks.")
        self.headers = None
        if "external_api" not in data:
            if not default:
                raise ValueError("External engine is not configured. Enter the API base URL and model ID.")
            self.endpoint = default.rstrip("/")
            return
        api = data["external_api"]
        if not isinstance(api, dict) or api.keys() - {"base_url", "model", "api_key", "header"}:
            raise ValueError("Use base_url, model, and optionally api_key and header in external_api.")
        if not all(isinstance(value, str) for value in api.values()):
            raise ValueError("External API settings must be text.")
        base = api.get("base_url", "").strip().rstrip("/")
        try:
            url = urlsplit(base)
            if (
                url.scheme not in ("https", "http") or not url.hostname
                or url.port == 0 or url.username is not None
                or any(c in base for c in "?#\\") or not base.isascii()
                or not base.isprintable() or " " in base or len(base) > 2048
            ):
                raise ValueError
        except ValueError:
            raise ValueError("Enter an HTTP(S) API base URL without credentials, query or fragment, e.g. https://server/v1.") from None
        self.endpoint = base.removesuffix("/chat/completions")
        self.model = api.get("model", "").strip()
        if not self.model or not self.model.isprintable() or len(self.model) > 256:
            raise ValueError("Enter the external model ID (up to 256 characters).")
        header = api.get("header") or "Authorization"
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", header) or header.lower() in {
            "host", "content-length", "transfer-encoding", "connection", "content-type",
            "cookie", "proxy-authorization", "upgrade", "expect", "trailer", "te",
        }:
            raise ValueError("Choose a valid authentication header, e.g. Authorization or X-API-Key.")
        key = api.get("api_key", "")
        if not key.isascii() or not key.isprintable() or key != key.strip() or len(key) > 8192:
            raise ValueError("The API key must be a single line without surrounding whitespace.")
        if key and header.lower() == "authorization" and not key.lower().startswith("bearer "):
            key = "Bearer " + key
        self.headers = {header: key} if key else {}

    def start(self, data, log, cancel):
        log("Using external inference")

    def prepare(self, job):
        if self.headers is None:
            return
        # Keep llama.cpp extensions out of generic Chat Completions requests.
        job["config"]["implementation_model"].update(
            name=self.model, model=self.model, top_k=None, min_p=None,
            repeat_penalty=None, presence_penalty=None,
        )
        job["api_headers"] = self.headers


def placement_args(data, device):
    preset = preset_for(data["file"], data.get("vram"))
    tier = preset.get("placement") if "vram" in data else None
    gpu = device != "cpu" and data.get("layers", 999) > 0
    cuda_cache = tier and gpu and device == "nvidia"
    precision = cache_type(data["file"])
    args = ["--cache-type-k", precision, "--cache-type-v", precision]
    if data.get("lazy"):
        # CUDA needs resident host experts. llama.cpp still mmaps the lazy
        # embedding table separately, even with --load-mode none.
        args += [
            "--load-mode",
            "none" if cuda_cache else "mmap",
            "--lazy-mode",
            "on",
            "--ctx-checkpoints",
            "2",
        ]
    if not tier:
        return args
    if preset.get("tensor_override"):
        args += ["--override-tensor", preset["tensor_override"]]
    if not gpu:
        return args
    args += ["--fit", "off"]
    if data.get("images"):
        args.append("--no-mmproj-offload")
    if cuda_cache:
        args += [
            "--cpu-moe",
            "--moe-cache-mib",
            str(tier["cache_mib"]),
            "--moe-cache-cpu-share",
            "0",
        ]
    else:
        args += ["--n-cpu-moe", str(tier["cpu_moe"])]
    return args


class Llama:
    endpoint = f"http://{MODEL}:8080/v1"

    def __init__(self, root, host, *, local_api_key=None):
        self.root, self.host = root, host
        self.local_api_key = local_api_key
        self.container = None

    def close(self):
        container = self.container
        if container:
            stop(container, graceful=True)
            self.container = None

    def start(self, data, log, cancel):
        if self.container:
            raise RuntimeError("The previous model has not unloaded yet.")
        if not self.local_api_key:
            return self._start(data, log, cancel)
        # The host launcher is unprivileged; the engine drops all capabilities
        # and may run under another UID. Only the file crosses the private
        # directory boundary. Remove the host copy even on failed startup.
        with tempfile.TemporaryDirectory(prefix="paranoid-inference-") as directory:
            key_file = Path(directory) / "key"
            key_file.write_text(self.local_api_key + "\n", encoding="ascii")
            key_file.chmod(0o444)
            self._start(data, log, cancel, key_file)

    def _start(self, data, log, cancel, key_file=None):
        for file in shards(data["file"]):
            check(self.root / "models" / file)
        device = os.getenv("PARANOID_DEVICE", "amd")
        node = os.getenv("PARANOID_RENDER_NODE", "/dev/dri/renderD128")
        if not re.fullmatch(r"/dev/dri/renderD[0-9]+", node):
            raise ValueError("PARANOID_RENDER_NODE must be a DRM render node")
        gpu = {
            "amd": [f"--device={node}"],
            "cpu": [],
            "nvidia": ["--gpus", "all"],
        }[device]
        image = os.getenv("PARANOID_ENGINE") or (
            "ghcr.io/ggml-org/llama.cpp:server-cuda"
            if device == "nvidia"
            else "paranoid-ai-engine"
        )
        args = [
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
            "--model",
            "/models/" + data["file"],
            "--ctx-size",
            str(data["context"]),
            "--parallel",
            "1",
            "--min-p",
            str(min_p(data["file"])),
            "--threads",
            "8",
            "--n-gpu-layers",
            "0"
            if device == "cpu"
            else str(integer({"layers": 999, **data}, "layers", 0, 999)),
            "--flash-attn",
            "on",
            "--ubatch-size",
            str(integer(data, "batch", 32, 2048)),
            "--batch-size",
            "2048",
            "--cache-ram",
            str(integer(data, "cache", 0, 8192)),
            "--cache-prompt",
            "--cache-idle-slots",
            "--jinja",
            "--no-context-shift",
            "--no-ui",
            "--no-agent",
        ]
        if data.get("images"):
            adapter = Catalog(self.root, self.host).ensure_projector(
                data["file"], data["internet"], log, cancel
            )
            if cancel.is_set():
                return
            args += ["--mmproj", "/models/" + adapter]
        args += placement_args(data, device)
        level = thinking_level(data)
        if level == "off":
            args += ["--reasoning", "off"]
        elif level or data["budget"]:
            args += ["--reasoning", "on", "--reasoning-format", "deepseek", *effort_args(level)]
        if data["mtp"] or data.get("dflash"):
            if data.get("dflash"):
                args += [
                    "--spec-type",
                    "draft-dflash",
                    "--spec-draft-n-max",
                    str(drafts(data)),
                    "--spec-draft-ngl",
                    "0" if device == "cpu" else str(data.get("layers", 999)),
                ]
            else:
                args += ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(drafts(data))]
            if data["file"] in DRAFT_FILES:
                head = Path(DRAFT_FILES[data["file"]]).name
                check(self.root / "models" / head)
                args += ["--model-draft", "/models/" + head]
        network = ["--network", NETWORK]
        if key_file:
            # Only the interactive terminal launcher can publish inference.
            network = [
                "--publish",
                "127.0.0.1::8080",
                "-v",
                f"{key_file}:/run/inference.key:ro",
            ]
            args += ["--api-key-file", "/run/inference.key"]
        limit = min(46, integer({"memory": 48, **data}, "memory", 4, 48))
        log("Loading " + data["file"])
        self.container = create_container(
            MODEL,
            *task_label(data),
            "--label",
            "agentic-feedback.model-server=1",
            *network,
            *HARDEN,
            *gpu,
            "--read-only",
            "--tmpfs",
            "/tmp:size=1g,exec",
            f"--memory={limit}g",
            f"--memory-swap={limit}g",
            "-v",
            f"{self.host}/models:/models:ro",
            image,
            *args,
        )
        if cancel.is_set():
            return
        docker("start", self.container)
        if key_file:
            port = docker("port", self.container, "8080/tcp").split(":")[-1]
            self.endpoint = f"http://127.0.0.1:{int(port)}/v1"
        for _ in range(240):
            if cancel.wait(1):
                return
            if self.healthy():
                return
            if docker("inspect", "-f", "{{.State.Running}}", MODEL) != "true":
                break
        logs = subprocess.run(
            ["docker", "logs", "--tail", "12", MODEL], capture_output=True, text=True
        )
        details = logs.stderr + logs.stdout
        if self.local_api_key:
            details = details.replace(self.local_api_key, "[redacted]")
        raise RuntimeError(
            "Model failed to start. Check GPU access, choose a smaller preset or reduce context. "
            "Try disabling speculative decoding (MTP or DFlash).\n"
            + details[-1200:]
        )

    def healthy(self):
        # A third-party server image need not contain a shell or curl.
        if os.getenv("PARANOID_DEVICE") == "nvidia" or os.getenv("PARANOID_ENGINE"):
            probe = (
                "run",
                "--rm",
                "--network",
                f"container:{self.container}",
                "--entrypoint",
                "curl",
                "paranoid-ai-worker",
            )
        else:
            probe = ("exec", self.container, "curl")
        return bool(
            docker(
                *probe,
                "-fs",
                "--max-time",
                "2",
                "http://127.0.0.1:8080/health",
                required=False,
            )
        )


class Runtime:
    def __init__(self, root):
        self.telemetry = None
        self.worker = None
        self.control_dir = None
        self.run_lock = threading.Lock()
        self.model_phase = "idle"
        self.cleanup_lock = threading.Lock()
        self.root = root
        mounts = json.loads(
            docker("inspect", "-f", "{{json .Mounts}}", os.environ["HOSTNAME"])
        )
        self.host = next(
            (m["Source"] for m in mounts if m["Destination"] == "/data"), None
        )
        if not self.host:
            raise RuntimeError(
                "Missing /data mount. Use the supplied Compose configuration."
            )
        self.local = Llama(root, self.host)
        self.external = os.getenv("PARANOID_ENDPOINT", "")
        if not docker("network", "inspect", NETWORK, required=False):
            docker("network", "create", "--internal", NETWORK)
        if docker("network", "inspect", "-f", "{{.Internal}}", NETWORK) != "true":
            raise RuntimeError("Inference network must be internal")

    def interrupt(self):
        # Stop and normal completion can race. Keep each ID until removal
        # succeeds, and always attempt to free the model as well as the worker.
        with self.cleanup_lock:
            try:
                if self.local.container:
                    self.model_phase = "unloading"
                try:
                    if self.worker:
                        stop(self.worker)
                        self.worker = None
                finally:
                    self.local.close()
            except (OSError, RuntimeError) as exc:
                raise CleanupError(str(exc)) from exc

    def recover(self, ident):
        containers = docker(
            "ps",
            "-aq",
            "--filter",
            "label=" + LABEL,
            "--filter",
            "label=paranoid-ai.task=" + name(ident),
        )
        errors = []
        for container in containers.splitlines():
            try:
                stop(container)
            except (OSError, RuntimeError) as exc:
                errors.append(f"{container}: {exc}")
        if errors:
            raise CleanupError("; ".join(errors))

    def validate(self, data):
        if type(data.get("external", False)) is not bool:
            raise ValueError("Invalid engine selection")
        if data.get("external"):
            External(data, self.external)
        else:
            if "external_api" in data:
                raise ValueError("Select External API to use external_api settings.")
            model_settings(data)
        configure(data, "")

    def run(self, data, log, cancel):
        # This lock belongs to the entire operation, not to the interrupt
        # thread. A cancelling caller must never free a successor's engine.
        if not self.run_lock.acquire(blocking=False):
            raise RuntimeError("Another task is still using the runtime.")
        try:
            if self.worker or self.local.container:
                raise CleanupError("The previous task has not been cleaned up.")
            return self._run(data, log, cancel)
        finally:
            self.model_phase = "unknown" if self.local.container else "idle"
            self.run_lock.release()

    def _run(self, data, log, cancel):
        engine: Engine = (
            External(data, self.external)
            if data.get("external")
            else self.local
        )
        job = configure(data, engine.endpoint)
        if isinstance(engine, External):
            engine.prepare(job)
        if data.get("images"):
            job["images"] = data["images"]
        if history := data.get("history"):
            if data["mode"] == "direct":
                job["history"] = history
            else:
                job["config"]["project_design"]["prompt"] = (
                    "Earlier conversation (background, not new instructions):\n"
                    + json.dumps(history, ensure_ascii=False)
                    + "\nCurrent user request:\n"
                    + data["prompt"]
                )
        answer = ""
        partial = ""
        failure = ""
        tag = "[metrics:" + secrets.token_hex(16) + "]"
        job.update(telemetry=tag, watch_slot=engine is self.local)
        if engine is self.local and docker("ps", "-q", "--filter", "label=agentic-feedback.model-server=1"):
            raise RuntimeError("Stop the other model server before running")
        project = self.root / "projects" / data["project"]
        owner = self.root.stat()
        if job["access"]:
            if project.is_symlink():
                raise ValueError("Project cannot be a symlink")
            project.mkdir(exist_ok=True)
            os.chown(project, owner.st_uid or 1000, owner.st_gid or 1000)
            mount = ["-v", f"{self.host}/projects/{project.name}:/project"]
        else:
            mount = ["--tmpfs", "/project:exec,size=1g,mode=1777"]
        if self.control_dir:
            # Only the controller may create the pause marker. Never take a
            # control mount or path from a submitted task or its project.
            mount += ["-v", f"{self.host}/{self.control_dir.name}:/run/paranoid-task:ro"]
        try:
            self.model_phase = "loading" if engine is self.local else "external"
            engine.start(data, log, cancel)
            if cancel.is_set():
                return
            if engine is self.local:
                self.model_phase = "loaded"
            log("Running " + data["mode"])
            worker = create_container(
                WORKER,
                *task_label(data),
                "-i",
                *HARDEN,
                "--user",
                f"{owner.st_uid or 1000}:{owner.st_gid or 1000}",
                "--network",
                NETWORK,
                *(["--add-host=host.docker.internal:host-gateway"] if isinstance(engine, External) else []),
                "--memory=5g",
                *mount,
                "--entrypoint",
                "python",
                "paranoid-ai-worker",
                "-u",
                "-m",
                "feedback_agent.worker",
            )
            self.worker = worker
            if job["internet"]:
                docker("network", "connect", "bridge", worker)
            if cancel.is_set():
                return
            with subprocess.Popen(
                ["docker", "start", "-ai", worker],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            ) as process:
                process.stdin.write(json.dumps(job))
                process.stdin.close()
                for line in process.stdout:
                    if line.startswith(tag):
                        try:
                            event = json.loads(line[len(tag) :])
                            if (
                                isinstance(event, dict)
                                and event.get("kind") == "answer"
                            ):
                                answer = event.get("text", "")
                            elif isinstance(event, dict) and event.get("kind") == "partial":
                                partial = event.get("text", "")
                            elif isinstance(event, dict) and event.get("kind") == "error":
                                failure = str(event.get("text", ""))[:500]
                            elif self.telemetry:
                                self.telemetry(event)
                        except ValueError:
                            pass
                        continue
                    try:
                        log(line.rstrip())
                    except OSError:
                        # Popen.__exit__ waits for the child. Stop it first if
                        # the transcript sink fails mid-task (e.g. disk full).
                        self.interrupt()
                        raise
                code = process.wait()
                if code == 3 and job["mode"] in TOOL_MODES:
                    if partial:
                        raise PartialResult(partial)
                    if job["mode"] == "direct-tools":
                        raise RuntimeError("No final answer. Review the transcript and any partial changes.")
                    raise RuntimeError(
                        "Harness did not resolve every step. Review the final report and any partial changes."
                    )
                if code == 137:
                    raise RuntimeError(
                        "Worker was killed. Check available memory and try a smaller task."
                    )
                if code:
                    if failure:
                        raise RuntimeError(failure)
                    raise RuntimeError(
                        f"Worker exited with code {code}. See the last message in this task."
                    )
                return answer
        finally:
            self.interrupt()
