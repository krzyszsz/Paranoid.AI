"""Optional numeric worker telemetry, separate from model messages and tools."""

import json
import math
import sys
import threading
import time
from pathlib import Path
from urllib.request import urlopen

_tag = ""
_pause = Path("/run/paranoid-task/pause")


def checkpoint():
    """Pause only the Harness main thread, never an in-flight tool monitor."""
    if not _tag or threading.current_thread() is not threading.main_thread():
        return
    acknowledged = None
    while True:
        try:
            generation = int(_pause.read_text())
        except FileNotFoundError:
            return
        if generation != acknowledged:
            _send("paused", {"generation": generation})
            acknowledged = generation
        time.sleep(0.2)


def answer(text, *, partial=False):
    """Return the final answer separately from diagnostic transcript output."""
    if _tag:
        kind = "partial" if partial else "answer"
        sys.stdout.write(_tag + json.dumps({"kind": kind, "text": text}) + "\n")
        sys.stdout.flush()


def error(message):
    if _tag:
        sys.stdout.write(_tag + json.dumps({"kind": "error", "text": message}) + "\n")
        sys.stdout.flush()


def _send(kind, fields):
    values = {
        k: v
        for k, v in fields.items()
        if type(v) in (int, float) and 0 <= v < 1e15 and math.isfinite(v)
    }
    sys.stdout.write(_tag + json.dumps({"kind": kind, **values}) + "\n")
    sys.stdout.flush()


def response(body):
    if not _tag:
        return

    def obj(value):
        return value if isinstance(value, dict) else {}

    usage = obj(body.get("usage"))
    timings = obj(body.get("timings"))
    _send(
        "call",
        {
            "input": usage.get("prompt_tokens"),
            "output": usage.get("completion_tokens", timings.get("predicted_n")),
            "cached": timings.get(
                "cache_n", obj(usage.get("prompt_tokens_details")).get("cached_tokens")
            ),
            "reasoning": obj(usage.get("completion_tokens_details")).get(
                "reasoning_tokens"
            ),
            "prefill_ms": timings.get("prompt_ms"),
            "processed": timings.get("prompt_n"),
            "decode_ms": timings.get("predicted_ms"),
            "speed": timings.get("predicted_per_second"),
            "draft": timings.get("draft_n"),
            "accepted": timings.get("draft_n_accepted"),
        },
    )


def start(tag, endpoint=None):
    global _tag
    _tag = tag
    if tag and endpoint:
        threading.Thread(
            target=_watch, args=(endpoint.removesuffix("/v1") + "/slots",), daemon=True
        ).start()


def _watch(url):
    # One managed llama.cpp slot. Never probe a user-supplied external endpoint.
    previous = None
    while True:
        time.sleep(1.5)
        try:
            with urlopen(url, timeout=1) as stream:
                slot = json.loads(stream.read(131072))[0]
            if not slot.get("is_processing"):
                if previous:
                    _send("idle", {})
                previous = None
                continue
            now = time.monotonic()
            decoded = slot["next_token"][0]["n_decoded"]
            task = slot["id_task"]
            speed = None
            if previous and previous[0] == task and decoded > previous[1]:
                speed = (decoded - previous[1]) / (now - previous[2])
            previous = (task, decoded, now)
            _send(
                "live",
                {
                    "generated": decoded,
                    "context": slot.get("n_prompt_tokens"),
                    "processed": slot.get("n_prompt_tokens_processed"),
                    "speed": speed,
                },
            )
        except OSError:
            # A busy engine can time out while processing a long prompt.
            previous = None
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            return
