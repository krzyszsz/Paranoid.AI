"""Container entry point. No Docker access or controller credentials."""

import json
import sys
from pathlib import Path

import requests

from .cli import main


def direct(config):
    model = config["implementation_model"]
    body = {
        key: model[key]
        for key in ("model", "temperature", "top_p", "top_k", "max_tokens")
    }
    body["messages"] = [{"role": "user", "content": config["project_design"]["prompt"]}]
    if model["send_reasoning_budget"]:
        body["reasoning_budget"] = model["reasoning_budget_tokens"]
    response = requests.post(
        model["base_url"] + "/chat/completions", json=body, timeout=(15, 21600)
    )
    response.raise_for_status()
    result = response.json()
    choice = result["choices"][0]
    message = choice["message"]
    if message.get("reasoning_content"):
        print("===== Reasoning =====")
        print(message["reasoning_content"])
    print("===== Assistant =====")
    print(message.get("content") or "")
    timing = result.get("timings", {})
    print("===== Usage =====")
    print(json.dumps(result.get("usage", {})))
    if timing.get("predicted_per_second"):
        print(f"{timing['predicted_per_second']:.1f} tokens/s")
    if choice.get("finish_reason") == "length":
        raise ValueError("Generation reached the output limit")


if __name__ == "__main__":
    job = json.load(sys.stdin)
    config = job["config"]
    if job["mode"] == "direct":
        direct(config)
    else:
        path = Path("/tmp/task.json")
        path.write_text(json.dumps(config))
        sys.argv = ["worker", "--config", str(path)]
        if not job["internet"]:
            sys.argv.append("--offline")
        raise SystemExit(main())
