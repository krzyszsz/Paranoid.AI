"""Only controller-written, role-preserving records can seed a new task."""

import hashlib
import json

from .catalog import name


def destination(data):
    """An automatic continuation must never send local history to a new server."""
    if not data.get("external"):
        return "local"
    api = data.get("external_api", {})
    endpoint = api.get("base_url", data.get("_endpoint", ""))
    return hashlib.sha256(str(endpoint).rstrip("/").encode()).hexdigest()


class Conversations:
    def __init__(self, folder):
        self.folder = folder

    def path(self, ident):
        return self.folder / (name(ident) + ".result.json")

    def save(self, ident, data, status, error, answer):
        dest = self.path(ident)
        record = dict(
            project=data.get("project"),
            destination=destination(data),
            prompt=data["prompt"],
            history=data.get("history", []),
            status=status,
            error=error,
            answer=answer if isinstance(answer, str) else "",
        )
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(record))
        tmp.replace(dest)

    def read(self, ident):
        try:
            result = json.loads(self.path(ident).read_text())
            if not isinstance(result, dict) or not all(
                isinstance(result.get(field), str)
                for field in ("prompt", "status", "answer", "error")
            ):
                raise ValueError
            history = result.get("history", [])
            if (
                not isinstance(history, list)
                or len(history) > 8
                or any(
                    not isinstance(turn, dict)
                    or set(turn) != {"role", "content"}
                    or turn["role"] not in ("user", "assistant")
                    or not isinstance(turn["content"], str)
                    for turn in history
                )
            ):
                raise ValueError
            return result
        except (ValueError, FileNotFoundError):
            raise ValueError(
                "No saved result for this task. Check the transcript or start a new task."
            ) from None

    def prior_turns(self, ident, data, *, automatic=False):
        record = self.read(ident)
        if automatic and (
            record.get("destination") != destination(data)
            or record.get("project") != data["project"]
            or record["status"] not in ("Finished", "Partial")
        ):
            return []
        if data.get("project") != record.get("project"):
            raise ValueError(
                "Choose the original project to continue or start a new task."
            )
        turns = [
            *record.get("history", []),
            {"role": "user", "content": record["prompt"]},
        ]
        if record["answer"]:
            turns.append({"role": "assistant", "content": record["answer"]})
        # Preserve the original question and recent turns. Never parse model
        # output, uploaded logs or thinking as conversation metadata.
        turns = turns if len(turns) <= 8 else [turns[0], *turns[-6:]]
        per_turn = min(16384, data["context"] // len(turns))
        for turn in turns:
            text = turn["content"]
            if len(text) > per_turn:
                half = per_turn // 2
                turn["content"] = (
                    text[:half] + "\n[earlier text clipped]\n" + text[-half:]
                )
        return turns
