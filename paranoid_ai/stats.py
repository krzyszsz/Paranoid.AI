"""Per-run counters. Never infer measurements from model-visible text."""

import os
import subprocess
import threading
import time
from pathlib import Path


def nvidia_stats(container):
    """Read the managed server's GPUs, without giving the controller GPU access."""
    try:
        output = subprocess.check_output(
            [
                "docker",
                "exec",
                container,
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=1,
            stderr=subprocess.DEVNULL,
        )
        rows = [tuple(map(int, line.split(","))) for line in output.splitlines()]
        busy, used, total = zip(*rows, strict=True)
        if any(not 0 <= b <= 100 or not 0 <= u <= t for b, u, t in rows):
            return {}
        return dict(
            gpu=max(busy),
            vram_used=sum(used) * 1024**2,
            vram_total=sum(total) * 1024**2,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def machine_stats(proc=Path("/proc"), drm=Path("/sys/class/drm")):
    """Host counters visible to the controller. A missing sensor is not zero."""
    values = {}
    try:
        rows = (proc / "meminfo").read_text().splitlines()
        memory = {row.split(":")[0]: int(row.split()[1]) * 1024 for row in rows}
        total = memory["MemTotal"]
        values.update(ram_total=total, ram_used=total - memory["MemAvailable"])
    except (OSError, IndexError, KeyError, ValueError):
        pass
    if os.getenv("PARANOID_DEVICE") == "nvidia":
        return values
    node = Path(os.getenv("PARANOID_RENDER_NODE", "/dev/dri/renderD128")).name
    device = drm / node / "device"
    for key, file in [
        ("gpu", "gpu_busy_percent"),
        ("vram_used", "mem_info_vram_used"),
        ("vram_total", "mem_info_vram_total"),
    ]:
        try:
            values[key] = int((device / file).read_text())
        except (OSError, ValueError):
            continue
    return values


class RunStats:
    def __init__(self, settings, device):
        self.started = time.monotonic()
        self.gpu = {}
        self.next_sample = self.started
        self.sampling = threading.Lock()
        self.state = dict(
            model=(settings.get("external_api") or {}).get("model") or (
                "Server endpoint" if settings.get("external") else settings.get("file")
            ),
            engine="External"
            if settings.get("external")
            else {"amd": "Vulkan", "nvidia": "CUDA", "cpu": "CPU"}.get(device, "Local"),
            mode=settings.get("mode"),
            context=settings.get("context"),
            mtp=bool(settings.get("mtp")) and not settings.get("external"),
            dflash=bool(settings.get("dflash")) and not settings.get("external"),
            lazy=bool(settings.get("lazy")) and not settings.get("external"),
            calls=0,
            deadline_minutes=settings.get("deadline_minutes"),
        )

    def record(self, event):
        if not isinstance(event, dict):
            return
        kind = event.get("kind")
        values = {
            k: v for k, v in event.items() if type(v) in (float, int) and 0 <= v < 1e15
        }
        if kind == "live":
            self.state = dict(self.state, live=values)
        elif kind == "idle":
            self.state = dict(self.state, live=None)
        elif kind == "call":
            updated = dict(
                self.state, live=None, calls=self.state["calls"] + 1, last=values
            )
            # Some engines exclude the first token from timed decoding.
            duration = values.get("decode_ms", 0)
            if duration and "speed" in values:
                total = updated.get("timed_ms", 0) + duration
                mean = updated.get("mean_speed", 0)
                updated["mean_speed"] = (
                    mean + (values["speed"] - mean) * duration / total
                )
                updated["timed_ms"] = total
            for key in (
                "input",
                "output",
                "cached",
                "processed",
                "decode_ms",
                "prefill_ms",
                "draft",
                "accepted",
                "reasoning",
            ):
                if key in values:
                    updated[key] = updated.get(key, 0) + values[key]
            self.state = updated

    def snapshot(self, finished=False, container=None):
        # Tabs and CLI share samples. Keep the last reading after server teardown.
        if container and self.state["engine"] == "CUDA" and self.sampling.acquire(False):
            try:
                if time.monotonic() >= self.next_sample:
                    self.next_sample = time.monotonic() + 2
                    if sample := nvidia_stats(container):
                        self.gpu = sample
            finally:
                self.sampling.release()
        result = dict(self.state, elapsed=round(time.monotonic() - self.started, 2))
        result["machine"] = machine_stats() | self.gpu
        if finished:
            result.pop("live", None)
        return result
