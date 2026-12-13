"""One Docker-only model request. No grader fixtures or host project mount."""
import contextlib
import json
from pathlib import Path
import sys

from feedback_agent.config import ModelConfig
from feedback_agent.llm import OpenAICompatClient
from feedback_agent.workspace import extract_json_object, write_files


def main():
    request = json.load(sys.stdin)
    client = OpenAICompatClient(ModelConfig(**request["config"]))
    written = []
    error = ""
    with contextlib.redirect_stdout(sys.stderr):
        raw = client.chat(request["messages"], **request["options"])
        if request["write"]:
            try:
                files = extract_json_object(raw).get("files", [])
                if not isinstance(files, list):
                    raise ValueError("single-shot response field 'files' is not a list")
                written = write_files(Path("/workspace/project"), files)
            except (ValueError, OSError, TypeError, KeyError) as exc:
                error = str(exc)
    json.dump(dict(raw=raw, written=written, error=error), sys.stdout)


if __name__ == "__main__":
    main()
