"""One Docker-only model request. No grader fixtures or host project mount."""
import contextlib
import json
from pathlib import Path
import sys

from feedback_agent.config import ModelConfig
from feedback_agent.llm import OpenAICompatClient, attach_png
from feedback_agent.workspace import extract_json_object, write_files


def main():
    request = json.load(sys.stdin)
    client = OpenAICompatClient(ModelConfig(**request["config"]))
    if image := request["options"].pop("image", None):
        attach_png(Path("/workspace/project"), image)
    written = []
    error = ""
    with contextlib.redirect_stdout(sys.stderr):
        raw = client.chat(request["messages"], **request["options"])
        if request["write"]:
            try:
                files = extract_json_object(raw).get("files", [])
                if not isinstance(files, list) or not files:
                    raise ValueError("single-shot response requires a nonempty files array")
                written = write_files(Path("/workspace/project"), files)
            except (ValueError, OSError, TypeError, KeyError) as exc:
                error = str(exc)
    json.dump(dict(raw=raw, written=written, error=error,
                   finish_reason=client.last_response_finish_reason,
                   usage=client.last_response_usage), sys.stdout)


if __name__ == "__main__":
    main()
