"""Read cumulative engine counters outside the solver, per exclusive server."""
import os
import subprocess


FIELDS = {
    "prompt_tokens_total": "prompt_tokens_processed",
    "prompt_tokens_cached_total": "prompt_tokens_cached",
    "prompt_seconds_total": "prompt_seconds",
    "tokens_predicted_total": "generated_tokens",
    "tokens_predicted_seconds_total": "generation_seconds",
    "spec_decode_num_draft_tokens_total": "drafted_tokens",
    "spec_decode_num_accepted_tokens_total": "accepted_tokens",
    "kv_preemptions_total": "kv_preemptions",
}


def snapshot(port):
    container = os.getenv("BENCHMARK_METRICS_CONTAINER")
    if not container:
        return {}
    output = subprocess.check_output([
        "docker", "exec", container, "curl", "-fsS", "--max-time", "15",
        f"http://127.0.0.1:{port}/metrics",
    ], text=True, timeout=20)
    counters = {}
    for line in output.splitlines():
        key, _, value = line.partition(" ")
        field = FIELDS.get(key.removeprefix("llamacpp:"))
        if field:
            counters[field] = float(value) if field.endswith("_seconds") else int(float(value))
    if not {"generated_tokens", "generation_seconds"} <= counters.keys():
        raise RuntimeError("Missing engine generation counters. Check --metrics and the pinned server.")
    return counters


def difference(before, after, elapsed):
    if after.keys() != before.keys() or any(after[k] < v for k, v in before.items()):
        raise RuntimeError("Engine counters reset during the task; do not publish this measurement.")
    result = {k: round(after[k] - v, 6) for k, v in before.items()}
    if result.get("generation_seconds"):
        result["tokens_per_second"] = round(result["generated_tokens"] / result["generation_seconds"], 2)
    if result and elapsed > 0:
        result["wall_tokens_per_second"] = round(result["generated_tokens"] / elapsed, 2)
    return result
