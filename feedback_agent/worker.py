"""Container entry point. No Docker access or controller credentials."""

import json
import sys
from pathlib import Path

import requests

from . import telemetry
from .cli import main


def direct(config, history=(), images=()):
    model = config["implementation_model"]
    body = {
        key: model[key]
        for key in ("model", "temperature", "top_p", "top_k", "max_tokens")
    }
    prompt = config["project_design"]["prompt"]
    content = [{"type": "text", "text": prompt}, *images] if images else prompt
    body["messages"] = [*history, {"role": "user", "content": content}]
    if model["send_reasoning_budget"]:
        body["reasoning_budget"] = model["reasoning_budget_tokens"]
    try:
        response = requests.post(
            model["base_url"] + "/chat/completions",
            json=body,
            timeout=(15, model.get("request_timeout_seconds") or None),
        )
        response.raise_for_status()
        result = response.json()
        choice = result["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError
    except requests.HTTPError as exc:
        raise ValueError(
            f"Model returned HTTP {exc.response.status_code}. Check the endpoint and context size."
        ) from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError(
            "Unexpected model response. Check chat completion support."
        ) from None
    except requests.Timeout:
        raise ValueError(
            "Inference timed out. Check the engine or increase the response timeout."
        ) from None
    except requests.RequestException:
        raise ValueError(
            "Cannot reach inference. Check the engine, network and available memory."
        ) from None
    telemetry.response(result)
    if message.get("reasoning_content"):
        print("===== Reasoning =====")
        print(message["reasoning_content"])
    print("===== Assistant =====")
    print(message.get("content") or "")
    timing = result.get("timings") or {}
    print("===== Usage =====")
    print(json.dumps(result.get("usage", {})))
    if isinstance(timing, dict) and type(timing.get("predicted_per_second")) in (
        int,
        float,
    ):
        print(f"{timing['predicted_per_second']:.1f} tokens/s")
    if choice.get("finish_reason") == "length":
        raise ValueError(
            "Generation reached the output limit. Reduce thinking tokens or increase context."
        )
    if not isinstance(message.get("content"), str) or not message["content"].strip():
        raise ValueError(
            "The model returned no answer. Check its thinking budget or choose another model."
        )
    telemetry.answer(message["content"])


if __name__ == "__main__":
    job = json.load(sys.stdin)
    config = job["config"]
    telemetry.start(
        job.get("telemetry", ""),
        config["implementation_model"]["base_url"] if job.get("watch_slot") else None,
    )
    if job["mode"] == "direct":
        try:
            direct(config, job.get("history", []), job.get("images", []))
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
    else:
        if job.get("images"):
            from .llm import task_images

            task_images.set(job["images"])
        path = Path("/tmp/task.json")
        path.write_text(json.dumps(config))
        sys.argv = ["worker", "--config", str(path)]
        if not job["internet"]:
            sys.argv.append("--offline")
        raise SystemExit(main(report_incomplete=True))
