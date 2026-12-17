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

from .catalog import HEAD_OWNERS, MTP_HEADS, Catalog, check, name, shards

MODEL = "paranoid-ai-inference"
WORKER = "paranoid-ai-task"
NETWORK = "paranoid-ai-local"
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


def stop(container):
    try:
        managed = docker(
            "inspect",
            "-f",
            '{{index .Config.Labels "paranoid-ai.managed"}}',
            container,
        )
        if managed != "1":
            raise CleanupError(f"Refusing to remove unmanaged container {container}")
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


TUNING_FIELDS = frozenset(
    {
        "context",
        "temperature",
        "budget",
        "critical",
        "top_k",
        "top_p",
        "mtp",
        "lazy",
        "layers",
        "memory",
        "batch",
        "cache",
        "repairs",
        "retries",
        "pushbacks",
        "compromises",
        "final_reviews",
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
    if settings["file"] in HEAD_OWNERS:
        raise ValueError("Choose the main model, not its MTP head.")
    if type(settings.get("lazy", False)) is not bool:
        raise ValueError("Expected a boolean for on-demand loading")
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


def configure(data, endpoint):
    data = {
        "critical": 0,
        "top_k": 20,
        "retries": 1,
        "layers": 999,
        "repairs": 7,
        "final_reviews": 1,
        "pushbacks": 3,
        "compromises": 4,
        **data,
    }
    context = integer(data, "context", 8192, 262144)
    for key in ("deadline_minutes", "request_minutes"):
        if data.get(key) is not None:
            integer(data, key, 1, 10000000)
    budget = integer(data, "budget", 0, context - 2049)
    maximum = min(context - 1024, max(context // 2, budget + 1024))
    critical = integer(data, "critical", 0, maximum - 1) or min(maximum - 1, 4 * budget)
    if critical < budget:
        raise ValueError(
            "Critical budget cannot be smaller than normal thinking budget"
        )
    if critical and not budget:
        raise ValueError(
            "Set normal thinking tokens above zero before setting a critical budget"
        )
    if not data["pushbacks"] and not data["compromises"]:
        raise ValueError("Keep at least one step review")
    prompt = data["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Enter a prompt")
    if data["mode"] not in ("direct", "harness"):
        raise ValueError("Unknown mode")
    for key in ("internet", "access", "mtp"):
        if type(data[key]) is not bool:
            raise ValueError(f"Expected boolean {key}")
    temperature = data["temperature"]
    top_p = data.get("top_p", 0.95)
    if type(temperature) not in (int, float) or not 0 <= temperature <= 2:
        raise ValueError("Temperature must be between 0 and 2")
    if type(top_p) not in (int, float) or not 0 < top_p <= 1:
        raise ValueError("Top P must be greater than 0 and at most 1")
    return dict(
        mode=data["mode"],
        internet=data["internet"],
        config=dict(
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
                retry_attempts=2,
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
            loop=dict(max_approach_reattempts=integer(data, "retries", 1, 1000000)),
            phases=dict(
                implementation=dict(max_iterations=integer(data, "repairs", 1, 1000000))
            ),
            review_policy=dict(
                hard_pushback_iterations=integer(data, "pushbacks", 0, 1000000),
                compromise_iterations=integer(data, "compromises", 0, 1000000),
                final_review_iterations=integer(data, "final_reviews", 0, 1000000),
            ),
            git_policy=dict(enabled=False),
        ),
    )


class Engine(Protocol):
    endpoint: str

    def start(self, data, log, cancel) -> None: ...


class External:
    def __init__(self, endpoint):
        self.endpoint = endpoint.rstrip("/")

    def start(self, data, log, cancel):
        if not data["internet"]:
            raise ValueError("Offline mode requires managed local inference")


class Llama:
    endpoint = f"http://{MODEL}:8080/v1"

    def __init__(self, root, host, *, local_api_key=None):
        self.root, self.host = root, host
        self.local_api_key = local_api_key
        self.container = None

    def close(self):
        container = self.container
        if container:
            stop(container)
            self.container = None

    def start(self, data, log, cancel):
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
            "0",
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
        if data.get("lazy"):
            args += [
                "--load-mode",
                "mmap",
                "--lazy-mode",
                "on",
                "--ctx-checkpoints",
                "2",
            ]
        if data["budget"]:
            args += [
                "--reasoning",
                "on",
                "--reasoning-format",
                "deepseek",
                "--reasoning-effort",
                "high",
            ]
        if data["mtp"]:
            args += ["--spec-type", "draft-mtp", "--spec-draft-n-max", "3"]
            if data["file"] in MTP_HEADS:
                head = MTP_HEADS[data["file"]].split("/")[-1]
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
            "Disable MTP for unsupported models.\n"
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
        if data.get("external") and not self.external:
            raise ValueError(
                "External engine is not configured. Select local inference."
            )
        if data.get("external") and not data.get("internet"):
            raise ValueError(
                "External inference requires Internet access. Choose a local model for offline tasks."
            )
        model_settings(data)
        configure(data, "")
        if not data.get("external"):
            for part in shards(data["file"]):
                if not (self.root / "models" / part).is_file():
                    raise ValueError(
                        f"Missing {part}. Install the selected model in Manage models."
                    )

    def run(self, data, log, cancel):
        engine: Engine = (
            External(self.external)
            if data.get("external") and self.external
            else self.local
        )
        job = configure(data, engine.endpoint)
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
        tag = "[metrics:" + secrets.token_hex(16) + "]"
        job.update(telemetry=tag, watch_slot=engine is self.local)
        if docker("ps", "-q", "--filter", "label=agentic-feedback.model-server=1"):
            raise RuntimeError("Stop the other model server before running")
        project = self.root / "projects" / data["project"]
        owner = self.root.stat()
        if data["access"]:
            if project.is_symlink():
                raise ValueError("Project cannot be a symlink")
            project.mkdir(exist_ok=True)
            os.chown(project, owner.st_uid or 1000, owner.st_gid or 1000)
            mount = ["-v", f"{self.host}/projects/{project.name}:/project"]
        else:
            mount = ["--tmpfs", "/project:exec,size=1g,mode=1777"]
        try:
            engine.start(data, log, cancel)
            if cancel.is_set():
                return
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
            if data["internet"]:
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
                if code == 3 and job["mode"] == "harness":
                    raise RuntimeError(
                        "Harness did not resolve every step. Review the final report and any partial changes."
                    )
                if code == 137:
                    raise RuntimeError(
                        "Worker was killed. Check available memory and try a smaller task."
                    )
                if code:
                    raise RuntimeError(
                        f"Worker exited with code {code}. See the last message in this task."
                    )
                return answer
        finally:
            self.interrupt()
