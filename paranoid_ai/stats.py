"""Per-run counters. Never infer measurements from model-visible text."""

import time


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
        if finished:
            result.pop("live", None)
        return result
