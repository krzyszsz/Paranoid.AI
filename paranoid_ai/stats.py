"""Per-run counters. Never infer measurements from model-visible text."""

import time
import os
from pathlib import Path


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
        self.state = dict(
            model=settings.get("file"),
            engine="External"
            if settings.get("external")
            else {"amd": "Vulkan", "nvidia": "CUDA", "cpu": "CPU"}.get(device, "Local"),
            mode=settings.get("mode"),
            context=settings.get("context"),
            mtp=bool(settings.get("mtp")) and not settings.get("external"),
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

    def snapshot(self, finished=False):
        result = dict(self.state, elapsed=round(time.monotonic() - self.started, 2))
        result["machine"] = machine_stats()
        if finished:
            result.pop("live", None)
        return result
