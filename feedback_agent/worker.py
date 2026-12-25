"""Container entry point. No Docker access or controller credentials."""

import json
import sys
from pathlib import Path
from urllib.error import HTTPError

import requests

from . import telemetry
from .cli import create_agent, run
from .config import config_from_dict
from .direct_tools import run_direct_tools
from .llm import fit_request, task_images


def direct(config, history=(), images=(), headers=None):
    model = config["implementation_model"]
    body = {
        key: model[key]
        for key in ("model", "temperature", "top_p", "top_k", "min_p", "max_tokens")
        if model.get(key) is not None
    }
    prompt = config["project_design"]["prompt"]
    content = [{"type": "text", "text": prompt}, *images] if images else prompt
    body["messages"] = [*history, {"role": "user", "content": content}]
    if model["send_reasoning_budget"]:
        body["reasoning_budget_tokens"] = model["reasoning_budget_tokens"]
    if model.get("count_input_tokens"):
        fit_request(body, model["context_window"], model["base_url"], {})
    try:
        response = requests.post(
            model["base_url"] + "/chat/completions",
            json=body,
            headers=headers,
            allow_redirects=headers is None,
            timeout=(15, model.get("request_timeout_seconds") or None),
        )
        if headers is not None and 300 <= response.status_code < 400:
            raise requests.HTTPError(response=response)
        response.raise_for_status()
        result = response.json()
        choice = result["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError
    except requests.HTTPError as exc:
        if headers is not None:
            raise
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


def execute(job):
    config = job["config"]
    if job.get("watch_slot"):
        config["implementation_model"]["count_input_tokens"] = True
    telemetry.start(
        job.get("telemetry", ""),
        config["implementation_model"]["base_url"] if job.get("watch_slot") else None,
    )
    headers = job.get("api_headers")
    images = task_images.set(job.get("images", ()))
    try:
        if job["mode"] == "direct":
            return direct(config, job.get("history", []), job.get("images", []), headers)
        if job["mode"] not in ("direct-tools", "harness"):
            raise ValueError("Unknown mode")
        if not job["internet"]:
            config["mcp_tools"] = {"web_scraping": False}
            config["web_research"] = {"enabled": False}
        # Keep task inputs and authentication in memory, outside tool-readable files.
        settings = config_from_dict(config, Path.cwd())
        if headers is not None and settings.implementation_model.base_url != config["implementation_model"]["base_url"]:
            telemetry.error("External API URL conflicts with a worker override. Check the worker configuration.")
            return 1
        if job["mode"] == "direct-tools":
            return run_direct_tools(
                create_agent(settings, api_headers=headers),
                limit=job["tool_limit"], internet=job["internet"], access=job["access"],
            )
        return run(settings, report_incomplete=True, api_headers=headers)
    except (HTTPError, requests.HTTPError) as exc:
        if headers is None:
            raise
        code = exc.code if isinstance(exc, HTTPError) else exc.response.status_code
        hint = "Check the base URL, model ID and context limit."
        if code in (401, 403):
            hint = "Check the API key, header name and model access."
        elif 300 <= code < 400:
            hint = "Redirect refused. Enter the final API base URL."
        telemetry.error(f"External API returned HTTP {code}. {hint}")
    except (ValueError, RuntimeError, OSError) as exc:
        if headers is None:
            if job["mode"] == "direct":
                raise SystemExit(str(exc)) from None
            raise
        if job["mode"] == "direct" and isinstance(exc, ValueError):
            telemetry.error(str(exc))
        else:
            telemetry.error("External API task failed. Check the model, network and Chat Completions support.")
    finally:
        task_images.reset(images)
    return 1


if __name__ == "__main__":
    raise SystemExit(execute(json.load(sys.stdin)))
