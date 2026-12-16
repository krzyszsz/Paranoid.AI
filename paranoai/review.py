"""Inspect untrusted command proposals locally without executing them."""

import argparse
import json
import os
import re
from pathlib import Path


def proposals(lines):
    for line in lines:
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if (
            not isinstance(event, dict)
            or event.get("phase") != "TOOL_CALL_VERIFICATION_PHASE"
        ):
            continue
        commands = event.get("commands")
        if not isinstance(commands, list):
            continue
        for item in commands:
            if isinstance(item, dict) and "command" in item:
                # Escape terminal control characters and bidi overrides.
                yield json.dumps(item["command"], ensure_ascii=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    args = parser.parse_args()
    if not re.fullmatch("[A-Za-z0-9_-]+", args.session):
        parser.error("Invalid session")
    path = Path(os.getenv("PARANO_DATA", "data")) / "history" / (args.session + ".log")
    if path.is_symlink() or not path.is_file():
        parser.error("Session not found")
    print("Untrusted transcript. Proposals are not proof of execution or approval.")
    with path.open(errors="replace") as stream:
        count = 0
        for count, command in enumerate(proposals(stream), 1):
            print(f"{count}. {command}")
    print(f"{count} proposals. No commands executed.")


if __name__ == "__main__":
    main()
